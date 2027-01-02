#!/usr/bin/env python3
"""Put the one-stream mt7921u driver beside each kernel it was built for, and nowhere else.

A module works on another kernel only when every symbol it uses has the same version there. Without that proof the
kernel keeps the driver it came with. Nothing is compiled, and the original driver is never changed.
"""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

NAME = "mt7921u"
BUILD = "quartermaster"
STORE = Path("/usr/lib/quartermaster-alfa-driver/modules")
MODULES = Path("/lib/modules")
RELEASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+~_-]*\Z")
SYMBOL = re.compile(r"0x([0-9a-f]+)\s+(\S+)")


def _output(*command):
    try:
        found = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return found.stdout if found.returncode == 0 else ""


def version(path):
    return _output("modinfo", "-F", "version", str(path)).strip()


def needed(path):
    return {name: int(crc, 16) for crc, name in SYMBOL.findall(_output("modprobe", "--dump-modversions", str(path)))}


def offered(folder):
    """The symbol versions of a kernel, from its headers package. Empty when it is not installed."""
    try:
        lines = (folder / "build" / "Module.symvers").read_text().splitlines()
    except (OSError, UnicodeError):
        return {}
    found = {}
    for line in lines:
        match = SYMBOL.match(line)
        if match:
            found[match[2]] = int(match[1], 16)
    return found


def choose(release, folder, store=STORE):
    """The build for exactly this kernel, or one whose every symbol version matches it."""
    exact = store / release / (NAME + ".ko")
    if exact.is_file():
        return exact
    symbols = offered(folder)
    if not symbols:
        return None
    for path in sorted(store.glob("*/%s.ko" % NAME), reverse=True):
        wanted = needed(path)
        if wanted and all(symbols.get(name) == crc for name, crc in wanted.items()):
            return path
    return None


def target(folder):
    return folder / "updates" / (NAME + ".ko")


def ours(path):
    return version(path).startswith(BUILD)


def others(folder):
    """Another mt7921u that somebody installed for this kernel: theirs wins."""
    return [path for path in (folder / "updates").glob("**/%s.ko*" % NAME) if path != target(folder) or not ours(path)]


def install(release, modules=MODULES, store=STORE):
    folder = modules / release
    if not RELEASE.match(release) or not (folder / "kernel").is_dir():
        return "no such kernel"
    if others(folder):
        return "another mt7921u driver is installed, left alone"
    source, place = choose(release, folder, store), target(folder)
    if source is None:
        if place.is_file():
            place.unlink()
            _depmod(release)
        return "no matching build, using the kernel's own driver"
    place.parent.mkdir(exist_ok=True)
    waiting = place.with_name("." + place.name + ".new")
    shutil.copyfile(source, waiting)
    waiting.chmod(0o644)
    with open(waiting, "rb") as written:
        os.fsync(written.fileno())
    os.replace(waiting, place)
    if not _depmod(release):
        place.unlink()
        _depmod(release)
        return "the module list could not be updated, using the kernel's own driver"
    return "installed"


def remove(release, modules=MODULES):
    place = target(modules / release)
    if not RELEASE.match(release) or not place.is_file() or not ours(place):
        return "nothing to remove"
    place.unlink()
    _depmod(release)
    return "removed"


def _depmod(release):
    try:
        return subprocess.run(["depmod", release], timeout=300, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def releases(modules=MODULES):
    try:
        return sorted(path.name for path in modules.iterdir() if (path / "kernel").is_dir())
    except OSError:
        return []


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("install", "remove"))
    parser.add_argument("release", nargs="?", help="one kernel release; every installed kernel without it")
    args = parser.parse_args(argv)
    for release in [args.release] if args.release else releases():
        print("mt7921u for %s: %s" % (release, (install if args.action == "install" else remove)(release)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
