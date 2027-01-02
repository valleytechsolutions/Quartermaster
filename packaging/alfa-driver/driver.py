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
FAILED = "the module list could not be updated, nothing was changed"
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
    exact, symbols = store / release / (NAME + ".ko"), offered(folder)
    if not symbols:
        return exact if exact.is_file() else None
    for path in [exact] + sorted(store.glob("*/%s.ko" % NAME), reverse=True):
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
    place = target(folder)
    if others(folder):
        if place.is_file() and ours(place) and not _put(None, place, release):
            return FAILED
        return "another mt7921u driver is installed, left alone"
    source = choose(release, folder, store)
    if source is None:
        if place.is_file() and not _put(None, place, release):
            return FAILED
        return "no matching build, using the kernel's own driver"
    return "installed" if _put(source, place, release) else FAILED


def remove(release, modules=MODULES):
    place = target(modules / release)
    if not RELEASE.match(release) or not place.is_file() or not ours(place):
        return "nothing to remove"
    if (modules / release / "kernel").is_dir():
        return "removed" if _put(None, place, release) else FAILED
    place.unlink()
    return "removed"


def _put(source, place, release):
    """Put source (or nothing) in place and index it. On failure the file before it comes back with its index."""
    place.parent.mkdir(exist_ok=True)
    waiting, before = (place.with_name("." + place.name + end) for end in (".new", ".old"))
    before.unlink(missing_ok=True)
    if source is not None:
        shutil.copyfile(source, waiting)
        waiting.chmod(0o644)
        with open(waiting, "rb") as written:
            os.fsync(written.fileno())
    if place.is_file():
        os.link(place, before)
    if source is not None:
        os.replace(waiting, place)
    else:
        place.unlink()
    done = _depmod(release)
    if not done:
        if before.is_file():
            os.replace(before, place)
        else:
            place.unlink()
        _depmod(release)
    before.unlink(missing_ok=True)
    return done


def _depmod(release):
    try:
        return subprocess.run(["depmod", release], timeout=300, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def releases(action, modules=MODULES):
    """Every installed kernel, and for a removal also what is left of a kernel that is gone."""
    try:
        return sorted(path.name for path in modules.iterdir()
                      if (path / "kernel").is_dir() or action == "remove" and target(path).is_file())
    except OSError:
        return []


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("install", "remove"))
    parser.add_argument("release", nargs="?", help="one kernel release; every installed kernel without it")
    args = parser.parse_args(argv)
    act, failed = install if args.action == "install" else remove, False
    for release in [args.release] if args.release else releases(args.action):
        result = act(release)
        failed = failed or result == FAILED
        print("mt7921u for %s: %s" % (release, result))
    return int(failed and args.action == "remove")


if __name__ == "__main__":
    sys.exit(main())
