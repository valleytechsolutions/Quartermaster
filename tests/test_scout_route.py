"""Saved connector intent cannot override a current hardware owner."""
from copy import deepcopy
import json
import os

import pytest

from quartermaster.nodes import scout_route as route
from quartermaster.nodes import scout_companion_profile as profile
from quartermaster.system import config

BOOT = "12345678-1234-1234-1234-123456789012"
NEXT = "12345678-1234-1234-1234-123456789013"


@pytest.mark.parametrize("want,previous", [("usb", "scout"), ("scout", "usb"), ("gpio", "auto")])
def test_route_waits_for_different_valid_boot(want, previous):
    cfg = dict(top_connector_mode=want, top_connector_previous=previous, top_connector_after_boot=BOOT)
    before = deepcopy(cfg)
    for current in (BOOT, "", "bad", True):
        assert route.effective(cfg, boot=current) == previous
    assert route.effective(cfg, boot=NEXT) == want
    assert cfg == before


@pytest.mark.parametrize("guard", ["", "bad", False, 12, []])
def test_invalid_route_fence_cannot_enable_usb(guard):
    cfg = dict(top_connector_mode="usb", top_connector_previous="scout", top_connector_after_boot=guard)
    assert route.effective(cfg, boot=NEXT) == "scout"


@pytest.mark.parametrize("role,previous", [("node", "gps"), ("gps", "node")])
def test_serial_role_waits_independently(role, previous):
    cfg = dict(top_port=role, top_connector_uart_previous=previous, top_connector_uart_after_boot=BOOT,
               top_connector_mode="usb", top_connector_previous="usb", top_connector_after_boot=NEXT)
    assert route.effective_uart(cfg, boot=BOOT) == previous
    assert route.effective_uart(cfg, boot=NEXT) == role
    assert route.effective(cfg, boot=BOOT) == "usb"


def test_existing_configuration_is_not_migrated():
    for cfg in ({}, {"top_port": "node", "top_usb": True}, {"scout_companion_enabled": True}):
        before = deepcopy(cfg)
        assert route.effective(cfg, boot=BOOT) == "auto"
        assert route.effective_uart(cfg, boot=BOOT) == cfg.get("top_port", "gps")
        assert cfg == before


def test_partial_or_malformed_legacy_marker_still_blocks_serial(tmp_path, monkeypatch):
    from quartermaster.nodes import scout_gpio, scout_profile
    marker = tmp_path / scout_profile.MARKER
    marker.parent.mkdir(parents=True)
    marker.write_text("broken")
    monkeypatch.setattr(scout_gpio, "configured", lambda **_: False)
    assert route.legacy_present(tmp_path)
    monkeypatch.setattr(route, "legacy_present", lambda: True)
    assert not route.serial_enabled({"top_port": "node", "gps_source": "auto"}, boot=BOOT)


def test_uart_aliases_are_resolved_without_opening_them():
    aliases = {"/dev/serial0": "/dev/ttyAMA0", "/dev/by-id/header": "/dev/ttyAMA0",
               "/dev/by-id/lc29h": "/dev/ttyUSB0"}
    resolve = lambda value: aliases.get(value, value)
    for value in ("/dev/serial0", "/dev/ttyS0", "/dev/ttyAMA0", "/dev/by-id/header"):
        assert route.uart_gps_selected(value, uart="/dev/ttyAMA0", resolve=resolve)
    for value in ("auto", "off", "gpsd", "/dev/by-id/lc29h", "/dev/ttyUSB1"):
        assert not route.uart_gps_selected(value, uart="/dev/ttyAMA0", resolve=resolve)


def test_scout_reserves_unprepared_route_and_usb_preserves_approval(monkeypatch):
    monkeypatch.setattr(profile, "companion_reserved", lambda *_args, **_kw: True)
    cfg = dict(top_connector_mode="usb", top_connector_previous="scout", top_connector_after_boot=BOOT)
    assert route.reserved(None, cfg, cardputer=True, boot=BOOT)
    assert not route.reserved(object(), cfg, cardputer=True, boot=NEXT)
    cfg.update(top_connector_mode="scout", top_connector_previous="usb")
    assert route.reserved(None, cfg, cardputer=True, boot=NEXT)
    assert not route.reserved(None, cfg, cardputer=False, boot=NEXT)


def test_gpio_preparation_changes_only_mux_after_structural_preflight(monkeypatch):
    events = []
    def ready(**kwargs):
        events.append(("check", kwargs.get("require_usb_disabled", True)))
        return True, ""
    monkeypatch.setattr(profile, "host_ready", ready)
    assert route.prepare_gpio(cardputer=True, switch=lambda on: events.append(("mux", on)) or True) == (True, "")
    assert events == [("check", False), ("mux", False), ("check", True)]


def test_failed_structural_preflight_never_touches_mux(monkeypatch):
    monkeypatch.setattr(profile, "host_ready", lambda **_: (False, "Secondary SPI chip select must already be disabled"))
    assert not route.prepare_gpio(cardputer=True, switch=lambda _: pytest.fail("Must not change routing"))[0]


def test_failed_mux_write_does_not_claim_ready(monkeypatch):
    checks = []
    monkeypatch.setattr(profile, "host_ready", lambda **kw: checks.append(kw) or (True, ""))
    assert not route.prepare_gpio(cardputer=True, switch=lambda _: False)[0]
    assert len(checks) == 1


@pytest.mark.parametrize("changed", [True, False])
def test_accessories_route_requires_observed_mux_off(monkeypatch, changed):
    from quartermaster.nodes import scout_companion_transport
    values = iter((True, not changed))
    writes = []
    monkeypatch.setattr(scout_companion_transport, "_gpio_led_on", lambda *_: next(values))
    assert route.prepare_accessories(switch=lambda value: writes.append(value) or True) is changed
    assert writes == [False]


@pytest.mark.skipif(os.name != "posix", reason="Protected marker ownership is a POSIX contract")
def test_explicit_usb_suppresses_marker_without_removing_it(tmp_path):
    marker = tmp_path / profile.MARKER
    marker.parent.mkdir(parents=True)
    for path in (tmp_path, tmp_path / "etc", marker.parent):
        path.chmod(0o755)
    marker.write_text(json.dumps(profile.PROFILE))
    marker.chmod(0o644)
    boot = tmp_path / route.BOOT_ID
    boot.parent.mkdir(parents=True)
    boot.write_text(BOOT)
    cfg = dict(top_connector_mode="usb", top_connector_previous="auto", top_connector_after_boot=BOOT)
    before = marker.read_bytes()
    assert profile.approved(cardputer=True, root=tmp_path, owner=os.getuid(), cfg=cfg) is not None
    boot.write_text(NEXT)
    assert profile.approved(cardputer=True, root=tmp_path, owner=os.getuid(), cfg=cfg) is None
    assert marker.read_bytes() == before


def test_connector_preferences_roundtrip(tmp_path):
    path = tmp_path / "settings.json"
    cfg = config.load(path)
    cfg.update(top_connector_mode="usb", top_connector_previous="scout", top_connector_after_boot=BOOT,
               top_port="node", top_connector_uart_previous="gps", top_connector_uart_after_boot=BOOT,
               gps_source="/dev/ttyUSB0", top_usb=False, deep_scan=True, scout_scan_band="all")
    config.save(cfg, path)
    loaded = config.load(path)
    for key in ("top_connector_mode", "top_connector_previous", "top_connector_after_boot", "top_port",
                "top_connector_uart_previous", "top_connector_uart_after_boot", "gps_source", "top_usb",
                "deep_scan", "scout_scan_band"):
        assert loaded[key] == cfg[key]
