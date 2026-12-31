#!/usr/bin/env python3
"""Stage a reviewed RTL-SDR runtime without replacing distro tools or opening radios.

V4L needs tuner changes absent from older distro libraries. Keeping the tools and
library together avoids a successful Stick check against one library followed by
Listen using another. Installation and application selection are separate actions.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile

VERSION = "2.0.3"
COMMIT = "797f8143266d983c56d8f35d2d442527529dd8a5"
SOURCE_URL = "https://github.com/osmocom/rtl-sdr"
PREFIX = "/opt/quartermaster-rtl/" + VERSION
TOOLS = ("rtl_fm", "rtl_test", "rtl_adsb", "rtl_power")
MARKERS = (b"RTL-SDR Blog V4 Detected", b"RTL-SDR Blog V4 Lite Detected")
RPATH = "$ORIGIN/../lib"


def clean_environment(environ=None):
    """A build or verification must not inherit a different runtime library path."""
    result = dict(os.environ if environ is None else environ)
    for name in ("LD_LIBRARY_PATH", "LD_PRELOAD", "LD_AUDIT", "DESTDIR"):
        if result.get(name):
            raise ValueError("Unset %s before building or verifying the RTL-SDR runtime" % name)
    result.update(LC_ALL="C", GIT_TERMINAL_PROMPT="0")
    return result


def run(argv, *, env, timeout=60, codes=(0,)):
    result = subprocess.run([str(word) for word in argv], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, check=False, env=env, timeout=timeout)
    if result.returncode not in codes:
        raise ValueError("Command failed (%d): %s\n%s" %
                         (result.returncode, argv[0], result.stdout[-8000:]))
    return result.stdout


def extract_source(archive, destination):
    """The pinned Git tree has no links; reject traversal and special entries."""
    destination = Path(destination).resolve()
    with tarfile.open(archive) as source:
        members = source.getmembers()
        for member in members:
            path = destination / member.name
            if not path.resolve().is_relative_to(destination) or not (member.isfile() or member.isdir()):
                raise ValueError("Unexpected entry in pinned source archive: %s" % member.name)
        source.extractall(destination, members=members)


def verify_runtime(prefix, *, env=None, command=run):
    """Inspect the staged ELF dependency chain, then help only; never enumerate USB."""
    prefix = Path(prefix).resolve()
    env = clean_environment(env)
    library = prefix / "lib/librtlsdr.so.0"
    if not library.is_file() or not library.resolve().is_relative_to(prefix / "lib"):
        raise ValueError("The runtime is missing its own librtlsdr.so.0")
    data = library.read_bytes()
    if not all(marker in data for marker in MARKERS):
        raise ValueError("The library lacks the reviewed V4 and V4L support announcements")
    inspected = {}
    for tool in TOOLS:
        binary = prefix / "bin" / tool
        if not binary.is_file() or binary.is_symlink() or not os.access(binary, os.X_OK):
            raise ValueError("Missing executable in matched RTL-SDR runtime: %s" % tool)
        dynamic = command(["readelf", "-d", binary], env=env)
        if not re.search(r"\(RPATH\).*\[" + re.escape(RPATH) + r"\]", dynamic):
            raise ValueError("%s does not have the private runtime RPATH" % tool)
        if "(RUNPATH)" in dynamic or not re.search(r"\(NEEDED\).*\[librtlsdr\.so\.0\]", dynamic):
            raise ValueError("%s does not require the matched RTL-SDR library" % tool)
        linked = command(["ldd", binary], env=env)
        match = re.search(r"^\s*librtlsdr\.so\.0\s+=>\s+(.+?)\s+\(0x[0-9a-f]+\)", linked, re.MULTILINE)
        if "not found" in linked or match is None or Path(match.group(1)).resolve() != library.resolve():
            raise ValueError("%s resolves a missing or different RTL-SDR library" % tool)
        # In this pinned release, -h exits from getopt/usage before device search.
        # rtl_adsb treats -h as an unknown option and also exits through usage.
        help_text = command([binary, "-h"], env=env, timeout=10, codes=(0, 1))
        if (tool not in help_text or not re.search(r"\bUs(?:e|age):", help_text)
                or any(word in help_text for word in
                ("Using device", "Found 1 device", "No supported devices found"))):
            raise ValueError("%s did not return the expected offline help" % tool)
        inspected[tool] = {"sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                           "library": "lib/" + library.resolve().name}
    return {"schema": 1, "upstream": SOURCE_URL, "source_commit": COMMIT, "version": VERSION,
            "architecture": platform.machine(), "tools": inspected,
            "library_sha256": hashlib.sha256(data).hexdigest(),
            "rpath": RPATH, "radio_tested": False}


def build(source, output, *, jobs=2, command=run):
    """Build a clean pinned tree into a new output directory. Never install it."""
    if platform.system() != "Linux":
        raise ValueError("Build on the native Linux architecture the receiver will use")
    if os.geteuid() == 0:
        raise ValueError("Run the staging build as a normal user, without sudo")
    if not 1 <= jobs <= 16:
        raise ValueError("Parallel jobs must be between 1 and 16")
    env = clean_environment()
    source, output = Path(source).resolve(), Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise ValueError("Output already exists; choose a new staging directory")
    found = command(["git", "-C", source, "rev-parse", "HEAD"], env=env).strip()
    if found != COMMIT:
        raise ValueError("Source must be checked out at reviewed commit " + COMMIT)
    if command(["git", "-C", source, "status", "--porcelain", "--untracked-files=all"], env=env).strip():
        raise ValueError("Source checkout has changes; use the unmodified reviewed source")
    # Build an archive of the commit, not the checkout: ignored build files,
    # custom Git hooks and in-tree generated headers cannot affect it.
    output.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="quartermaster-rtl-build-") as temporary:
        work = Path(temporary)
        archive = output / ("rtl-sdr-%s-source.tar" % VERSION)
        command(["git", "-C", source, "archive", "--format=tar", "--output", archive, COMMIT], env=env)
        src, built, stage = work / "source", work / "build", output / "stage"
        extract_source(archive, src)
        command(["cmake", "-S", src, "-B", built, "-DCMAKE_BUILD_TYPE=Release",
                 "-DCMAKE_INSTALL_PREFIX=" + PREFIX, "-DCMAKE_INSTALL_LIBDIR=lib",
                 "-DCMAKE_INSTALL_RPATH=" + RPATH, "-DCMAKE_INSTALL_RPATH_USE_LINK_PATH=OFF",
                 "-DCMAKE_EXE_LINKER_FLAGS=-Wl,--disable-new-dtags",
                 "-DCMAKE_SHARED_LINKER_FLAGS=-Wl,--disable-new-dtags",
                 "-DINSTALL_UDEV_RULES=OFF", "-DDETACH_KERNEL_DRIVER=OFF", "-DENABLE_ZEROCOPY=OFF"],
                env=env, timeout=120)
        command(["cmake", "--build", built, "--parallel", str(jobs)], env=env, timeout=600)
        command(["cmake", "--install", built], env=dict(env, DESTDIR=str(stage)), timeout=120)
        prefix = stage / PREFIX.lstrip("/")
        report = verify_runtime(prefix, env=env, command=command)
        report["source_archive_sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        license_path = prefix / "share/licenses/rtl-sdr"
        license_path.mkdir(parents=True)
        shutil.copyfile(src / "COPYING", license_path / "COPYING")
        (prefix / "runtime.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        (output / "validation.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        return prefix


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="Local clean checkout at the reviewed commit")
    parser.add_argument("--out", type=Path, help="New staging output directory")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--verify", type=Path, help="Inspect an already staged runtime, without opening USB")
    args = parser.parse_args()
    try:
        if args.verify:
            if args.source or args.out:
                parser.error("--verify is separate from --source/--out")
            print(json.dumps(verify_runtime(args.verify), indent=2))
        elif args.source and args.out:
            print(build(args.source, args.out, jobs=args.jobs))
        else:
            parser.error("Provide --source and --out, or --verify")
    except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
        parser.exit(1, "%s\n" % exc)


if __name__ == "__main__":
    main()
