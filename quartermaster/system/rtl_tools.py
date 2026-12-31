"""Select one complete RTL runtime without replacing the host's receiver library.

Distribution tools remain the default. The packaged runtime is chosen only while
USB identifies a Blog V4L, whose tuner older distribution libraries cannot switch.
An explicit runtime never falls back to a different executable: a Stick check must
describe the same driver as Listen. This lookup only reads local files and USB
descriptions in sysfs; it never opens a receiver.
"""

from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import shutil

from quartermaster.system import receive_demod, sticks

ENVIRONMENT = "QUARTERMASTER_RTL_PREFIX"
INVALID = "Selected RTL runtime is incomplete or changed. Check its installation."
TOOLS = ("rtl_test", "rtl_fm", "rtl_adsb", "rtl_power")
SOURCE_COMMIT = "797f8143266d983c56d8f35d2d442527529dd8a5"
LOADER_OVERRIDES = ("LD_LIBRARY_PATH", "LD_PRELOAD", "LD_AUDIT")
MEMBERS = ("runtime.json", "lib/librtlsdr.so.0", *("bin/" + name for name in TOOLS))
MAX_MEMBER_BYTES = 64 * 1024 * 1024
BUNDLE = Path(__file__).resolve().parents[1] / "assets/sdr/rtl-runtime"
SOURCE_ARCHIVE_SHA256 = "b8fcf0a681de349e363a48d7bddc2763a0aa41f224a6ec4352cc03de3c5a4eeb"


def _signature(prefix):
    rows = []
    for name in MEMBERS:
        path = prefix / name
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(prefix) or not resolved.is_file():
            raise ValueError("Incomplete private RTL runtime")
        stat = resolved.stat()
        if stat.st_size > MAX_MEMBER_BYTES:
            raise ValueError("Oversized private RTL runtime member")
        rows.append((str(resolved), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns,
                     stat.st_ctime_ns, stat.st_mode))
    return tuple(rows)


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@lru_cache(maxsize=4)
def _verified(prefix, signature):
    """Hash once per unchanged installation, retaining only a bounded boolean cache."""
    try:
        with (prefix / "runtime.json").open("rb") as source:
            raw = source.read(16385)
        if len(raw) > 16384:
            return False
        receipt = json.loads(raw)
        if (not isinstance(receipt, dict) or receipt.get("schema") != 1
                or receipt.get("source_commit") != SOURCE_COMMIT
                or receipt.get("version") != "2.0.3" or receipt.get("rpath") != "$ORIGIN/../lib"
                or not isinstance(receipt.get("tools"), dict) or set(receipt["tools"]) != set(TOOLS)):
            return False
        library = (prefix / "lib/librtlsdr.so.0").resolve(strict=True)
        if receipt.get("library_sha256") != _sha256(library):
            return False
        for name in TOOLS:
            path = prefix / "bin" / name
            item = receipt["tools"][name]
            if (not isinstance(item, dict) or item.get("library") != library.relative_to(prefix).as_posix()
                    or item.get("sha256") != _sha256(path) or not os.access(path, os.X_OK)):
                return False
        return _signature(prefix) == signature
    except (OSError, ValueError, RuntimeError, TypeError):
        return False


def configured(environ=None):
    """Whether this launch selected a runtime, even an invalid one."""
    return ENVIRONMENT in (os.environ if environ is None else environ)


def check_elf(raw, machine):
    """Refuse a member built for another ABI before anything tries to run it."""
    elf_class, elf_machine = receive_demod.MACHINES[machine]
    if (len(raw) < 52 or raw[:4] != b"\x7fELF" or raw[4] != elf_class or raw[5] != 1
            or int.from_bytes(raw[18:20], "little") != elf_machine):
        raise ValueError("RTL runtime member has the wrong architecture")


def bundled(*, root=None, machine=None, bits=None):
    """The complete packaged runtime for this ABI, or None. Never downloads or builds."""
    try:
        machine = receive_demod.architecture(machine, bits)
        prefix = (Path(root or BUNDLE) / machine).resolve(strict=True)
        if _verified(prefix, _signature(prefix)):
            return prefix
        _verified.cache_clear()
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def validate_package(root=None):
    """Require every packaged ABI and its corresponding source, without executing foreign code."""
    root = Path(root or BUNDLE)
    if (not (root / "COPYING").is_file()
            or _sha256(root / "rtl-sdr-2.0.3-source.tar.xz") != SOURCE_ARCHIVE_SHA256):
        raise ValueError("Packaged RTL runtime lacks its license or corresponding source")
    found = []
    for machine in receive_demod.MACHINES:
        prefix = bundled(root=root, machine=machine, bits=32 if machine == "armv7l" else 64)
        if prefix is None:
            raise ValueError("Packaged RTL runtime is incomplete or changed: " + machine)
        for name in MEMBERS[1:]:
            check_elf((prefix / name).read_bytes(), machine)
        found.append(prefix)
    return tuple(found)


def _for_v4l(name, environ, attached):
    """A packaged tool for an attached V4L; every other receiver keeps its current tools."""
    if any(environ.get(key) for key in LOADER_OVERRIDES) or not any(sticks.v4l(item) for item in attached().values()):
        return None
    prefix = bundled()
    return str(prefix / "bin" / name) if prefix else None


def find(name, which=None, *, environ=None, attached=sticks.found):
    """Resolve a tool without mixing a selected runtime with system executables.

    The builder verifies library linkage before activation. Its bounded receipt
    and file hashes are checked once per unchanged file-metadata signature.
    Without an explicit choice, an unusable packaged runtime leaves the system
    tools in place; the V4L driver announcement is still required to receive.
    """
    which = which or shutil.which
    environ = os.environ if environ is None else environ
    if name not in TOOLS:
        return which(name)
    if not configured(environ):
        return _for_v4l(name, environ, attached) or which(name)
    if any(environ.get(key) for key in LOADER_OVERRIDES):
        return None
    try:
        value = environ[ENVIRONMENT]
        if not value or not Path(value).is_absolute():
            return None
        prefix = Path(value).resolve(strict=True)
        if not _verified(prefix, _signature(prefix)):
            # Retry a temporary read error without requiring a process restart.
            # Only successful checks should survive a later status refresh.
            _verified.cache_clear()
            return None
        return str(prefix / "bin" / name)
    except (OSError, ValueError, RuntimeError):
        return None
