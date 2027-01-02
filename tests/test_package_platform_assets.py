"""Installed hardware profiles follow the target platform without changing ordinary node firmware."""

import io
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
from zipfile import ZipFile

import pytest

from tools import build_deb, build_r36max


ROOT = Path(__file__).resolve().parents[1]
NODE_ASSETS = ROOT / "quartermaster/assets/node"
SCOUT_MODULES = ("nodes/scout_status.py", "nodes/scout_usb.py", "nodes/scout_gpio.py",
                 "nodes/scout_poll.py", "nodes/scout_port.py", "nodes/scout_managed.py", "nodes/scout_profile.py",
                 "nodes/scout_companion.py", "nodes/scout_companion_profile.py", "nodes/scout_companion_transport.py",
                 "ui/scout_usb.py", "ui/scout_gpio.py", "ui/scout_link.py", "ui/lora_cap.py",
                 "ui/cap_switch.py", "system/cap_profile_client.py")


def assert_node_assets(files, *, cardputer):
    standard = sorted(path for path in NODE_ASSETS.iterdir() if path.is_file())
    assert len([path for path in standard if path.suffix == ".bin"]) == 4
    for path in standard:
        assert files[path.name] == path.read_bytes(), path.name
    scout = {"scout/" + path.relative_to(NODE_ASSETS / "scout").as_posix(): path.read_bytes()
             for path in (NODE_ASSETS / "scout").rglob("*") if path.is_file()}
    assert scout and any(name.endswith(".bin") for name in scout)
    shipped = {name: data for name, data in files.items() if name.startswith("scout/")}
    assert shipped == (scout if cardputer else {})


def assert_scout_modules(files, *, cardputer):
    for name in SCOUT_MODULES:
        if cardputer:
            assert files[name] == (ROOT / "quartermaster" / name).read_bytes(), name
        else:
            assert name not in files, name
    for name in ("nodes/esp32.py", "nodes/flasher.py", "ui/screens/nodes.py",
                 "system/wifi_regulatory.py", "ui/wifi_availability.py"):
        assert files[name] == (ROOT / "quartermaster" / name).read_bytes(), name


def assert_packaged_node_imports(files, directory, *, cardputer):
    """Exercise the shipped module graph, without the source tree filling missing files."""
    for name, data in files.items():
        path = directory / "quartermaster" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    script = """
import pathlib, sys
from types import SimpleNamespace
root = pathlib.Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root))
from unittest.mock import patch
with patch("subprocess.run", side_effect=AssertionError("Import must not query hardware")), \\
        patch("threading.Thread.start", side_effect=AssertionError("Import must not start a hardware worker")):
    from quartermaster.system import wifi_regulatory
    from quartermaster.system import update_client
    from quartermaster.online import update_release
    from quartermaster.ui import wifi_availability
assert update_client.installed_platform() is None
assert update_release.identity('pi', '1.5.18')[0] == 'quartermaster-pi'
assert not any(name.startswith("quartermaster.nodes.scout_") for name in sys.modules)
from quartermaster.nodes import companion_channels, esp32
from quartermaster.ui.screens.hardware import Hardware
from quartermaster.ui.app import App
assert pathlib.Path(esp32.__file__).resolve().is_relative_to(root)
assert pathlib.Path(wifi_regulatory.__file__).resolve().is_relative_to(root)
assert pathlib.Path(wifi_availability.__file__).resolve().is_relative_to(root)
assert wifi_regulatory.parse_band_availability("Band 4:\\n * 5975 MHz [5] (no IR)")["six_ghz"] == "enabled"
assert wifi_availability.hint({}) == ""
assert Hardware and App and esp32.NodeManager
ordinary = SimpleNamespace(AIR=False, transport="serial")
assert companion_channels.scope(ordinary, "US") is None
assert companion_channels.accepts_identity(ordinary, None)
if sys.argv[2] == "absent":
    assert "quartermaster.nodes.scout_companion" not in sys.modules
    claimed = SimpleNamespace(AIR=False, transport=companion_channels.TRANSPORT)
    assert companion_channels.scope(claimed, "US") == frozenset()
    assert "quartermaster.nodes.scout_companion" not in sys.modules
else:
    from quartermaster.nodes.scout_companion import TRANSPORT
    assert TRANSPORT == companion_channels.TRANSPORT
from quartermaster import __main__
class ReachedBoard(Exception):
    pass
# Stop before any hardware object is created. This still exercises the
# entrypoint's platform/profile imports, with no configuration or device IO.
profiles = ("cardputer",) if sys.argv[2] == "present" else ("st7735-128", "st7789-240", "r36max")
for display in profiles:
    with patch("quartermaster.system.config.load", return_value={}), \\
            patch("quartermaster.system.topboard.TopBoard", side_effect=ReachedBoard):
        try:
            __main__.main(["--display", display], scout_profile=False)
        except ReachedBoard:
            pass
        else:
            raise AssertionError("Entrypoint did not reach the hardware boundary")
"""
    result = subprocess.run([sys.executable, "-I", "-B", "-c", script, str(directory),
                             "present" if cardputer else "absent"],
                            cwd=directory, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("target", ["cardputer", "pi", "r36max"])
def test_platform_copy_filters_only_the_scout_modules_and_assets(tmp_path, monkeypatch, target):
    source = tmp_path / "source" / "quartermaster"
    ordinary = ("nodes/esp32.py", "nodes/flasher.py", "ui/screens/nodes.py", "system/gps.py",
                "other/scout_usb.py", "other/scout_status.py")
    images = tuple("assets/node/standard-%s.bin" % chip for chip in ("c3", "c5", "c6", "s3"))
    scout_assets = ("assets/node/scout/scout.bin", "assets/node/scout/manifest.json",
                    "vendor/pingequa_sync2w/scout_sync2w.py", "vendor/pingequa_sync2w/sync2w_fast.c",
                    "vendor/pingequa_sync2w/qm_sync2w_worker.c", "vendor/pingequa_sync2w/LICENSE",
                    "vendor/pingequa_sync2w/ORIGIN.md")
    fixture = {name: ("test " + name).encode() for name in SCOUT_MODULES + ordinary + images + scout_assets}
    for name, data in fixture.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if target == "r36max":
        shipped = {relative.as_posix(): path.read_bytes() for path, relative in build_r36max.files(source)}
    else:
        monkeypatch.setattr(build_deb, "HERE", source.parent)
        copied = tmp_path / "copied"
        shutil.copytree(source, copied, ignore=build_deb.app_ignore(target == "pi"))
        shipped = {path.relative_to(copied).as_posix(): path.read_bytes()
                   for path in copied.rglob("*") if path.is_file()}
    excluded = set() if target == "cardputer" else set(SCOUT_MODULES + scout_assets)
    assert shipped == {name: data for name, data in fixture.items() if name not in excluded}


@pytest.mark.skipif(not shutil.which("dpkg-deb"), reason="dpkg-deb is needed to build packages")
@pytest.mark.parametrize("target", ["cardputer", "pi"])
def test_debian_package_keeps_standard_node_images_and_limits_scout_to_cardputer(tmp_path, target):
    package = build_deb.build(tmp_path / "out", target)
    # Exercise the actual installer's bounded archive policy against the real
    # package, including its conffiles and target-specific authorization.
    backend = runpy.run_path(str(ROOT / 'packaging/update_install.py'))
    size = int(subprocess.check_output(['dpkg-deb', '--field', str(package), 'Installed-Size']))
    backend['contents'](package, target, tmp_path, size)
    archive = subprocess.check_output(["dpkg-deb", "--fsys-tarfile", str(package)])
    app = "usr/share/APPLaunch/apps/quartermaster" if target == "cardputer" else "usr/lib/quartermaster/app"
    prefix = app + "/quartermaster/"
    with tarfile.open(fileobj=io.BytesIO(archive)) as contents:
        native = [member for member in contents if member.isfile()
                  and "/assets/sdr/receive-demod/" in member.name and member.name.endswith("/receive-demod")]
        assert len(native) == 3 and all(member.mode & 0o111 == 0o111 for member in native)
        rtl = [member for member in contents if member.isfile() and "/assets/sdr/rtl-runtime/" in member.name]
        tools = [member for member in rtl if "/bin/" in member.name]
        assert len(tools) == 12 and all(member.mode & 0o777 == 0o755 for member in tools)
        assert all(member.mode & 0o777 == 0o644 for member in rtl if member not in tools)
        shipped = {member.name.lstrip("./"): contents.extractfile(member).read()
                   for member in contents if member.isfile()}
        files = {name[len(prefix):]: data for name, data in shipped.items() if name.startswith(prefix)}
    setup = app + "/tools/"
    assert shipped[setup + 'update_client.py'] == (ROOT / 'tools/update_client.py').read_bytes().replace(b'\r\n', b'\n')
    assert shipped[setup + 'phone_setup_network.py'] == (ROOT / 'tools/phone_setup_network.py').read_bytes().replace(b'\r\n', b'\n')
    assert files['system/phone_setup_client.py'] == (ROOT / 'quartermaster/system/phone_setup_client.py').read_bytes()
    dependencies = subprocess.check_output(['dpkg-deb', '--field', str(package), 'Depends'], text=True)
    for dependency in ('python3-dbus', 'network-manager (>= 1.42)', 'dnsmasq-base', 'nftables | iptables', 'wpasupplicant'):
        assert dependency in dependencies
    assert shipped['usr/lib/quartermaster/update_install.py'] == (ROOT / 'packaging/update_install.py').read_bytes().replace(b'\r\n', b'\n')
    assert files['system/update_client.py'] == (ROOT / 'quartermaster/system/update_client.py').read_bytes()
    assert files['online/update_release.py'] == (ROOT / 'quartermaster/online/update_release.py').read_bytes()
    authorization = 'etc/sudoers.d/quartermaster-updates'
    assert {name for name in shipped if name.startswith('etc/sudoers.d/')} == ({authorization} if target == 'pi' else set())
    controls = subprocess.check_output(['dpkg-deb', '--ctrl-tarfile', str(package)])
    with tarfile.open(fileobj=io.BytesIO(controls)) as contents:
        postinst = contents.extractfile(next(member for member in contents
            if member.name.lstrip('./') == 'postinst')).read()
    validation = b'/usr/sbin/visudo -cf /etc/sudoers.d/quartermaster-updates >/dev/null\n'
    assert (validation in postinst) is (target == 'pi')
    if target == 'cardputer':
        assert b'sudoers' not in postinst and b'visudo' not in postinst
    if target == 'pi':
        assert shipped[authorization] == (ROOT / 'packaging/quartermaster-updates.sudoers').read_bytes().replace(b'\r\n', b'\n')
        with tarfile.open(fileobj=io.BytesIO(archive)) as contents:
            assert next(member for member in contents if member.name.lstrip('./') == authorization).mode == 0o440
        control = subprocess.check_output(['dpkg-deb', '--field', str(package), 'Depends']).decode()
        assert 'sudo (>= 1.9.10)' in control
        with tarfile.open(fileobj=io.BytesIO(controls)) as contents:
            conffiles = next(member for member in contents if member.name.lstrip('./') == 'conffiles')
            assert set(contents.extractfile(conffiles).read().splitlines()) == {
                b'/etc/quartermaster/display', b'/etc/sudoers.d/quartermaster-updates'}
    for name in ("scout_gpio_setup.py", "scout_gpio_trial.py", "scout_companion_setup.py", "scout_companion_migrate.py",
                 "cap_profile_plan.py", "cap_profile_client.py", "cap_profile_switch.py", "cap_handoff_owner.py", "cap_runtime.py", "cap_preference.py", "scout_gpio_trial/manifest.json",
                 "scout_gpio_trial/scout-header-reserve.dtbo", "cap_runtime/cap-lora-runtime.dtbo"):
        assert (setup + name in shipped) is (target == "cardputer")
    assert not any(name.startswith("boot/") or name == "etc/quartermaster/scout-gpio.json" for name in shipped)
    assert "etc/quartermaster/scout-companion.json" not in shipped
    assert ("usr/share/doc/quartermaster/Scout-Companion.md" in shipped) is (target == "cardputer")
    assert ("usr/share/doc/quartermaster/Scout-Companion-Migration.md" in shipped) is (target == "cardputer")
    vendor = {name: value for name, value in files.items() if name.startswith("vendor/pingequa_sync2w/")
              and not name.endswith(".pyc")}
    assert bool(vendor) is (target == "cardputer")
    if vendor:
        assert "vendor/pingequa_sync2w/LICENSE" in vendor
        assert "vendor/pingequa_sync2w/sync2w_fast.c" in vendor
        assert "vendor/pingequa_sync2w/qm_sync2w_worker.c" in vendor
        assert b"\r" not in vendor["vendor/pingequa_sync2w/sync2w_fast.c"]
        assert b"\r" not in vendor["vendor/pingequa_sync2w/qm_sync2w_worker.c"]
    assert_node_assets({name[len("assets/node/"):]: data for name, data in files.items()
                        if name.startswith("assets/node/")}, cardputer=target == "cardputer")
    assert_scout_modules(files, cardputer=target == "cardputer")
    assert_packaged_node_imports(files, tmp_path / "installed", cardputer=target == "cardputer")
    if target == "cardputer":
        installed = tmp_path / "installed"
        for name, data in shipped.items():
            if name.startswith(setup):
                path = installed / "tools" / name[len(setup):]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        command = [sys.executable, "-I", "-B", str(installed / "tools/cap_profile_plan.py"), "--help"]
        result = subprocess.run(command, cwd=installed, text=True, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stderr
        assert "--target" in result.stdout and "--apply" not in result.stdout
        for name in ("cap_profile_client.py", "cap_profile_switch.py"):
            command = [sys.executable, "-I", "-B", str(installed / "tools" / name), "--help"]
            result = subprocess.run(command, cwd=installed, text=True, capture_output=True, timeout=15)
            assert result.returncode == 0, name + ": " + result.stderr
            assert "--select" in result.stdout, name
            assert "--activate" in result.stdout, name
            assert "--remember" in result.stdout and "--restore" in result.stdout, name
            if name == "cap_profile_switch.py":
                assert "--status" in result.stdout, name
            assert "--reboot" not in result.stdout, name


def test_r36max_zip_keeps_standard_node_images_and_omits_cardputer_scout(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["build_r36max.py", "--out", str(tmp_path)])
    build_r36max.main()
    prefix = "quartermaster-r36max/quartermaster/"
    with ZipFile(tmp_path / "quartermaster-r36max.zip") as bundle:
        native = [info for info in bundle.infolist()
                  if "/assets/sdr/receive-demod/" in info.filename and info.filename.endswith("/receive-demod")]
        assert len(native) == 3 and all(info.external_attr >> 16 & 0o111 == 0o111 for info in native)
        rtl = [info for info in bundle.infolist() if "/assets/sdr/rtl-runtime/" in info.filename and "/bin/" in info.filename]
        assert len(rtl) == 12 and all(info.external_attr >> 16 & 0o111 == 0o111 for info in rtl)
        files = {name[len(prefix):]: bundle.read(name) for name in bundle.namelist() if name.startswith(prefix)}
    assert_node_assets({name[len("assets/node/"):]: data for name, data in files.items()
                        if name.startswith("assets/node/")}, cardputer=False)
    assert_scout_modules(files, cardputer=False)
    assert not any(name.startswith("vendor/pingequa_sync2w/") for name in files)
    assert_packaged_node_imports(files, tmp_path / "installed", cardputer=False)
