"""Scout controls stay useful without owning or reconfiguring the header."""

from copy import deepcopy
import time

import pytest

from quartermaster.nodes import scout_companion_profile
from quartermaster.nodes.scout_companion import CompanionProfile
from quartermaster.system import hardware
from quartermaster.ui import scout_gpio, scout_link, screens
from tests.test_nodes import ONE, TWO, Rig
from tests.test_scout_saved_ui import disconnected
from tests.test_ui import make_app, press, screen_text


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(scout_gpio.scout_gpio, "configured", lambda **_: False)
    monkeypatch.setattr(scout_companion_profile, "host_ready", lambda **_: (True, ""))
    app, rig = disconnected(tmp_path)
    app._scout_profile = CompanionProfile(accepted=True, expected_factory_id=ONE, require_obsclock=True)
    app._top_connector_effective = "scout"
    original = app.nodes.node

    def verified_companion(identity):
        node = original(identity)
        if identity == ONE:
            # This fixture represents the capabilities retained from a verified
            # Companion HELLO, not capabilities inferred from the board name.
            node["capabilities"] = ["wifi24", "wifi5", "compat", "noled", "espnow", "hub", "ble"]
        return node

    monkeypatch.setattr(app.nodes, "node", verified_companion)
    yield app, rig
    hardware._held.clear()
    hardware._marks.clear()


def forbid_io(patch, app):
    def forbidden(*args, **kwargs):
        pytest.fail("A Scout status action must not change hardware or ownership")
    patch.setattr(app.nodes, "connect_scout", forbidden)
    patch.setattr(app.nodes, "disconnect_scout", forbidden)
    patch.setattr(scout_gpio.scout_gpio, "check", forbidden)
    patch.setattr(hardware, "set_top_usb", forbidden)


def test_switch_cap_action_stays_visible_with_connect_and_check(rig, drawn, tmp_path):
    app, rig = rig
    app.push(scout_link.ScoutLinkStatus(ONE))
    text = screen_text(app, drawn)
    assert "Switch cap" in text and "Check GPIO" in text and "Back" in text
    assert "Connect C5" in text
    app.compose().save(tmp_path / "scout-cap-switch-entry.png")


@pytest.mark.parametrize("mode", ["usb", "gpio", "scout", "auto"])
def test_saved_scout_always_has_gpio_check_and_own_controls(rig, monkeypatch, drawn, mode):
    app, rig = rig
    app._top_connector_effective = mode
    app._scout_profile = None
    monkeypatch.setattr(scout_companion_profile, "host_ready", lambda **_: (False, "Top connector USB mux must already be disabled"))
    before, gps, opened = deepcopy(app.cfg), app.gps.snapshot(), len(rig.bus.ports)
    with monkeypatch.context() as patch:
        forbid_io(patch, app)
        scout_gpio.open_scout(app)
        assert isinstance(app.screen, screens.NodeDetail) and app.screen.node_id == ONE
        actions = app.screen.actions(app.screen.node(app), app)
        assert {"transport", "hub", "band", "ble", "scout-help"} <= {key for key, _, _ in actions}
        assert "connector" not in {key for key, _, _ in actions}
        app.screen.index = next(i for i, row in enumerate(actions) if row[0] == "transport")
        press(app, "ENTER")
        assert isinstance(app.screen, scout_link.ScoutLinkStatus)
        text = " ".join(screen_text(app, drawn).split())
        assert "Header USB is enabled." in text
        assert app.screen.hints(app) == [("R", "Check GPIO"), ("S", "Switch cap"), ("Esc", "Back")]
        press(app, "R", "ENTER", "T")
        assert isinstance(app.screen, scout_link.ScoutLinkStatus)
        assert app.cfg == before and app.gps.snapshot() == gps and len(rig.bus.ports) == opened


@pytest.mark.parametrize("hub", [False, True])
@pytest.mark.parametrize("activity", ["", "Stop the wardrive first", "Stop Recon first"])
def test_live_status_refresh_preserves_scanner_or_hub_owner(rig, monkeypatch, drawn, hub, activity):
    app, rig = rig
    node = app.nodes.node(ONE)
    node.update(connected=True, error="", hub=hub, hub_ready=hub, transport="scout-gpio-sync2w-v1",
                transport_status={"sampled_at": time.monotonic(), "received": 7, "queued": 0})
    original = app.nodes.node
    monkeypatch.setattr(app.nodes, "node", lambda ident: node if ident == ONE else original(ident))
    monkeypatch.setattr(app, "flash_blocked", lambda: activity)
    before, gps, opened = deepcopy(app.cfg), app.gps.snapshot(), len(rig.bus.ports)
    with monkeypatch.context() as patch:
        forbid_io(patch, app)
        page = scout_link.ScoutLinkStatus(ONE)
        app.push(page)
        assert "Top connector · Live" in screen_text(app, drawn)
        press(app, "R", "ENTER", "T")
        text = " ".join(screen_text(app, drawn).split())
        assert "The existing Scout connection is unchanged." in text
        assert "Stop the wardrive first" not in text and "Stop Recon first" not in text
        assert app.screen is page and ("OK", "Connect C5") not in page.hints(app)
        assert app.cfg == before and app.gps.snapshot() == gps and len(rig.bus.ports) == opened
        actions = screens.NodeDetail.actions(node, app)
        assert ("hub", "Role", "Hub" if hub else "Scanner") in actions
        assert ("pair" in {key for key, _, _ in actions}) is hub
        assert ("band" in {key for key, _, _ in actions}) is not hub


def test_ready_status_opens_explicit_connect_page_without_connecting(rig, monkeypatch):
    app, _ = rig
    with monkeypatch.context() as patch:
        forbid_io(patch, app)
        page = scout_link.ScoutLinkStatus(ONE)
        app.push(page)
        assert ("OK", "Connect C5") in page.hints(app)
        press(app, "ENTER")
        assert isinstance(app.screen, scout_link.ScoutLink) and app.screen.worker is None


@pytest.mark.parametrize("blocked", ["Stop the wardrive first", "Stop Recon first", "Wait for the Scout connection to finish"])
def test_busy_state_keeps_status_but_has_no_connect_action(rig, monkeypatch, blocked):
    app, _ = rig
    monkeypatch.setattr(app, "flash_blocked", lambda: blocked)
    with monkeypatch.context() as patch:
        forbid_io(patch, app)
        page = scout_link.ScoutLinkStatus(ONE)
        app.push(page)
        assert page.hints(app) == [("R", "Check GPIO"), ("S", "Switch cap"), ("Esc", "Back")]
        press(app, "ENTER", "R")
        assert app.screen is page


def test_full_host_check_is_required_even_with_an_approved_profile(rig, monkeypatch):
    app, _ = rig
    calls = []
    monkeypatch.setattr(scout_companion_profile, "host_ready", lambda **kw: calls.append(kw) or
                        (False, "Display SPI chip select still reserves BCM7"))
    page = scout_link.ScoutLinkStatus(ONE)
    assert page.connection_action(app) is None
    assert calls == [{"cardputer": True}]
    assert "Display SPI" in str(page.host_result[1])


@pytest.mark.parametrize("reason", ["permission denied /private/diagnostic aabbccddeeff", "", "FLOW2 profile is configured"])
def test_host_check_shows_only_fixed_diagnostic_reasons(rig, monkeypatch, drawn, reason):
    app, _ = rig
    monkeypatch.setattr(scout_companion_profile, "host_ready", lambda **_: (False, reason))
    with monkeypatch.context() as patch:
        forbid_io(patch, app)
        page = scout_link.ScoutLinkStatus(ONE)
        app.push(page)
        text = " ".join(screen_text(app, drawn).split())
        assert "Legacy Scout GPIO profile" in text if reason.startswith("FLOW2") else "Host check unavailable." in text
        assert "/private" not in text and "aabbccddeeff" not in text
        assert page.connection_action(app) is None


def test_cached_preflight_is_rechecked_before_explicit_connect(rig, monkeypatch):
    app, _ = rig
    ready = [True]
    monkeypatch.setattr(scout_companion_profile, "host_ready", lambda **_: (ready[0], "" if ready[0] else
                        "Top connector USB mux must already be disabled"))
    page = scout_link.ScoutLinkStatus(ONE)
    app.push(page)
    assert ("OK", "Connect C5") in page.hints(app)
    ready[0] = False
    press(app, "ENTER")
    assert app.screen is page and page.connection_action(app) is None


@pytest.mark.parametrize("state", ["disconnected", "interrupted", "recovering"])
def test_cached_counters_do_not_hide_current_idle_diagnostic_or_recovery(rig, monkeypatch, drawn, state):
    app, _ = rig
    node = app.nodes.node(ONE)
    node.update(connected=False, transport="scout-gpio-sync2w-v1",
                transport_status={"sampled_at": time.monotonic() - 30, "received": 99})
    original = app.nodes.node
    monkeypatch.setattr(app.nodes, "node", lambda ident: node if ident == ONE else original(ident))
    monkeypatch.setattr(scout_companion_profile, "host_ready", lambda **_: (False,
                        "Top connector USB mux must already be disabled"))
    if state == "interrupted":
        monkeypatch.setattr(scout_gpio, "recovery_required", lambda *args, **kwargs: True)
    elif state == "recovering":
        monkeypatch.setattr(app.nodes, "scout_recovery_status", lambda **_: {"state": "recovering"})
    with monkeypatch.context() as patch:
        forbid_io(patch, app)
        app.push(scout_link.ScoutLinkStatus(ONE))
        text = " ".join(screen_text(app, drawn).split())
        if state == "disconnected":
            assert "Header USB is enabled." in text and "Host check" in text
            assert "Waiting for status" not in text
        else:
            assert ("Connection interrupted" if state == "interrupted" else "Reconnecting") in text
            assert "Received records" in text and "99" in text
            assert "Header USB is enabled." not in text


def test_other_scout_identity_and_wireless_nodes_cannot_connect_this_gpio(rig, monkeypatch):
    app, _ = rig
    assert scout_link.ScoutLinkStatus(TWO).connection_action(app) is None
    node = app.nodes.node(ONE)
    node["wireless"] = True
    monkeypatch.setattr(app.nodes, "node", lambda _: node)
    assert scout_link.ScoutLinkStatus(ONE).connection_action(app) is None
    assert "transport" not in {key for key, _, _ in screens.NodeDetail.actions(node, app)}


def test_diy_does_not_gain_scout_gpio_controls(rig):
    app, _ = rig
    app.cardputer = False
    page = scout_link.ScoutLinkStatus(ONE)
    assert page.hints(app) == [("Esc", "Back")]
    assert "transport" not in {key for key, _, _ in screens.NodeDetail.actions(app.nodes.node(ONE), app)}


def test_unverified_hub_capability_is_not_inferred_from_scout_board_name(rig):
    app, _ = rig
    node = app.nodes.node(ONE)
    node.update(capabilities=["wifi24", "wifi5", "ble"], hub=False, connected=False)
    actions = screens.NodeDetail.actions(node, app)
    assert "hub" not in {key for key, _, _ in actions}
    assert ("transport", "GPIO link", "Check") in actions


@pytest.mark.parametrize("caps,shown", [(["wifi24", "wifi5", "espnow"], False),
                                      (["wifi24", "wifi5", "espnow", "ble"], True), ([], True)])
def test_scout_bluetooth_control_respects_verified_optional_capability(rig, monkeypatch, caps, shown):
    app, _ = rig
    node = app.nodes.node(ONE)
    node.update(capabilities=caps, connected=bool(caps), hub=False)
    monkeypatch.setattr(app.nodes, "node", lambda _: node)
    changed = []
    monkeypatch.setattr(app.nodes, "set_ble", lambda *args: changed.append(args))
    before = deepcopy(app.cfg)
    page = screens.NodeDetail(ONE)
    app.push(page)
    actions = page.actions(node, app)
    assert ("ble" in {key for key, _, _ in actions}) is shown
    assert "band" in {key for key, _, _ in actions}
    if shown:
        page.index = next(i for i, row in enumerate(actions) if row[0] == "ble")
        press(app, "ENTER")
        assert changed == ([(ONE, not node["ble"])] if "ble" in caps else [])
        if not caps:
            assert app.screen is page
            assert "verify its capabilities" in str(app.toast_text)
    assert app.cfg == before


@pytest.mark.parametrize("caps", [[], ["wifi24", "wifi5", "espnow"], ["wifi24", "wifi5", "espnow", "ble"]])
def test_scout_hub_has_no_local_bluetooth_control(rig, caps):
    app, _ = rig
    node = app.nodes.node(ONE)
    node.update(capabilities=caps, hub=True, hub_ready=True)
    actions = {key for key, _, _ in screens.NodeDetail.actions(node, app)}
    assert "hub" in actions and "pair" in actions
    assert "ble" not in actions and "band" not in actions


@pytest.mark.parametrize("caps", [[], ["wifi24", "wifi5"]])
def test_optional_scout_bluetooth_filter_does_not_change_generic_node_controls(rig, caps):
    app, _ = rig
    node = app.nodes.node(ONE)
    node.update(board="esp32-c5", capabilities=caps, hub=False)
    actions = {key for key, _, _ in screens.NodeDetail.actions(node, app)}
    assert {"ble", "band"} <= actions


@pytest.mark.parametrize("action", ["band", "ble", "hub"])
def test_fresh_manager_preserves_saved_scout_settings_until_capabilities_are_verified(tmp_path, action):
    cfg = {"country": "US", "nodes": [
        {"id": ONE, "board": "scout-c5", "name": "Scout", "wifi_band": "5", "ble": True, "hub": action == "hub"},
        {"id": TWO, "name": "Other C5", "wifi_band": "2.4", "ble": False},
    ]}
    rig = Rig(tmp_path / "bus", {}, cfg)
    app = make_app(tmp_path, manager=rig.manager, country="US", country_set=True, nodes=cfg["nodes"])
    assert app.nodes.node(ONE)["capabilities"] == []
    assert app.nodes.node(ONE)["wifi_band"] == "5"
    before, entries = deepcopy(app.cfg), deepcopy(app.nodes.entries())
    page = screens.NodeDetail(ONE)
    app.push(page)
    page.index = next(i for i, row in enumerate(page.actions(page.node(app), app)) if row[0] == action)
    press(app, "ENTER", "ENTER")
    assert app.screen is page
    assert "verify its capabilities" in str(app.toast_text)
    assert app.cfg == before and app.nodes.entries() == entries
    assert not rig.bus.ports


def test_pending_requested_mode_does_not_override_effective_route(rig):
    app, _ = rig
    app.cfg["top_connector_mode"] = "scout"
    app._top_connector_effective = "usb"
    page = scout_link.ScoutLinkStatus(ONE)
    assert page.connection_action(app) is None
    assert "not the active connector mode" in str(page.host_result[1])


@pytest.mark.parametrize("profile,legacy,expected", [("companion", True, False), ("none", False, False),
                                                    ("legacy", True, True), ("none", True, True)])
def test_global_factory_bands_are_only_shown_for_legacy_scout(rig, monkeypatch, profile, legacy, expected):
    from quartermaster.nodes.scout_managed import FirmwareProfile
    app, _ = rig
    if profile == "none":
        app._scout_profile = None
    elif profile == "legacy":
        app._scout_profile = FirmwareProfile("1.3.2-scout-gpio-exp.1", accepted=True,
                                            clock_rate_error_ppm=10000, expected_factory_id=ONE)
    app._scout_gpio_presence = (time.monotonic(), legacy)
    monkeypatch.setattr(scout_gpio, "_flow_configured", lambda _: pytest.fail("Settings must not probe host GPIO"))
    monkeypatch.setattr("quartermaster.nodes.scout_profile.approved", lambda **_: None)
    before = deepcopy(app.cfg)
    app.open("Settings")
    keys = [row[0] for row in app.screen.items]
    assert keys.count("scout_status") == 1
    assert ("scout_scan_band" in keys) is expected
    assert app.cfg == before


@pytest.mark.parametrize("route", ["Settings", "Hardware", "Logs"])
def test_non_cardputer_navigation_does_not_import_omitted_scout_ui(rig, monkeypatch, route):
    import builtins
    app, _ = rig
    app.cardputer = False
    original = builtins.__import__

    def without_scout(name, *args, **kwargs):
        assert name != "quartermaster.ui.scout_gpio", "DIY packages omit this module"
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_scout)
    app.open(route)


def test_troubleshooting_text_fits_cardputer_content():
    from quartermaster.ui.gfx import Canvas, W, font
    canvas = Canvas()
    height = 22 + sum(12 * len(canvas.wrap(text, W - 20, font("ui", 9))) + 3
                      for text in scout_link.ScoutHelp.DETAILS)
    assert height <= 130
