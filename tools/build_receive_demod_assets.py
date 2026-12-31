#!/usr/bin/env python3
"""Build small receive-only helpers for Debian 12+ without touching a receiver."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from quartermaster.system import receive_demod

TARGETS = {
    "armv7l": ("arm-linux-gnueabihf-gcc", "arm-linux-gnueabihf-objdump", "qemu-arm", "/usr/arm-linux-gnueabihf"),
    "aarch64": ("aarch64-linux-gnu-gcc", "aarch64-linux-gnu-objdump", "qemu-aarch64", "/usr/aarch64-linux-gnu"),
    "x86_64": ("cc", "objdump", None, None),
}
FLAGS = ("-O3", "-std=c99", "-Wall", "-Wextra", "-Werror", "-fno-ident", "-Wl,--build-id=none")


def build(output, targets):
    output = Path(output)
    source = receive_demod.SOURCE.read_bytes().replace(b"\r\n", b"\n")
    result = {"schema": 1, "protocol": receive_demod.PROTOCOL,
              "source_sha256": hashlib.sha256(source).hexdigest(), "targets": {}}
    with tempfile.TemporaryDirectory(prefix="qm-receive-build-") as directory:
        work = Path(directory)
        (work / "receive_demod.c").write_bytes(source)
        for target in targets:
            compiler, objdump, emulator, sysroot = TARGETS[target]
            if not shutil.which(compiler) or not shutil.which(objdump) or emulator and not shutil.which(emulator):
                raise ValueError("Missing build or verification tools for " + target)
            binary = work / target
            command = [compiler, *FLAGS, "receive_demod.c", "-lm", "-o", str(binary)]
            subprocess.run(command, cwd=work, check=True, capture_output=True, timeout=60)
            symbols = subprocess.check_output([objdump, "-T", str(binary)], text=True, timeout=10)
            versions = sorted({tuple(map(int, version.split("."))) for version in re.findall(r"GLIBC_(\d+(?:\.\d+)+)", symbols)})
            if not versions or max(versions) > (2, 36):
                raise ValueError("Helper requires a newer libc than Debian 12: " + target)
            launch = [emulator, "-L", sysroot, str(binary)] if emulator else [str(binary)]
            protocol = subprocess.check_output([*launch, "--protocol"], text=True, timeout=10).strip()
            tested = subprocess.check_output([*launch, "--self-test"], text=True, timeout=30).strip()
            if protocol != receive_demod.PROTOCOL or tested != "SELF-TEST PASS":
                raise ValueError("Helper protocol or self-test failed: " + target)
            raw = binary.read_bytes()
            elf_class, elf_machine = receive_demod.MACHINES[target]
            if raw[:4] != b"\x7fELF" or raw[4] != elf_class or raw[5] != 1 or int.from_bytes(raw[18:20], "little") != elf_machine:
                raise ValueError("Compiler produced the wrong architecture: " + target)
            destination = output / target / "receive-demod"
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(raw)
            destination.chmod(0o755)
            result["targets"][target] = {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
                "compiler": subprocess.check_output([compiler, "--version"], text=True, timeout=10).splitlines()[0],
                "flags": list(FLAGS), "glibc_required": ".".join(map(str, max(versions))),
                "self_test": tested, "verification": "emulated" if emulator else "native"}
    if receive_demod.SOURCE.read_bytes().replace(b"\r\n", b"\n") != source:
        raise ValueError("Helper source changed during the build")
    (output / "manifest.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=receive_demod.ASSETS)
    parser.add_argument("--targets", nargs="+", choices=TARGETS, default=list(TARGETS))
    args = parser.parse_args()
    print(json.dumps(build(args.out, args.targets), indent=2))
