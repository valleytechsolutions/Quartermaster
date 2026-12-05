import os
import time

import pytest

from quartermaster.alerts import drive_watch, tones
from quartermaster.lora import sx1262
from quartermaster.modes import engine
from quartermaster.online import sitelogos, stats
from quartermaster.radio import wifi
from quartermaster.system import faults, hardware, ownership, power, powerguard
from quartermaster.system.names import one_line
from quartermaster.ui import gfx, keys

_umask = os.umask


@pytest.fixture(autouse=True)
def no_real_power_readings(tmp_path_factory, monkeypatch):
    """The power guard and the battery read the machine's own sysfs and kernel log, which tests must not see."""
    nowhere = tmp_path_factory.mktemp("power") / "missing"
    for name in ("SYS_USB", "SYS_NET", "HWMON", "SUPPLIES", "KMSG"):
        monkeypatch.setattr(powerguard, name, nowhere)
    monkeypatch.setattr(power, "SUPPLIES", nowhere)


@pytest.fixture(autouse=True)
def no_real_scan_events(monkeypatch):
    """No test listens to the radios of the machine it runs on: a fleet hears of no sweep unless the test hands it
    the events."""
    def refuse(*args, **more):
        raise OSError("no test listens to the kernel")
    monkeypatch.setattr(wifi.ScanEvents, "spawn", staticmethod(refuse))


@pytest.fixture(autouse=True)
def no_real_sites(monkeypatch):
    """No test asks WiGLE, WDGWars or Wardrift for stats or for a logo: every address refuses at once."""
    for service in stats.SERVICES:
        monkeypatch.setitem(stats.ENDPOINTS, service, "http://127.0.0.1:9")
        monkeypatch.setitem(sitelogos.HOMES, service, "http://127.0.0.1:9/")


@pytest.fixture(autouse=True)
def dark_theme_again():
    """The theme belongs to the whole program, so a test that changes it must not color the tests after it."""
    yield
    gfx.set_theme("dark")


@pytest.fixture
def drawn(monkeypatch):
    """Every string a screen draws, so a test can read the screen."""
    texts = []
    original = gfx.Canvas.put

    def record(self, xy, text, *args, **kwargs):
        texts.append(one_line(text))
        return original(self, xy, text, *args, **kwargs)
    monkeypatch.setattr(gfx.Canvas, "put", record)
    return texts


@pytest.fixture
def noted(tmp_path, monkeypatch):
    """The file unexpected errors are noted in."""
    monkeypatch.setattr(faults, "path", tmp_path / "errors.log")
    monkeypatch.setattr(faults, "_recent", {})
    return faults.path


@pytest.fixture(autouse=True)
def no_remembered_radios():
    """What iw said about a radio is kept between Hardware checks; each test starts without it."""
    hardware._phy_info.clear()
    yield
    hardware._phy_info.clear()


@pytest.fixture(autouse=True)
def free_radios():
    yield
    ownership.release("wardrive")
    ownership.release("recon")
    ownership.release("foxhunt")


@pytest.fixture(autouse=True)
def no_wardrive_left_running(monkeypatch):
    """A wardrive that outlives its test would go on writing to its log during the tests after it."""
    started, start = [], engine.Wardrive.start

    def record(drive):
        started.append(drive)
        start(drive)
    monkeypatch.setattr(engine.Wardrive, "start", record)
    yield
    for drive in started:
        engine.Wardrive.stop(drive)


@pytest.fixture(autouse=True)
def no_alert_log_left_open(monkeypatch):
    """Drive alerts and Recon that a test started without stopping them must not leave their log file open."""
    started, start = [], drive_watch.DriveWatch.start

    def record(watch, epoch):
        started.append(watch)
        start(watch, epoch)
    monkeypatch.setattr(drive_watch.DriveWatch, "start", record)
    from quartermaster.modes.recon_engine import Recon
    made, init = [], Recon.__init__

    def keep(recon_mode, *args, **kwargs):
        made.append(recon_mode)
        init(recon_mode, *args, **kwargs)
    monkeypatch.setattr(Recon, "__init__", keep)
    yield
    for watch in started:
        with watch._lock:
            if watch._log is not None:
                watch._log.close()
                watch._log = None
    for recon_mode in made:
        if recon_mode._log is not None:
            recon_mode._log.close()
            recon_mode._log = None


@pytest.fixture(autouse=True)
def no_radio_helper(monkeypatch, tmp_path):
    """The radio helper of the machine the tests run on is never asked for anything."""
    from quartermaster.radio import helper_client
    monkeypatch.setattr(helper_client, "SOCKET", str(tmp_path / "no-radio.sock"))
    monkeypatch.setattr(helper_client.connect, "__defaults__", (str(tmp_path / "no-radio.sock"), helper_client.Client))


@pytest.fixture(autouse=True)
def no_installed_keymap(monkeypatch):
    """The keymap file of the machine the tests run on must not decide their result."""
    monkeypatch.setattr(keys, "KEYMAP", "/nonexistent")


@pytest.fixture(autouse=True)
def no_usb_of_this_machine(tmp_path, monkeypatch):
    """An RTL-SDR stick on the machine the tests run on must not turn on aircraft on Auto."""
    monkeypatch.setattr(hardware.rtl_sdr_dongles, "__defaults__", (tmp_path / "no-usb",))


@pytest.fixture(autouse=True)
def no_lora_cap_of_this_machine(tmp_path, monkeypatch):
    """A Cap LoRa-1262 on the machine the tests run on must not be powered or looked for."""
    missing = (tmp_path / "no-spidev", tmp_path / "no-supply", tmp_path / "no-mux")
    monkeypatch.setattr(sx1262.Cap.__init__, "__defaults__", (None,) + missing + (sx1262.CapRadio,))


@pytest.fixture
def later(monkeypatch):
    """Moves the clock on by a number of seconds, for everything that reads it."""
    real, ahead = time.monotonic, [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: real() + ahead[0])

    def move(seconds):
        ahead[0] += seconds
    return move


@pytest.fixture(autouse=True)
def no_speaker(monkeypatch):
    """No test plays a tone on the machine it runs on."""
    monkeypatch.setattr(tones, "find_player", lambda: None)


@pytest.fixture(autouse=True)
def no_umask_left_behind():
    """main() sets a umask of 077 for the whole process. Left behind, it would make every later check that a log or a
    key file is private pass, whatever mode the code gave the file."""
    before = _umask(0o022)
    _umask(before)
    yield
    assert _umask(before) == before
