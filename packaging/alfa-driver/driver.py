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
MT76 = "kernel/drivers/net/wireless/mediatek/mt76"
UNDO = ".quartermaster-alfa-driver"
ROOM = 32 << 20     # a full disk leaves depmod with a cut off list, and then no module loads
FAILED = "the module list could not be updated, nothing was changed. Is the disk full?"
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


def _headers(folder):
    """The symbol versions of a kernel, from its headers package. Empty when it is not installed."""
    try:
        lines = (folder / "build" / "Module.symvers").read_text().splitlines()
    except (OSError, UnicodeError):
        return {}
    return {match[2]: int(match[1], 16) for match in map(SYMBOL.match, lines) if match}


def _drivers(folder):
    """The symbol versions that the kernel's own MediaTek drivers were built with."""
    found = {}
    for path in sorted((folder / MT76).glob("**/*.ko*")):
        found.update(needed(path))
    return found


def _fits(path, symbols, partly=False):
    wanted = needed(path)
    known = {name: crc for name, crc in wanted.items() if name in symbols}
    return bool(known) and (partly or len(known) == len(wanted)) and all(symbols[name] == crc for name, crc in known.items())


def choose(release, folder, store=STORE):
    """The build for exactly this kernel, or one whose every symbol version matches it."""
    exact, symbols = store / release / (NAME + ".ko"), _headers(folder)
    if not symbols:
        return exact if exact.is_file() and _fits(exact, _drivers(folder), partly=True) else None
    for path in [exact] + sorted(store.glob("*/%s.ko" % NAME), reverse=True):
        if _fits(path, symbols):
            return path
    return None


def target(folder):
    return folder / "updates" / (NAME + ".ko")


def ours(path):
    return version(path).startswith(BUILD)


def others(folder):
    """Another mt7921u that somebody installed for this kernel: theirs wins."""
    places = [path for path in folder.iterdir() if path.is_dir() and not path.name.startswith(".") and
              path.name not in ("kernel", "build", "source")]
    return [path for place in places for path in place.glob("**/%s.ko*" % NAME)
            if path != target(folder) or not ours(path)]


def install(release, modules=MODULES, store=STORE):
    folder = modules / release
    if not RELEASE.match(release) or not (folder / "kernel").is_dir():
        return "no such kernel"
    _finish(folder)
    found, source = others(folder), None
    if not found:
        source = choose(release, folder, store)
    if (source is not None or ours(target(folder))) and not _change(source, folder):
        return FAILED
    if found:
        return "another mt7921u driver is installed, left alone"
    return "installed" if source is not None else "no matching build, using the kernel's own driver"


def remove(release, modules=MODULES):
    folder = modules / release
    if not RELEASE.match(release) or not folder.is_dir():
        return "nothing to remove"
    _finish(folder)
    if not ours(target(folder)):
        return "nothing to remove"
    if not (folder / "kernel").is_dir():
        target(folder).unlink()
        return "removed"
    return "removed" if _change(None, folder) else FAILED


def _change(source, folder):
    """Put source (or nothing) in place and list it. On failure the driver and the lists from before come back."""
    place, undo, waiting = target(folder), folder / UNDO, folder / (UNDO + ".new")
    try:
        if shutil.disk_usage(folder).free < ROOM:
            return False
        waiting.mkdir()
        for path in folder.glob("modules.*"):
            shutil.copy2(path, waiting)
        if place.is_file():
            shutil.copy2(place, waiting / "before")
        else:
            (waiting / "absent").touch()
        os.sync()
        os.rename(waiting, undo)
    except OSError:
        shutil.rmtree(waiting, ignore_errors=True)
        return False
    try:
        if source is None:
            # List the kernel's own driver first, so the list never names a file that is gone.
            (undo / "search.conf").write_text("search built-in updates\n")
            done = _depmod(folder.name, "-C", str(undo / "search.conf"))
            if done:
                place.unlink()
        else:
            place.parent.mkdir(exist_ok=True)
            shutil.copyfile(source, undo / "next")
            (undo / "next").chmod(0o644)
            os.replace(undo / "next", place)
            done = True
        done = done and _depmod(folder.name)
    except OSError:
        done = False
    if not done:
        _restore(folder)
    _forget(folder)
    return done


def _forget(folder):
    os.sync()
    waiting = folder / (UNDO + ".new")
    os.rename(folder / UNDO, waiting)
    shutil.rmtree(waiting, ignore_errors=True)


def _restore(folder):
    """Only renames and deletions: this must work on a full disk, and again after it was interrupted itself."""
    place, undo = target(folder), folder / UNDO
    if (undo / "before").is_file():
        os.replace(undo / "before", place)
    elif (undo / "absent").is_file():
        place.unlink(missing_ok=True)
    for path in undo.glob("modules.*"):
        os.replace(path, folder / path.name)


def _finish(folder):
    """Clean up after a change that was interrupted, for example by a power cut."""
    shutil.rmtree(folder / (UNDO + ".new"), ignore_errors=True)
    if (folder / UNDO).is_dir():
        _restore(folder)
        _forget(folder)
        if shutil.disk_usage(folder).free >= ROOM:
            _depmod(folder.name)


def _depmod(release, *options):
    try:
        return subprocess.run(["depmod", *options, release], timeout=300, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def releases(action, modules=MODULES):
    """Every installed kernel, and for a removal also what is left of a kernel that is gone."""
    try:
        return sorted(path.name for path in modules.iterdir()
                      if (path / "kernel").is_dir() or
                      action == "remove" and (target(path).is_file() or (path / UNDO).is_dir()))
    except OSError:
        return []


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("install", "remove"))
    parser.add_argument("release", nargs="?", help="one kernel release; every installed kernel without it")
    args = parser.parse_args(argv)
    act, failed = install if args.action == "install" else remove, False
    for release in [args.release] if args.release else releases(args.action):
        try:
            result = act(release)
        except OSError as error:
            result = "%s. %s" % (FAILED, error)
        failed = failed or result.startswith(FAILED)
        print("mt7921u for %s: %s" % (release, result))
    return int(failed and args.action == "remove")


if __name__ == "__main__":
    sys.exit(main())
