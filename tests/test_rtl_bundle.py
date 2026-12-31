"""The packaged runtime serves an attached V4L and changes nothing for other receivers."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

import pytest

from quartermaster.aircraft import adsb
from quartermaster.system import receive_demod, rtl_tools, sticks
from tools import build_rtl_runtime, build_rtl_runtime_assets

V4L = sticks.Stick("1-1", "0bda:2838", sticks.V4_MAKER, sticks.V4L_PRODUCT, "1", "")
V4 = V4L._replace(product=sticks.V4_PRODUCT)
V3 = V4L._replace(product="Blog V3")
SYSTEM = lambda name: "/system/" + name


def attached(*items):
    return lambda: {str(index): item for index, item in enumerate(items)}


@pytest.fixture(autouse=True)
def arm64_host(monkeypatch):
    for name in (rtl_tools.ENVIRONMENT, *rtl_tools.LOADER_OVERRIDES):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(receive_demod.platform, "machine", lambda: "aarch64")
    monkeypatch.setattr(receive_demod.struct, "calcsize", lambda kind: 8)


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    root = tmp_path / "rtl-runtime"
    shutil.copytree(rtl_tools.BUNDLE, root)
    for path in root.glob("*/bin/*"):
        path.chmod(0o755)
    monkeypatch.setattr(rtl_tools, "BUNDLE", root)
    return root


def test_shipped_runtimes_are_complete_for_every_packaged_abi():
    assert {path.name for path in rtl_tools.validate_package()} == set(receive_demod.MACHINES)
    assert rtl_tools.SOURCE_COMMIT == build_rtl_runtime.COMMIT
    for path in rtl_tools.validate_package():
        receipt = json.loads((path / "runtime.json").read_bytes())
        assert receipt["architecture"] == path.name and receipt["radio_tested"] is False
        assert tuple(map(int, receipt["glibc_required"].split("."))) <= build_rtl_runtime_assets.MAX_GLIBC
        library = (path / "lib/librtlsdr.so.0").read_bytes()
        assert all(marker in library for marker in build_rtl_runtime.MARKERS)


def test_corresponding_source_contains_only_ordinary_files():
    archive = rtl_tools.BUNDLE / build_rtl_runtime_assets.SOURCE_NAME
    with tarfile.open(archive) as source:
        assert all(item.isfile() or item.isdir() for item in source)
        assert source.extractfile("COPYING").read() == (rtl_tools.BUNDLE / "COPYING").read_bytes()


@pytest.mark.parametrize("found", [attached(), attached(V3), attached(V4), attached(V3, V4)])
def test_other_receivers_keep_their_existing_tools_without_reading_the_bundle(monkeypatch, found):
    monkeypatch.setattr(rtl_tools, "bundled", lambda: pytest.fail("Bundle was consulted"))
    for name in rtl_tools.TOOLS:
        assert rtl_tools.find(name, SYSTEM, environ={}, attached=found) == "/system/" + name


@pytest.mark.parametrize("found", [attached(V4L), attached(V3, V4L)])
def test_attached_v4l_uses_one_matched_runtime_for_every_tool(bundle, found):
    for name in rtl_tools.TOOLS:
        assert Path(rtl_tools.find(name, SYSTEM, environ={}, attached=found)) == bundle / "aarch64/bin" / name
    assert rtl_tools.find("hackrf_transfer", SYSTEM, environ={}, attached=found) == "/system/hackrf_transfer"


def test_aircraft_reception_uses_the_same_choice(bundle, monkeypatch):
    monkeypatch.setattr(rtl_tools.find, "__kwdefaults__", {"environ": None, "attached": attached(V4L)})
    assert Path(adsb.find_rtl_adsb(SYSTEM)) == bundle / "aarch64/bin/rtl_adsb"
    monkeypatch.setattr(rtl_tools.find, "__kwdefaults__", {"environ": None, "attached": attached(V3)})
    assert adsb.find_rtl_adsb(SYSTEM) == "/system/rtl_adsb"


@pytest.mark.parametrize("machine", ["armv6l", "riscv64"])
def test_unpackaged_abi_keeps_system_tools(bundle, monkeypatch, machine):
    monkeypatch.setattr(receive_demod.platform, "machine", lambda: machine)
    monkeypatch.setattr(receive_demod.struct, "calcsize", lambda kind: 4 if machine == "armv6l" else 8)
    assert rtl_tools.find("rtl_fm", SYSTEM, environ={}, attached=attached(V4L)) == "/system/rtl_fm"


def test_32_bit_userland_on_a_64_bit_kernel_gets_32_bit_tools(bundle, monkeypatch):
    monkeypatch.setattr(receive_demod.struct, "calcsize", lambda kind: 4)
    assert Path(rtl_tools.find("rtl_fm", SYSTEM, environ={}, attached=attached(V4L))) == bundle / "armv7l/bin/rtl_fm"


@pytest.mark.parametrize("member", ["bin/rtl_fm", "bin/rtl_test", "lib/librtlsdr.so.0", "runtime.json"])
def test_damaged_bundle_is_never_run(bundle, member):
    (bundle / "aarch64" / member).write_bytes(b"damaged")
    assert rtl_tools.find("rtl_fm", SYSTEM, environ={}, attached=attached(V4L)) == "/system/rtl_fm"
    with pytest.raises(ValueError):
        rtl_tools.validate_package(bundle)


@pytest.mark.parametrize("name", rtl_tools.LOADER_OVERRIDES)
def test_loader_override_does_not_reach_the_bundle(bundle, name):
    assert rtl_tools.find("rtl_fm", SYSTEM, environ={name: "/other"}, attached=attached(V4L)) == "/system/rtl_fm"


def test_explicit_runtime_still_wins_and_never_falls_back(bundle, tmp_path):
    environ = {rtl_tools.ENVIRONMENT: str(tmp_path / "missing")}
    assert rtl_tools.find("rtl_fm", SYSTEM, environ=environ, attached=attached(V4L)) is None
    environ = {rtl_tools.ENVIRONMENT: str(bundle / "x86_64")}
    assert Path(rtl_tools.find("rtl_fm", SYSTEM, environ=environ, attached=attached(V4L))) == bundle / "x86_64/bin/rtl_fm"


@pytest.mark.parametrize("missing", ["COPYING", build_rtl_runtime_assets.SOURCE_NAME, "armv7l/bin/rtl_power"])
def test_package_cannot_ship_without_license_source_or_an_abi(bundle, missing):
    (bundle / missing).unlink()
    with pytest.raises((OSError, ValueError)):
        rtl_tools.validate_package(bundle)


def test_runtime_for_the_wrong_abi_is_refused():
    raw = (rtl_tools.BUNDLE / "x86_64/bin/rtl_fm").read_bytes()
    with pytest.raises(ValueError, match="architecture"):
        rtl_tools.check_elf(raw, "aarch64")


def test_newer_libc_than_the_oldest_supported_host_is_refused():
    assert build_rtl_runtime_assets.glibc_required("GLIBC_2.4 GLIBC_2.34") == "2.34"
    with pytest.raises(ValueError, match="libc"):
        build_rtl_runtime_assets.glibc_required("GLIBC_2.4 GLIBC_2.38")


@pytest.mark.skipif(os.uname().machine != "x86_64" if hasattr(os, "uname") else True, reason="Needs x86-64 Linux")
def test_packaged_native_tool_starts_with_its_own_library():
    binary = rtl_tools.BUNDLE / "x86_64/bin/rtl_test"
    linked = subprocess.run(["ldd", str(binary)], capture_output=True, text=True, timeout=10).stdout
    if "libusb-1.0.so.0 => not found" in linked:
        pytest.skip("libusb-1.0-0 is not installed")
    assert str((rtl_tools.BUNDLE / "x86_64/lib/librtlsdr.so.0").resolve()) in linked.replace("bin/../", "")
    shown = subprocess.run([str(binary), "-h"], capture_output=True, text=True, timeout=10)
    assert "Usage:" in shown.stdout + shown.stderr
