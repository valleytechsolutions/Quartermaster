import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


driver = load("alfa_driver", ROOT / "packaging/alfa-driver/driver.py")
OURS, NEXT = "6.18.39+rpt-rpi-v8", "6.18.40+rpt-rpi-v8"


@pytest.fixture
def system(tmp_path, monkeypatch):
    """A module is a text file here: its version, then the symbol versions it needs."""
    store, modules, calls = tmp_path / "store", tmp_path / "modules", []
    (store / OURS).mkdir(parents=True)
    (store / OURS / "mt7921u.ko").write_text("quartermaster-1\n0x00000001\tmt76_free_device\n0x00000002\tusb_put_dev\n")

    def output(tool, *args):
        try:
            head, _, rest = Path(args[-1]).read_text().partition("\n")
        except OSError:
            return ""
        return head + "\n" if tool == "modinfo" else rest

    monkeypatch.setattr(driver, "_output", output)
    monkeypatch.setattr(driver, "_depmod", lambda release: calls.append(release) or True)

    def kernel(release, symbols=None):
        folder = modules / release
        (folder / "kernel").mkdir(parents=True)
        if symbols is not None:
            (folder / "build").mkdir()
            (folder / "build/Module.symvers").write_text("".join(
                "0x%08x\t%s\tvmlinux\tEXPORT_SYMBOL_GPL\t\n" % (crc, name) for name, crc in symbols.items()))
        return folder

    run = lambda action, release: getattr(driver, action)(release, modules, *((store,) if action == "install" else ()))
    return kernel, run, calls


def placed(folder):
    return (folder / "updates/mt7921u.ko").is_file()


def test_the_kernel_it_was_built_for_gets_it(system):
    kernel, run, calls = system
    folder = kernel(OURS)
    assert run("install", OURS) == "installed" and placed(folder) and calls == [OURS]
    assert run("install", OURS) == "installed"
    assert run("remove", OURS) == "removed" and not placed(folder)


def test_a_new_kernel_with_the_same_interface_gets_it_too(system):
    kernel, run, _ = system
    folder = kernel(NEXT, {"mt76_free_device": 1, "usb_put_dev": 2, "other": 9})
    assert run("install", NEXT) == "installed" and placed(folder)


@pytest.mark.parametrize("symbols", (None, {"mt76_free_device": 7, "usb_put_dev": 2}, {"usb_put_dev": 2}))
def test_any_other_kernel_keeps_its_own_driver(system, symbols):
    kernel, run, calls = system
    folder = kernel(NEXT, symbols)
    assert "own driver" in run("install", NEXT) and not placed(folder) and not calls


def test_a_build_that_stopped_matching_is_taken_away(system):
    kernel, run, calls = system
    folder = kernel(NEXT, {"mt76_free_device": 1, "usb_put_dev": 2})
    run("install", NEXT)
    (folder / "build/Module.symvers").write_text("0x00000005\tusb_put_dev\tvmlinux\tEXPORT_SYMBOL\t\n")
    assert "own driver" in run("install", NEXT) and not placed(folder) and calls == [NEXT, NEXT]


@pytest.mark.parametrize("name", ("mt7921u.ko", "dkms/mt7921u.ko.xz"))
def test_a_driver_somebody_else_installed_stays(system, name):
    kernel, run, calls = system
    other = kernel(OURS) / "updates" / name
    other.parent.mkdir(parents=True)
    other.write_text("1.0\n")
    assert "left alone" in run("install", OURS) and other.read_text() == "1.0\n"
    assert run("remove", OURS) == "nothing to remove" and other.is_file() and not calls


def test_a_failed_module_list_changes_nothing(system, monkeypatch):
    kernel, run, _ = system
    folder = kernel(OURS)
    monkeypatch.setattr(driver, "_depmod", lambda release: False)
    assert run("install", OURS) == driver.FAILED and not placed(folder)
    place = folder / "updates/mt7921u.ko"
    place.write_text("quartermaster-0\n")
    assert run("install", OURS) == driver.FAILED and place.read_text() == "quartermaster-0\n"
    assert run("remove", OURS) == driver.FAILED and place.read_text() == "quartermaster-0\n"
    assert [path.name for path in place.parent.iterdir()] == ["mt7921u.ko"]


def test_a_failed_removal_is_reported_to_the_package_manager(monkeypatch, capsys):
    monkeypatch.setattr(driver, "releases", lambda action: [OURS])
    monkeypatch.setattr(driver, "remove", lambda release: driver.FAILED)
    monkeypatch.setattr(driver, "install", lambda release: driver.FAILED)
    assert driver.main(["remove"]) == 1 and driver.main(["install"]) == 0
    assert driver.FAILED in capsys.readouterr().out


def test_the_exact_build_must_match_the_headers_too(system):
    kernel, run, calls = system
    folder = kernel(OURS, {"mt76_free_device": 7, "usb_put_dev": 2})
    assert "own driver" in run("install", OURS) and not placed(folder) and not calls


def test_a_driver_installed_later_takes_over(system):
    kernel, run, calls = system
    folder = kernel(OURS)
    run("install", OURS)
    other = folder / "updates/dkms/mt7921u.ko"
    other.parent.mkdir()
    other.write_text("1.0\n")
    assert "left alone" in run("install", OURS) and not placed(folder) and other.is_file() and calls == [OURS, OURS]


def test_removal_reaches_a_kernel_that_is_gone(system):
    kernel, run, calls = system
    folder = kernel(OURS)
    run("install", OURS)
    (folder / "kernel").rmdir()
    assert driver.releases("install", folder.parent) == [] and driver.releases("remove", folder.parent) == [OURS]
    assert run("remove", OURS) == "removed" and not placed(folder) and calls == [OURS]


def test_names_that_are_not_kernels_are_refused(system):
    _, run, calls = system
    for name in ("../x", "", "missing"):
        assert run("install", name) == "no such kernel"
    assert not calls


def fake_module(path, release=OURS, version="quartermaster-1", magic="SMP preempt mod_unload modversions aarch64"):
    path.write_bytes(b"\x7fELF" + b"\0" * 14 + b"\xb7\x00" + b"\0license=Dual BSD/GPL\0version=%s\0srcversion=AB\0"
                     b"vermagic=%s %s\0" % (version.encode(), release.encode(), magic.encode()))
    return path


@pytest.mark.skipif(subprocess.run(["which", "dpkg-deb"], capture_output=True).returncode != 0, reason="needs dpkg-deb")
def test_the_package_holds_each_kernels_build_and_its_source(tmp_path):
    builder = load("alfa_driver_deb", ROOT / "tools/build_alfa_driver_deb.py")
    deb = builder.build(tmp_path / "out", "1.0", [fake_module(tmp_path / "a.ko"), fake_module(tmp_path / "b.ko", NEXT)])
    listing = subprocess.run(["dpkg-deb", "-c", str(deb)], capture_output=True, text=True, check=True).stdout
    for name in ("modules/%s/mt7921u.ko" % OURS, "modules/%s/mt7921u.ko" % NEXT, "source/mt7921u-one-stream.patch",
                 "etc/kernel/postinst.d/quartermaster-alfa-driver", "etc/kernel/header_postinst.d/quartermaster-alfa-driver"):
        assert name in listing
    assert "lib/modules/" not in listing.replace("quartermaster-alfa-driver/modules/", "")
    with pytest.raises(SystemExit):
        builder.build(tmp_path / "out", "1.0", [fake_module(tmp_path / "c.ko", version="")])


@pytest.mark.parametrize("name", ("postinst", "prerm", "kernel-hook"))
def test_the_scripts_are_valid_shell(name):
    subprocess.run(["sh", "-n", str(ROOT / "packaging/alfa-driver" / name)], check=True)
