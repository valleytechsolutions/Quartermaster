"""Visible connector controls save intent while hardware stays owned."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from quartermaster.nodes import scout_route, scout_companion_profile
from quartermaster.ui import scout_gpio, scout_link, screens
from quartermaster.ui.top_connector import TopConnector, busy_reason, save_request, save_serial_request
from quartermaster.system import hardware
from tests.test_scout_route import BOOT, NEXT
from tests.test_ui import make_app, press, screen_text


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(scout_route, "boot_id", lambda *_: BOOT)
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **_: False)
    monkeypatch.setattr(scout_companion_profile, "host_ready", lambda **_: (False, "Host setup needed"))
    monkeypatch.setattr("quartermaster.ui.top_connector.mux_status", lambda: "usb")
    value = make_app(tmp_path, country="US", country_set=True, gps_source="/dev/ttyUSB0",
                     deep_scan=True, top_port="gps", top_usb=True)
    yield value
    value.nodes.owner = None
    value._scout_gpio_workers = []
    value.nodes.stop()


def test_settings_have_one_always_visible_connector_entry(app, drawn):
    app.open("Settings")
    keys = [entry[0] for entry in app.screen.items]
    assert keys.count("top_connector") == 1 and "top_usb" not in keys and "top_port" not in keys
    app.screen.index = keys.index("top_connector")
    press(app, "ENTER")
    assert isinstance(app.screen, TopConnector)
    text = screen_text(app, drawn)
    assert all(word in text for word in ("USB board", "Scout GPIO", "C5 Serial", "GPIO accessories"))


@pytest.mark.parametrize("profile", ["st7735-128", "st7789-240", "r36max"])
def test_other_platforms_do_not_gain_connector_controls(profile):
    items = screens.Settings(diy=True, waveshare=profile != "r36max").items
    assert not {"top_connector", "top_port", "top_usb"} & {item[0] for item in items}


def test_pending_route_has_no_live_side_effects(app, monkeypatch):
    app._top_connector_effective = "scout"
    app.companion_top_reserved = True
    original = deepcopy(app.cfg)
    profile = app._scout_profile = object()
    with monkeypatch.context() as patch:
        patch.setattr(hardware, "set_top_usb", lambda *_: pytest.fail("Cannot switch during selection"))
        patch.setattr(app.nodes, "disconnect_scout", lambda: pytest.fail("Normal shutdown owns release"))
        assert save_request(app, "usb", boot=BOOT)
    assert app._top_connector_effective == "scout" and app._scout_profile is profile
    assert app.companion_top_reserved
    assert scout_route.effective(app.cfg, boot=BOOT) == "scout"
    assert scout_route.effective(app.cfg, boot=NEXT) == "usb"
    for key, value in original.items():
        if not key.startswith("top_connector_"):
            assert app.cfg[key] == value


@pytest.mark.parametrize("kind", ["wardrive", "drive_wait", "drive_stopping", "recon", "recon_stopping",
                                 "node", "flash", "connect", "recovery", "worker", "hub", "top_board"])
def test_live_owner_blocks_confirmed_change(app, monkeypatch, kind):
    if kind == "wardrive":
        monkeypatch.setattr(type(app), "wardriving", property(lambda _: True))
    elif kind == "drive_wait":
        app._drive_waits = True
    elif kind == "drive_stopping":
        app.drive = SimpleNamespace(state="stopping")
    elif kind == "recon":
        monkeypatch.setattr(type(app), "recon_running", property(lambda _: True))
    elif kind == "recon_stopping":
        app.recon.state = "stopping"
    elif kind == "node":
        app.nodes.owner = object()
    elif kind == "flash":
        monkeypatch.setattr(app, "flashing", lambda: True)
    elif kind == "connect":
        app.nodes._scout_connecting = True
    elif kind == "recovery":
        monkeypatch.setattr(scout_gpio, "recovery_busy", lambda _: True)
    elif kind == "worker":
        app._scout_gpio_workers = [(SimpleNamespace(is_alive=lambda: True), None)]
    elif kind == "hub":
        monkeypatch.setattr(app.nodes, "known", lambda: [{"connected": True, "hub": True}])
    else:
        app.cfg["top_board"] = "babelfin"
    before = deepcopy(app.cfg)
    assert busy_reason(app) and not save_request(app, "usb", boot=BOOT)
    assert not save_serial_request(app, True, boot=BOOT)
    assert app.cfg == before


def test_confirmation_rechecks_activity_started_after_dialog(app, monkeypatch):
    actions = []
    app.push(TopConnector())
    monkeypatch.setattr(app, "confirm", lambda *_args, **_kw: actions.append(_args[3]))
    press(app, "ENTER")
    before = deepcopy(app.cfg)
    app._drive_waits = True
    assert actions and not actions[0]()
    assert app.cfg == before


@pytest.mark.parametrize("save", [lambda app: save_request(app, "usb", boot=BOOT),
                                 lambda app: save_serial_request(app, True, boot=BOOT)])
def test_save_failure_rolls_back_settings(app, monkeypatch, save):
    before = deepcopy(app.cfg)
    monkeypatch.setattr(app, "save", lambda: False)
    assert not save(app)
    assert app.cfg == before


@pytest.mark.parametrize("source", ["/dev/serial0", "/dev/ttyS0", "/dev/header-alias"])
def test_serial_refuses_selected_uart_gps(app, monkeypatch, source):
    app.cfg["gps_source"] = source
    monkeypatch.setattr(hardware, "cardputer_uart", lambda: "/dev/header-alias")
    before = deepcopy(app.cfg)
    assert not save_serial_request(app, True, boot=BOOT)
    assert app.cfg == before and not app._top_serial_enabled
    assert "UART GPS" in app.toast_text


def test_serial_request_preserves_running_gps_and_usb(app):
    before = deepcopy(app.cfg)
    assert save_serial_request(app, True, boot=BOOT)
    assert app.cfg["top_port"] == "node" and not app._top_serial_enabled
    assert scout_route.effective_uart(app.cfg, boot=BOOT) == "gps"
    assert scout_route.effective_uart(app.cfg, boot=NEXT) == "node"
    assert app.cfg["gps_source"] == before["gps_source"] and app.cfg["top_usb"] == before["top_usb"]


def test_same_boot_reopen_cannot_take_uart_from_gps(app, tmp_path):
    assert save_serial_request(app, True, boot=BOOT)
    other = make_app(tmp_path, **app.cfg)
    assert not other._top_serial_enabled and not other.nodes.top_on
    other.nodes.stop()


def test_new_boot_native_uart_excludes_serial_gps(app, monkeypatch, tmp_path):
    assert save_serial_request(app, True, boot=BOOT)
    monkeypatch.setattr(scout_route, "boot_id", lambda *_: NEXT)
    other = make_app(tmp_path, **app.cfg)
    assert other._top_serial_enabled and other.nodes.top_on and other.gps.allow_uart is False
    assert not other.companion_top_reserved and other.top_usb.want
    before = deepcopy(other.cfg)
    other.change("gps_source", "/dev/serial0")
    assert other.cfg == before
    other.nodes.stop()


def test_usb_route_blocks_all_scout_entry_points(app):
    app._top_connector_effective = "usb"
    app._scout_profile = object()
    assert not scout_gpio.prepared(app)
    assert not scout_gpio.companion_ready_to_enable(app)
    assert not scout_link.available(app)
    assert not app.auto_connect_scout()


def test_scout_link_has_no_connector_routing_navigation(app, drawn):
    app.push(scout_link.ScoutLink())
    page = app.screen
    assert ("T", "Top connector") not in page.hints(app)
    press(app, "T")
    assert app.screen is page
    assert "USB board" not in screen_text(app, drawn)


def test_unprepared_scout_route_reserves_before_cap_probe(tmp_path, monkeypatch):
    monkeypatch.setattr(scout_route, "boot_id", lambda *_: NEXT)
    app = make_app(tmp_path, top_connector_mode="scout", top_connector_previous="usb",
                   top_connector_after_boot=BOOT, top_usb=True)
    assert app._scout_profile is None and app.companion_top_reserved
    assert app.top_usb.reserved and app.cap.cap.reserved and app.nodes.top_reserved
    app.nodes.stop()


def test_usb_and_serial_can_be_staged_in_one_cold_changeover(app):
    app._top_connector_effective = "scout"
    app.companion_top_reserved = True
    assert save_request(app, "usb", boot=BOOT)
    assert save_serial_request(app, True, boot=BOOT)
    assert app.companion_top_reserved and not app._top_serial_enabled
    assert scout_route.effective(app.cfg, boot=NEXT) == "usb"
    assert scout_route.effective_uart(app.cfg, boot=NEXT) == "node"


def test_legacy_flow2_cannot_enable_serial(app, monkeypatch):
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **_: True)
    before = deepcopy(app.cfg)
    assert not save_serial_request(app, True, boot=BOOT)
    assert app.cfg == before
    assert not scout_route.serial_enabled(dict(app.cfg, top_port="node"), boot=NEXT)


def test_mux_failure_keeps_header_probes_reserved(app, tmp_path, monkeypatch):
    from functools import partial
    from tests import test_ui
    monkeypatch.setattr(test_ui, "App", partial(test_ui.App, top_connector_fault=True))
    blocked = test_ui.make_app(tmp_path, top_port="node")
    assert blocked.top_usb.reserved and blocked.cap.cap.reserved and blocked.nodes.top_reserved
    assert not blocked._top_serial_enabled
    blocked.nodes.stop()


@pytest.mark.parametrize("mode,mux_failed,legacy", [("gpio", False, False), ("gpio", True, False),
                                                  ("gpio", False, True), ("scout", False, True),
                                                  ("usb", False, True)])
def test_entry_sets_uart_gps_eligibility_before_worker_starts(tmp_path, monkeypatch, mode, mux_failed, legacy):
    from quartermaster import __main__ as entry
    from quartermaster.logbook import gnss, wigle
    from quartermaster.modes import engine
    from quartermaster.nodes import scout_profile
    from quartermaster.system import config, faults
    from quartermaster.ui import app as app_module, display, keys
    import threading

    gps_source = "/dev/serial0" if legacy else "/dev/ttyUSB0"
    expected_fault = mux_failed or legacy
    cfg = dict(config.DEFAULTS, top_port="node", gps_source=gps_source, top_board="standard",
               top_connector_mode=mode, top_connector_previous="usb", top_connector_after_boot=BOOT)
    before, seen = deepcopy(cfg), []
    entered = threading.Event()

    class GPS:
        allow_uart = True

        def __init__(self, source, **kwargs):
            self.source = source

        def run(self, stopped):
            seen.append(self.allow_uart)
            entered.set()
            stopped.wait()

    def build_app(*args, cap, **kwargs):
        assert entered.wait(2)
        assert args[2].allow_uart is expected_fault
        assert args[2].source == gps_source
        assert kwargs.get("top_connector_fault", False) is expected_fault
        assert cap.reserved is expected_fault
        return SimpleNamespace(logs_dir=tmp_path, run=lambda: None)

    monkeypatch.setattr(config, "load", lambda: cfg)
    monkeypatch.setattr(scout_route, "boot_id", lambda *_: NEXT)
    monkeypatch.setattr(scout_route, "legacy_present", lambda: legacy)
    monkeypatch.setattr(scout_route, "prepare_accessories", lambda: pytest.fail("Legacy route must not switch")
                        if legacy else not mux_failed)
    monkeypatch.setattr(scout_route, "prepare_gpio", lambda **_: pytest.fail("Legacy route must not switch"))
    monkeypatch.setattr(hardware, "set_top_usb", lambda *_: pytest.fail("No unowned route changes"))
    monkeypatch.setattr(scout_profile, "approved", lambda **_: None)
    monkeypatch.setattr(scout_companion_profile, "approved", lambda **_: None)
    monkeypatch.setattr(entry.os, "umask", lambda _: None)
    monkeypatch.setattr(entry.signal, "signal", lambda *_: None)
    monkeypatch.setattr(display, "FramebufferDisplay", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(keys, "EvdevInput", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(gnss, "GPS", GPS)
    monkeypatch.setattr(app_module, "App", build_app)
    monkeypatch.setattr(app_module, "HardwareWatch", lambda **_: None)
    monkeypatch.setattr(engine, "DEFAULT_ROOT", tmp_path)
    monkeypatch.setattr(faults, "path", tmp_path / "errors.log")
    monkeypatch.setattr(wigle, "prune_empty", lambda _: None)
    assert entry.main(["--no-splash"]) == 0
    assert seen == [expected_fault] and cfg == before


def test_saved_unprepared_scout_has_gpio_status_without_connector_routing(tmp_path, monkeypatch):
    from tests.test_scout_saved_ui import disconnected
    from tests.test_nodes import ONE
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **_: True)
    monkeypatch.setattr(scout_companion_profile, "host_ready", lambda **_: (False, "Host setup needed"))
    monkeypatch.setattr("quartermaster.ui.top_connector.mux_status", lambda: "unknown")
    app, rig = disconnected(tmp_path)
    app._scout_profile = None
    before, opened = deepcopy(app.cfg), len(rig.bus.ports)
    try:
        node = app.nodes.node(ONE)
        actions = screens.NodeDetail.actions(node, app)
        labels = [label for _, label, _ in actions]
        assert len(labels) == len(set(labels))
        assert "scout-check" not in {row[0] for row in actions}
        assert ("transport", "GPIO link", "Check") in actions
        assert "connector" not in {row[0] for row in actions}
        app.push(screens.NodeDetail(ONE))
        app.screen.index = [key for key, _, _ in actions].index("transport")
        press(app, "ENTER")
        assert isinstance(app.screen, scout_link.ScoutLinkStatus)
        assert app.cfg == before and len(rig.bus.ports) == opened
    finally:
        app.nodes.stop()
