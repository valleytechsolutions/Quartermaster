#!/usr/bin/env python3
"""Cross-build the packaged RTL-SDR runtimes for Debian 12+ without opening a radio.

One pinned Osmocom source produces every packaged ABI. Each sysroot is an extracted
set of Debian 12 packages (libusb-1.0-0, libusb-1.0-0-dev and libudev1), so nothing
is installed on the build host. ARM tools are started under qemu-user for their
offline help only; that establishes loading and execution, not reception.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from quartermaster.system import rtl_tools
from tools import build_rtl_runtime as runtime

SOURCE_NAME = "rtl-sdr-%s-source.tar.xz" % runtime.VERSION
TARGETS = {
    "armv7l": ("armhf", "arm-linux-gnueabihf", "arm-linux-gnueabihf-", "qemu-arm"),
    "aarch64": ("arm64", "aarch64-linux-gnu", "aarch64-linux-gnu-", "qemu-aarch64"),
    "x86_64": ("amd64", "x86_64-linux-gnu", "", None),
}
MAX_GLIBC = (2, 36)


def glibc_required(symbols):
    versions = {tuple(map(int, word.split("."))) for word in re.findall(r"GLIBC_(\d+(?:\.\d+)+)", symbols)}
    if not versions or max(versions) > MAX_GLIBC:
        raise ValueError("The runtime requires a newer libc than Debian 12")
    return ".".join(map(str, max(versions)))


def verify(prefix, machine, sysroot, *, env, command=runtime.run):
    """Check linkage and execute help through the target's own loader."""
    _, triplet, cross, emulator = TARGETS[machine]
    libraries = Path(sysroot) / "usr/lib" / triplet
    library = prefix / "lib/librtlsdr.so.0"
    if not all(marker in library.read_bytes() for marker in runtime.MARKERS):
        raise ValueError("The library lacks the reviewed V4 and V4L support announcements")
    glibc = {}
    for member in ("lib/librtlsdr.so.0", *("bin/" + name for name in rtl_tools.TOOLS)):
        path = prefix / member
        rtl_tools.check_elf(path.read_bytes(), machine)
        glibc[member] = glibc_required(command([cross + "objdump", "-T", path], env=env))
        if member.startswith("lib/"):
            continue
        dynamic = command([cross + "readelf", "-d", path], env=env)
        if (not re.search(r"\(RPATH\).*\[" + re.escape(runtime.RPATH) + r"\]", dynamic) or "(RUNPATH)" in dynamic
                or not re.search(r"\(NEEDED\).*\[librtlsdr\.so\.0\]", dynamic)):
            raise ValueError("%s is not bound to its own RTL-SDR library" % member)
        # Only libusb and libudev come from the sysroot; the private RPATH must
        # already have resolved librtlsdr ahead of this search path.
        settings = {"LD_LIBRARY_PATH": str(libraries)}
        launch = [path]
        if emulator:
            launch = [emulator, "-L", "/usr/" + triplet]
            for key, value in settings.items():
                launch += ["-E", key + "=" + value]
            launch.append(path)
        trace = ([*launch[:-1], "-E", "LD_TRACE_LOADED_OBJECTS=1", path] if emulator else [path])
        native = dict(env) if emulator else dict(env, **settings)
        linked = command(trace, env=native if emulator else dict(native, LD_TRACE_LOADED_OBJECTS="1"))
        match = re.search(r"librtlsdr\.so\.0 => (.+?) \(0x", linked)
        if "not found" in linked or match is None or Path(match.group(1)).resolve() != library.resolve():
            raise ValueError("%s resolves a missing or different RTL-SDR library" % member)
        text = command([*launch, "-h"], env=native, timeout=20, codes=(0, 1))
        if path.name not in text or not re.search(r"\bUs(?:e|age):", text) or "Using device" in text:
            raise ValueError("%s did not return the expected offline help" % member)
    return glibc


def build_target(source, machine, sysroot, work, *, env, command=runtime.run):
    _, triplet, cross, _ = TARGETS[machine]
    libraries = Path(sysroot).resolve() / "usr/lib" / triplet
    if not (libraries / "pkgconfig/libusb-1.0.pc").is_file():
        raise ValueError("The %s sysroot lacks the libusb development files" % machine)
    env = dict(env, PKG_CONFIG_LIBDIR=str(libraries / "pkgconfig"), PKG_CONFIG_SYSROOT_DIR=str(Path(sysroot).resolve()))
    linker = "-Wl,--disable-new-dtags -Wl,--build-id=none -Wl,-rpath-link,%s" % libraries
    built, stage = work / (machine + "-build"), work / (machine + "-stage")
    command(["cmake", "-S", source, "-B", built, "-DCMAKE_SYSTEM_NAME=Linux",
             "-DCMAKE_SYSTEM_PROCESSOR=" + machine, "-DCMAKE_C_COMPILER=" + (cross + "gcc"),
             "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_INSTALL_PREFIX=/runtime", "-DCMAKE_INSTALL_LIBDIR=lib",
             "-DCMAKE_INSTALL_RPATH=" + runtime.RPATH, "-DCMAKE_INSTALL_RPATH_USE_LINK_PATH=OFF",
             "-DCMAKE_C_FLAGS=-fno-ident -ffile-prefix-map=%s=." % source,
             "-DCMAKE_EXE_LINKER_FLAGS=" + linker, "-DCMAKE_SHARED_LINKER_FLAGS=" + linker,
             "-DINSTALL_UDEV_RULES=OFF", "-DDETACH_KERNEL_DRIVER=OFF", "-DENABLE_ZEROCOPY=OFF"],
            env=env, timeout=120)
    command(["cmake", "--build", built, "--parallel", "2"], env=env, timeout=600)
    command(["cmake", "--install", built, "--strip"], env=dict(env, DESTDIR=str(stage)), timeout=120)
    return stage / "runtime"


def build(archive, sysroots, output):
    if os.name == "nt" or os.geteuid() == 0:
        raise ValueError("Build on Linux as a normal user, without sudo")
    env, archive, output = runtime.clean_environment(), Path(archive).resolve(), Path(output)
    raw = archive.read_bytes()
    if hashlib.sha256(raw).hexdigest() != rtl_tools.SOURCE_ARCHIVE_SHA256:
        raise ValueError("The source archive differs from the reviewed release")
    with tempfile.TemporaryDirectory(prefix="qm-rtl-assets-") as directory:
        work, made = Path(directory), {}
        source = work / "source"
        runtime.extract_source(archive, source)
        for machine, (debian, _, cross, _) in TARGETS.items():
            sysroot = Path(sysroots) / debian
            staged = build_target(source, machine, sysroot, work, env=env)
            prefix = work / "assets" / machine
            for folder in ("bin", "lib"):
                (prefix / folder).mkdir(parents=True)
            # Packages and ZIP files carry one regular library file, not a link chain.
            shutil.copyfile(staged / "lib/librtlsdr.so.0", prefix / "lib/librtlsdr.so.0")
            for name in rtl_tools.TOOLS:
                shutil.copyfile(staged / "bin" / name, prefix / "bin" / name)
                (prefix / "bin" / name).chmod(0o755)
            glibc = verify(prefix, machine, sysroot, env=env)
            digest = lambda name: hashlib.sha256((prefix / name).read_bytes()).hexdigest()
            receipt = {"schema": 1, "upstream": runtime.SOURCE_URL, "source_commit": runtime.COMMIT,
                       "version": runtime.VERSION, "architecture": machine, "rpath": runtime.RPATH,
                       "source_archive_sha256": rtl_tools.SOURCE_ARCHIVE_SHA256,
                       "library_sha256": digest("lib/librtlsdr.so.0"),
                       "tools": {name: {"sha256": digest("bin/" + name), "library": "lib/librtlsdr.so.0"}
                                 for name in rtl_tools.TOOLS},
                       "glibc_required": max(glibc.values(), key=lambda word: tuple(map(int, word.split(".")))),
                       "compiler": runtime.run([cross + "gcc", "--version"], env=env).splitlines()[0],
                       "verification": "emulated" if TARGETS[machine][3] else "native", "radio_tested": False}
            (prefix / "runtime.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
            made[machine] = prefix
        for machine, prefix in made.items():
            shutil.rmtree(output / machine, ignore_errors=True)
            shutil.copytree(prefix, output / machine)
        shutil.copyfile(source / "COPYING", output / "COPYING")
        if archive != (output / SOURCE_NAME).resolve():
            (output / SOURCE_NAME).write_bytes(raw)
    return rtl_tools.validate_package(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=rtl_tools.BUNDLE / SOURCE_NAME)
    parser.add_argument("--sysroots", type=Path, required=True, help="Folder with arm64, armhf and amd64 sysroots")
    parser.add_argument("--out", type=Path, default=rtl_tools.BUNDLE)
    args = parser.parse_args()
    try:
        for path in build(args.source, args.sysroots, args.out):
            print(path)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, "%s\n" % exc)


if __name__ == "__main__":
    main()
