#!/usr/bin/env python3
"""Package mt7921u modules built on a Raspberry Pi: one .ko file per kernel, named by what it was built for."""

import argparse
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parents[1]
SOURCE = HERE / "packaging/alfa-driver"
PACKAGE = "quartermaster-alfa-driver"
MAINTAINER = "Valleytech Solutions <178694271+valleytechsolutions@users.noreply.github.com>"
FIELD = re.compile(rb"(?:^|\x00)(vermagic|version|license)=([^\x00]*)")
CONTROL = """Package: %s
Version: %s
Architecture: arm64
Maintainer: %s
Depends: python3, kmod
Section: kernel
Priority: optional
Homepage: https://github.com/valleytechsolutions/Quartermaster
Description: MT7921AU Wi-Fi driver that needs one USB channel
 Lets more MT7921AU USB adapters work together on the CardputerZero and the
 Raspberry Pi Zero 2 W. Kernels: %s.
 Other kernels keep the driver they came with.
"""


def facts(path):
    data = path.read_bytes()
    if data[:4] != b"\x7fELF" or data[18:20] != b"\xb7\x00":
        raise SystemExit("%s is not an uncompressed arm64 module" % path)
    found = {key.decode(): value.decode("ascii", "replace") for key, value in FIELD.findall(data)}
    if not found.get("version", "").startswith("quartermaster"):
        raise SystemExit("%s was not built with the patch in packaging/alfa-driver/source" % path)
    return found


def build(out, version, modules):
    with tempfile.TemporaryDirectory(prefix="driver-deb-") as folder:
        stage = Path(folder) / "root"
        home = stage / "usr/lib" / PACKAGE
        releases = []
        for module in modules:
            magic = facts(module)["vermagic"].split()
            if "modversions" not in magic:
                raise SystemExit("%s does not carry symbol versions" % module)
            releases.append(magic[0])
            place = home / "modules" / magic[0] / "mt7921u.ko"
            place.parent.mkdir(parents=True)
            shutil.copyfile(module, place)
        shutil.copyfile(SOURCE / "driver.py", home / "driver.py")
        doc = stage / "usr/share/doc" / PACKAGE
        shutil.copytree(SOURCE / "source", doc / "source")
        shutil.copyfile(SOURCE / "README.md", doc / "README.md")
        (doc / "copyright").write_text(
            "mt7921u.ko is built from Linux, drivers/net/wireless/mediatek/mt76/mt7921/usb.c, with the patch in\n"
            "source/. Copyright (C) 2022 MediaTek Inc. Author: Lorenzo Bianconi <lorenzo@kernel.org>.\n"
            "License of the module: Dual BSD/GPL. See /usr/share/common-licenses/GPL-2.\n\n"
            "driver.py and the packaging: Copyright (c) 2027 Valleytech Custom Solutions (Your Pal Kal), GPL-3.0-only.\n"
            "See /usr/share/common-licenses/GPL-3.\n", encoding="utf-8")
        for hook in ("postinst.d", "header_postinst.d"):
            place = stage / "etc/kernel" / hook / PACKAGE
            place.parent.mkdir(parents=True)
            shutil.copyfile(SOURCE / "kernel-hook", place)
        control = stage / "DEBIAN"
        control.mkdir()
        (control / "control").write_text(CONTROL % (PACKAGE, version, MAINTAINER, ", ".join(releases)), encoding="utf-8")
        (control / "conffiles").write_text("".join("/etc/kernel/%s/%s\n" % (hook, PACKAGE)
                                                  for hook in ("postinst.d", "header_postinst.d")))
        for name in ("postinst", "prerm"):
            shutil.copyfile(SOURCE / name, control / name)
        runnable = {home / "driver.py", control / "postinst", control / "prerm",
                    *(stage / "etc/kernel").glob("*/" + PACKAGE)}
        for path in stage.rglob("*"):
            path.chmod(0o755 if path.is_dir() or path in runnable else 0o644)
        stage.chmod(0o755)
        out.mkdir(parents=True, exist_ok=True)
        deb = out / ("%s_%s_arm64.deb" % (PACKAGE, version))
        subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", str(stage), str(deb)], check=True)
        return deb


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("modules", nargs="+", type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--out", type=Path, default=HERE / "build")
    args = parser.parse_args()
    print(build(args.out, args.version, args.modules))
