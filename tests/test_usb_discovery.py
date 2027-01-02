"""A USB device lock must not be a lock on the display or the power button."""

from functools import partial
import threading
from types import SimpleNamespace

import pytest

from quartermaster.system import config, hardware, ownership, powerguard, radio_choices
from quartermaster.system.hardware import wifi_adapters
from quartermaster.ui import app as ui, screens
from quartermaster.ui.keys import ScriptedInput
from tests.fakes import ADAPTERS, Display, Gps, NoBle
from tests.test_core import PHY
from tests.test_powerguard import Recorder, device
from tests.test_ui import make_app, wait_for


@pytest.fixture
def bus(tmp_path, monkeypatch):
    root = tmp_path / "usb"
    device(root, "1-1.4", "05e3:0610", devnum="3", hub="80", product="USB Wi-Fi hub")
    device(root, "1-1.4.3", "0e8d:7961", devnum="10", wifi=True)
    device(root, "1-1.4.4", "0e8d:7961", devnum="11", wifi=True)
    monkeypatch.setattr(powerguard, "SYS_USB", root)
    stalled = hardware.stalled_usb_adapters
    monkeypatch.setattr(hardware, "stalled_usb_adapters", lambda: stalled(root))
    monkeypatch.setattr(hardware, "wifi_adapters", lambda: list(ADAPTERS))
    for name in ("bluetooth_adapters", "gps_candidates", "rtl_sdr_dongles", "adsbee_receivers"):
        monkeypatch.setattr(hardware, name, lambda: [])
    monkeypatch.setattr(ui, "serial_ports", lambda: [])
    monkeypatch.setattr(ui.hackrf, "devices", lambda: [])
    monkeypatch.setattr(ui.adsb, "find_decoder", lambda: "")
    return root


def test_hub_strings_are_skipped_but_hub_load_and_unbound_children_are_counted(bus, monkeypatch):
    device(bus, "1-1.4.5", "abcd:0001", devnum="12", product="Wireless LAN 802.11ac")
    for module in (hardware, powerguard):
        def read(path, original=module._read):
            if path.parent == bus / "1-1.4" and path.name in ("product", "manufacturer"):
                pytest.fail("Tried to read a hub string")
            return original(path)
        monkeypatch.setattr(module, "_read", read)
    assert [row["port"] for row in hardware.stalled_usb_adapters()] == ["1-1.4.5"]
    load = powerguard.usb_load()
    assert load["over"] and len(load["hubs"]["1-1.4"]["children"]) == 3
    assert not powerguard.usb_load(hubs_powered=True)["over"]


@pytest.mark.parametrize("blocked", ["product", "bmAttributes"])
def test_app_draws_handles_keys_and_exits_with_a_read_still_blocked(tmp_path, bus, monkeypatch, blocked):
    entered, release, drew = threading.Event(), threading.Event(), threading.Event()
    probes, readings, frames = [], [], []
    module = hardware if blocked == "product" else powerguard
    original = module._read

    def read(path):
        if path.name == blocked and not release.is_set():
            probes.append(threading.current_thread())
            entered.set()
            release.wait(10)
        return original(path)

    def battery():
        readings.append(1)
        return {"percent": 80 if len(readings) == 1 else 76, "charging": False}

    monkeypatch.setattr(module, "_read", read)
    watch = ui.HardwareWatch(interval=0.02, battery_reader=battery)
    app = make_app(tmp_path, hw=watch, auto_start=True)

    def show(image):
        frames.append(type(app.screen))
        drew.set()
        if isinstance(app.screen, screens.Hardware):
            app.quit()

    app.display.show = show
    loop = threading.Thread(target=app.run, daemon=True)
    loop.start()
    try:
        assert entered.wait(3) and drew.wait(3)
        assert not app.wardriving and ownership.owner() is None
        for _ in range(4):
            watch.start()
        wait_for(lambda: len(readings) >= 4)
        assert watch.battery["percent"] == 76
        assert watch.discovering and watch.adapters == [] and watch.power is None
        app.keyboard.push("H")
        loop.join(3)
        assert not loop.is_alive() and frames[-1] is screens.Hardware
        assert len(probes) == 1 and probes[0] is not loop and probes[0].is_alive()
    finally:
        app.running = False
        release.set()
        loop.join(3)
        for thread in probes:
            thread.join(3)
    watch.publish()
    assert watch.power is None and watch.adapters == []


@pytest.fixture
def clock(monkeypatch):
    # Advance only the watch's clock. Event waits still use real time as a test timeout.
    now = [0.0]
    monkeypatch.setattr(ui, "time", SimpleNamespace(monotonic=lambda: now[0]))
    return now


def test_a_replug_mid_read_never_publishes_a_mixed_inventory(bus, monkeypatch, clock):
    watch = ui.HardwareWatch()
    watch.refresh()
    assert watch.adapters and watch.power["over"]
    monkeypatch.setattr(hardware, "wifi_adapters", lambda: [])
    load = powerguard.usb_load

    def changed(**kwargs):
        clock[0] += 15
        (bus / "1-1.4.3" / "devnum").write_text("22")
        return load(**kwargs)

    monkeypatch.setattr(powerguard, "usb_load", changed)
    (bus / "1-1.4" / "bmAttributes").write_text("e0")
    watch.refresh()
    assert watch.adapters and watch.power["over"]
    with pytest.raises(powerguard.InventoryChanged):
        watch.power_guard({})
    watch.refresh()
    assert not watch.adapters and not watch.power["over"]


def test_failed_walk_keeps_the_last_picture_until_a_fresh_retry(bus, monkeypatch):
    watch = ui.HardwareWatch()
    watch.refresh()
    assert watch.adapters

    def unplugged():
        raise OSError("Device disconnected")

    monkeypatch.setattr(hardware, "wifi_adapters", unplugged)
    watch.refresh()
    assert watch.adapters
    with pytest.raises(powerguard.InventoryChanged):
        watch.power_guard({})
    monkeypatch.setattr(hardware, "wifi_adapters", lambda: [])
    watch.refresh()
    assert not watch.adapters
    assert watch.power_guard({}) is not None


@pytest.mark.parametrize("cancel", [False, True])
def test_auto_start_waits_for_inventory_and_yields_to_input(tmp_path, bus, monkeypatch, cancel):
    release = threading.Event()
    starts = []
    watch = ui.HardwareWatch(interval=0.02)
    app = make_app(tmp_path, hw=watch, auto_start=True)
    monkeypatch.setattr(app, "start_wardrive", lambda ask: starts.append((ask, watch.power["over"])))
    monkeypatch.setattr(hardware, "wifi_adapters", lambda: list(ADAPTERS) if release.wait(5) else [])
    watch.start()
    try:
        app.step(0)
        assert not starts
        if cancel:
            app.keyboard.push("H")
            app.step(0)
            app.home()
        release.set()

        def ready():
            app.step(0)
            return not watch.discovering

        wait_for(ready)
        app.step(0)
        assert starts == ([] if cancel else [(False, True)])
    finally:
        release.set()
        app.shutdown()


@pytest.mark.parametrize("change", ["none", "replacement", "unreadable", "hub setting"])
def test_default_drive_uses_only_a_current_power_estimate(tmp_path, bus, monkeypatch, change):
    cfg = config.load(tmp_path / "config.json")
    cfg.update(power_guard=True, hub_power=False, ble=False, adsb=False, lora=False, deep_scan=False)
    app = ui.App(Display(), ScriptedInput(), Gps(), cfg, root=tmp_path, splash=False, updates=None,
                 accounts_path=tmp_path / "accounts.json", config_path=tmp_path / "config.json")
    # Exercise the production factory and rollback path, substituting only the radio sources.
    drive = ui.Wardrive

    def offline(*args, **kwargs):
        return drive(*args, **kwargs, adapters=ADAPTERS, ble=NoBle(), fleet=Recorder)

    monkeypatch.setattr(ui, "Wardrive", offline)
    app.hw.refresh()
    monkeypatch.setattr(powerguard, "usb_load", lambda *a, **k: pytest.fail("Second foreground inventory"))
    number = bus / "1-1.4.3" / "devnum"
    if change == "replacement":
        number.write_text("12")
    elif change == "unreadable":
        number.unlink()
    elif change == "hub setting":
        app.cfg["hub_power"] = True
    try:
        if change == "none":
            assert app.start_wardrive(ask=False)
            assert app.drive.guard.load["over"]
            assert app.drive.fleet.stagger == powerguard.STAGGER
        else:
            assert not app.start_wardrive(ask=False)
            assert not app.wardriving and ownership.owner() is None
            assert "USB connection changed" in app.toast_text
            # Restoring the old port number or policy cannot undo a guard refusal.
            number.write_text("10")
            app.cfg["hub_power"] = False
            assert app.hw.discovering
            with pytest.raises(powerguard.InventoryChanged):
                app.hw.power_guard(app.cfg)
    finally:
        app.shutdown()


@pytest.fixture
def launch_app(tmp_path, bus, monkeypatch):
    # Use real discovery and default mode factories. Only the filesystem, iw result
    # and radio I/O are stand-ins. In particular, no fixed adapter list is injected.
    net = tmp_path / "net"
    base = net / "wlan1"
    (base / "phy80211").mkdir(parents=True)
    (base / "phy80211" / "name").write_text("phy4")
    (base / "ifindex").write_text("23")
    (base / "device").symlink_to(bus / "1-1.4.3", target_is_directory=True)
    (bus / "1-1.4.3" / "serial").write_text("test-receiver")
    monkeypatch.setattr(hardware, "SYS_NET", net)
    monkeypatch.setattr(hardware, "shutil", SimpleNamespace(which=lambda name: name))
    result = SimpleNamespace(returncode=0, stdout=PHY)
    monkeypatch.setattr(hardware, "wifi_adapters", partial(wifi_adapters, net, runner=lambda *a, **k: result))
    monkeypatch.setattr(ui, "Wardrive", partial(ui.Wardrive, ble=NoBle(), fleet=Recorder))
    monkeypatch.setattr(ui, "Recon", partial(ui.Recon, ble=NoBle(), fleet=Recorder))
    cfg = config.load(tmp_path / "config.json")
    cfg.update(power_guard=False, ble=False, adsb="auto", lora=False, deep_scan=False)
    app = ui.App(Display(), ScriptedInput(), Gps(), cfg, root=tmp_path, splash=False, updates=None,
                 accounts_path=tmp_path / "accounts.json", config_path=tmp_path / "config.json")
    try:
        yield app
    finally:
        app.shutdown()


def launch(app, mode):
    if mode == "wardrive":
        app.start_wardrive(ask=False)
        return app.drive
    app.start_recon()
    return app.recon


@pytest.mark.parametrize("mode", ["wardrive", "recon"])
def test_slow_complete_inventory_can_start(launch_app, monkeypatch, clock, mode):
    app = launch_app
    app.cfg["power_guard"] = True
    load = powerguard.usb_load

    def slow(**kwargs):
        clock[0] += 15
        return load(**kwargs)

    monkeypatch.setattr(powerguard, "usb_load", slow)
    app.hw.refresh()
    owner = launch(app, mode)
    assert ownership.owner() == mode
    radio, = owner.adapters
    assert radio["freqs"] == app.hw.adapters[0]["freqs"]
    # A mode's copy must not be able to change the published capabilities.
    radio["freqs"].clear()
    assert app.hw.adapters[0]["freqs"]


@pytest.mark.parametrize("duration", [3, 4])
def test_repeated_walks_leave_the_previous_inventory_usable(launch_app, monkeypatch, clock, duration):
    watch = launch_app.hw
    load = powerguard.usb_load

    def probe(**kwargs):
        clock[0] += duration
        if watch.adapters:
            # Just before completion, the last result is still only 8 or 9 seconds old.
            assert watch.startup_inventory()["adapters"]
        return load(**kwargs)

    monkeypatch.setattr(powerguard, "usb_load", probe)
    for _ in range(4):
        watch.refresh()
        assert watch.startup_inventory()["adapters"]
        clock[0] += watch.interval


@pytest.mark.parametrize("change", ["blocked", "queued", "policy", "stop"])
def test_blocked_reader_cannot_renew_old_inventory(launch_app, bus, monkeypatch, clock, change):
    app = launch_app
    watch = app.hw
    watch.interval = 0.02
    entered, release = threading.Event(), threading.Event()
    original = powerguard._read
    readers = []

    def read(path):
        if path == bus / "1-1.4" / "bmAttributes":
            readers.append(threading.current_thread())
            if len(readers) == 2:
                entered.set()
                release.wait(5)
        return original(path)

    monkeypatch.setattr(powerguard, "_read", read)
    watch.start()
    try:
        assert entered.wait(3)  # First result queued, second read blocked.
        if change == "blocked":
            watch.publish()
            assert watch.startup_inventory()["adapters"]
        if change in ("blocked", "queued"):
            clock[0] += 11
        elif change == "policy":
            app.cfg["hub_power"] = True
        else:
            watch.stop()
        watch.publish()
        app.cfg["hub_power"] = False
        assert watch.discovering and bool(watch.adapters) == (change == "blocked")
        with pytest.raises(powerguard.InventoryChanged):
            watch.power_guard(app.cfg)
        with pytest.raises(powerguard.InventoryChanged):
            watch.startup_inventory()
        assert len(readers) == 2 and readers[0] is readers[1]
        if change == "blocked":
            release.set()

            def recovered():
                watch.publish()
                return not watch.discovering

            wait_for(recovered)
            assert watch.startup_inventory()["adapters"]
    finally:
        watch.stop()
        release.set()
        watch._discovery.join(3)


@pytest.mark.parametrize("mode", ["wardrive", "recon"])
@pytest.mark.parametrize("attribute", ["product", "serial"])
def test_start_during_a_blocked_second_probe_preserves_the_saved_choice(launch_app, bus, monkeypatch, mode, attribute):
    app = launch_app
    app.cfg["power_guard"] = True
    watch = app.hw
    watch.interval = 0.02
    ready, entered, release = threading.Event(), threading.Event(), threading.Event()
    original = hardware._read
    caller = threading.current_thread()
    reads = []

    def read(path):
        if path == bus / "1-1.4.3" / attribute:
            if threading.current_thread() is caller:
                pytest.fail("Mode start probed the USB device again")
            reads.append(threading.current_thread())
            if ready.is_set():
                entered.set()
                release.wait(5)
        return original(path)

    def receivers():
        if threading.current_thread() is caller:
            pytest.fail("Foreground receiver walk")
        return []

    def published():
        watch.publish()
        return not watch.discovering

    monkeypatch.setattr(hardware, "_read", read)
    watch.start()
    try:
        wait_for(published)
        ready.set()
        assert entered.wait(3)
        assert not watch.discovering
        monkeypatch.setattr(hardware, "rtl_sdr_dongles", receivers)
        radio, = watch.adapters
        app.cfg["radio_assignments"] = radio_choices.changed({}, radio, "5")
        mode_owner = launch(app, mode)
        assert ownership.owner() == mode
        active, = mode_owner.fleet.adapters
        assert active["radio_id"] == radio["radio_id"] and active["scan_selection"] == ["5"]
        assert "scan_selection" not in radio
        # Startup must not convert live discovery into a fixed list for the whole session.
        monkeypatch.setattr(hardware, "wifi_adapters", lambda: [])
        mode_owner._follow_adapters()
        assert mode_owner.fleet.refreshed[-1] == []
    finally:
        release.set()
        watch.stop()
        for thread in set(reads):
            thread.join(3)


@pytest.mark.parametrize("mode", ["wardrive", "recon"])
@pytest.mark.parametrize("change", ["devnum", "ifindex", "phy", "new interface", "unverified", "expired"])
def test_start_rejects_a_changed_attachment_even_without_power_guard(launch_app, bus, monkeypatch, mode, change):
    app = launch_app
    clock = [10]
    if change == "expired":
        monkeypatch.setattr(ui, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    base = hardware.SYS_NET / "wlan1"
    if change == "unverified":
        (base / "ifindex").unlink()
    app.hw.refresh()
    assert len(app.hw.adapters) == 1
    if change == "devnum":
        (bus / "1-1.4.3" / "devnum").write_text("17")
    elif change == "ifindex":
        (base / "ifindex").write_text("27")
    elif change == "phy":
        (base / "phy80211" / "name").write_text("phy5")
    elif change == "new interface":
        (hardware.SYS_NET / "wlan2" / "phy80211").mkdir(parents=True)
    elif change == "expired":
        clock[0] += 60
    monkeypatch.setattr(hardware, "wifi_adapters", lambda: pytest.fail("Retried discovery in foreground"))
    launch(app, mode)
    assert not app.wardriving and not app.recon_running
    assert ownership.owner() is None and "USB connection changed" in app.toast_text
    assert app.hw.discovering


@pytest.mark.parametrize("race", ["deferred", "ready", "guard", "cancel", "other failure"])
def test_auto_start_retries_only_inventory_races_on_the_next_sample(launch_app, bus, monkeypatch, race):
    app = launch_app
    app.cfg.update(auto_start=True, power_guard=race == "guard")
    watch = app.hw
    watch.interval = 0.02
    if race == "ready":
        watch.refresh()  # The first sample arrived before the splash finished.
    first, retry = threading.Event(), threading.Event()
    attempts, samples = [], []
    discover = hardware.wifi_adapters
    factory = app.wardrive_factory
    number = bus / "1-1.4.3" / "devnum"

    def gated():
        (retry if samples or race == "ready" else first).wait(5)
        samples.append(True)
        return discover()

    def build(*args, **kwargs):
        attempts.append(True)
        drive = factory(*args, **kwargs)
        if len(attempts) == 1 and race not in ("guard", "other failure"):
            number.write_text("29")  # Replug between frame publication and launch validation.
        if race == "other failure":
            def busy():
                raise RuntimeError("Radio busy")
            drive.start = busy
        return drive

    start_guard = powerguard.PowerGuard.start

    def guard_start(guard, adapters):
        if len(attempts) == 1:
            number.write_text("29")  # The last check can race too, after ownership was taken.
        return start_guard(guard, adapters)

    def step():
        app.step(0)
        return bool(attempts)

    def fresh():
        app.step(0)
        return not watch.discovering

    monkeypatch.setattr(hardware, "wifi_adapters", gated)
    monkeypatch.setattr(app, "wardrive_factory", build)
    monkeypatch.setattr(powerguard.PowerGuard, "start", guard_start)
    watch.start()
    try:
        app.step(0)
        first.set()
        wait_for(step)
        assert not app.wardriving and ownership.owner() is None
        if race == "cancel":
            app.keyboard.push("H")
            app.step(0)
            app.home()
        for _ in range(4):
            app.step(0)
        assert len(attempts) == 1
        retry.set()
        wait_for(fresh)
        for _ in range(4):
            app.step(0)
        expected = race not in ("cancel", "other failure")
        assert app.wardriving == expected and len(attempts) == (2 if expected else 1)
        assert app.cfg["auto_start"] is True
    finally:
        first.set()
        retry.set()
        watch.stop()
        watch._discovery.join(3)


@pytest.fixture
def wireless_only(launch_app, bus):
    base = hardware.SYS_NET / "wlan2"
    (base / "wireless").mkdir(parents=True)
    (base / "ifindex").write_text("24")
    (base / "device").symlink_to(bus / "1-1.4.4", target_is_directory=True)
    (bus / "1-1.4.4" / "serial").write_text("second-receiver")
    return base


@pytest.mark.parametrize("mode", ["wardrive", "recon"])
@pytest.mark.parametrize("parent", [True, False])
def test_mixed_wireless_only_and_modern_inventory_starts(launch_app, wireless_only, mode, parent):
    if not parent:
        (wireless_only / "device").unlink()
    app = launch_app
    app.hw.refresh()
    expected = {a["interface"]: a["radio_id"] for a in app.hw.adapters}
    assert set(expected) == {"wlan1", "wlan2"} and len(set(expected.values())) == 2
    owner = launch(app, mode)
    assert ownership.owner() == mode
    assert {a["interface"]: a["radio_id"] for a in owner.fleet.adapters} == expected
    legacy = next(a for a in owner.fleet.adapters if a["interface"] == "wlan2")
    assert not legacy["phy"] and not legacy["bands"] and not legacy["freqs"]


@pytest.mark.parametrize("mode", ["wardrive", "recon"])
@pytest.mark.parametrize("change", ["index", "device", "interface", "parent gone", "broken parent",
                                    "broken phy", "missing index"])
def test_wireless_only_replacement_is_rejected(launch_app, wireless_only, bus, mode, change):
    app, base = launch_app, wireless_only
    if change == "missing index":
        (base / "ifindex").unlink()
    if change == "broken phy":
        (base / "phy80211").symlink_to(base / "missing", target_is_directory=True)
    if change == "broken parent":
        (base / "device").unlink()
        (base / "device").symlink_to(base / "missing", target_is_directory=True)
    app.hw.refresh()
    if change == "index":
        (base / "ifindex").write_text("25")
    elif change == "parent gone":
        (base / "device").unlink()
    elif change == "device":
        (base / "device").unlink()
        (base / "device").symlink_to(bus / "1-1.4.3", target_is_directory=True)
    elif change == "interface":
        base.rename(base.parent.parent / "previous")
        (base / "wireless").mkdir(parents=True)
        (base / "ifindex").write_text("24")
        (base / "device").symlink_to(bus / "1-1.4.4", target_is_directory=True)
    launch(app, mode)
    assert not app.wardriving and not app.recon_running
    assert ownership.owner() is None and "USB connection changed" in app.toast_text
