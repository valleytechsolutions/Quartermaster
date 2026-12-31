"""Resolve the reviewed receive-only helper without compiling or opening hardware."""

from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import struct


PROTOCOL = "quartermaster-receive-demod 1 s8iq-8000000-offset250000 s16le am12000 nfm16000 wfm32000"
ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "sdr/native/receive_demod.c"
ASSETS = ROOT / "assets/sdr/receive-demod"
MACHINES = {"armv7l": (1, 40), "aarch64": (2, 183), "x86_64": (2, 62)}
UNAVAILABLE = "HackRF Listen helper is unavailable for this system. Reinstall the matching Quartermaster package."


def architecture(machine=None, bits=None):
    machine = platform.machine().lower() if machine is None else str(machine).lower()
    bits = struct.calcsize("P") * 8 if bits is None else bits
    if machine in ("aarch64", "arm64") and bits == 32:
        return "armv7l"
    if machine in ("armv7l", "armv8l") and bits == 32:
        return "armv7l"
    if machine in ("aarch64", "arm64") and bits == 64:
        return "aarch64"
    if machine in ("x86_64", "amd64") and bits == 64:
        return "x86_64"
    raise ValueError(UNAVAILABLE)


def _signature(path, limit):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
        raise ValueError(UNAVAILABLE)
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_mode)


@lru_cache(maxsize=4)
def _verify(root, source, machine, signatures):
    manifest_path, binary = root / "manifest.json", root / machine / "receive-demod"
    manifest = json.loads(manifest_path.read_bytes())
    raw = binary.read_bytes()
    target = manifest.get("targets", {}).get(machine, {})
    elf_class, elf_machine = MACHINES[machine]
    valid = (manifest.get("schema") == 1 and manifest.get("protocol") == PROTOCOL
             and manifest.get("source_sha256") == hashlib.sha256(source.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
             and target.get("sha256") == hashlib.sha256(raw).hexdigest()
             and target.get("bytes") == len(raw) and len(raw) >= 52
             and raw[:4] == b"\x7fELF" and raw[4] == elf_class and raw[5] == 1
             and int.from_bytes(raw[18:20], "little") == elf_machine
             and os.access(binary, os.X_OK))
    after = (_signature(manifest_path, 65536), _signature(source, 262144), _signature(binary, 4*1024*1024))
    if not valid or after != signatures:
        raise ValueError(UNAVAILABLE)
    return binary


def resolve(*, root=None, source=None, machine=None, bits=None):
    """Choose a packaged ABI and verify its source and bytes; never download or build."""
    root, source = Path(root or ASSETS), Path(source or SOURCE)
    try:
        machine = architecture(machine, bits)
        binary = root / machine / "receive-demod"
        if root.is_symlink() or (root / machine).is_symlink():
            raise ValueError(UNAVAILABLE)
        signatures = (_signature(root / "manifest.json", 65536), _signature(source, 262144),
                      _signature(binary, 4*1024*1024))
        return _verify(root, source, machine, signatures)
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        raise ValueError(UNAVAILABLE) from exc


def validate_package(root=None, source=None):
    """Require every supported ABI in a release, without executing foreign code."""
    return tuple(resolve(root=root, source=source, machine=name, bits=32 if name == "armv7l" else 64)
                 for name in MACHINES)
