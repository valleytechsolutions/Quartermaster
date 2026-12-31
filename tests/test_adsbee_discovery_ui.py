"""Passive receiver discovery must remain visible without opting users in or opening ports."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from quartermaster.aircraft import adsb, adsbee
from quartermaster.system import language
from quartermaster.ui import radio_screens
from quartermaster.ui.screens import hardware as screen
from tests.test_adsbee_controls import DEVICE, SERIAL
from tests.test_ui import make_app

HINT = "Settings > Aircraft source: ADSBee USB"


@pytest.mark.parametrize("source", ["auto", "hackrf"])
@pytest.mark.parametrize("square", [False, True])
def test_unselected_receiver_is_visible_without_opening_or_changing_any_setting(tmp_path, monkeypatch, source, square):
    app = make_app(tmp_path, adsb_source=source, deep_scan=True, wifi_channel_priority="popular")
    app.square = square
    app.hw.adsbees, app.hw.sdr = [DEVICE], []
    before = deepcopy(app.cfg)
    monkeypatch.setattr(adsbee, "devices", lambda: pytest.fail("Hardware card must use its cached passive inventory"))
    monkeypatch.setattr(adsbee, "select_device", lambda *a: pytest.fail("Unselected card must not claim readiness"))
    card = screen.Hardware.unselected_adsbee_card(app)
    assert card["title"] == "Aircraft (ADSBee USB)" and card["right"] == "Not selected"
    assert card["detail"] == HINT and "Ready" not in str(card)
    assert app.cfg == before and app.sky is None


def test_hardware_list_exposes_unselected_receiver_and_radio_refusal_explains_choice(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    app.hw.adsbees, app.hw.sdr, app.hw.decoder = [DEVICE], [], ""
    before = deepcopy(app.cfg)
    monkeypatch.setattr(app, "sky_open", lambda: pytest.fail("Guidance must not start a receiver"))
    cards = [card for card in screen.Hardware().cards(app) if "ADSBee" in str(card.get("title", ""))]
    assert len(cards) == 1 and cards[0]["right"] == "Not selected"
    assert screen.sky_ready(app) == (False, HINT)
    radio_screens.open_entry(app, "aircraft")
    assert app.toast_text == HINT and app.cfg == before and app.sky is None


def test_absent_receiver_keeps_existing_rtl_only_guidance(tmp_path):
    app = make_app(tmp_path)
    app.hw.adsbees, app.hw.sdr = [], []
    assert screen.Hardware.unselected_adsbee_card(app) is None
    assert screen.sky_ready(app) == (False, "No RTL-SDR stick is plugged in")


@pytest.mark.parametrize("found, selected, expected", [
    ([DEVICE, dict(DEVICE, serial="SECOND")], "", "Select one ADSBee USB receiver by its serial number"),
    ([DEVICE, dict(DEVICE)], SERIAL, "Select one ADSBee USB receiver by its serial number"),
    ([dict(DEVICE, serial="")], "", "ADSBee has no usable USB serial number"),
    ([dict(DEVICE, path="")], "", "ADSBee USB port is unavailable"),
])
def test_detected_does_not_bypass_multiple_duplicate_or_incomplete_identity(tmp_path, found, selected, expected):
    app = make_app(tmp_path)
    app.hw.adsbees, app.hw.sdr = found, []
    assert screen.Hardware.unselected_adsbee_card(app)["right"] == "Not selected"
    assert screen.sky_ready(app) == (False, HINT)
    app.cfg.update(adsb_source="adsbee", adsb_adsbee_serial=selected)
    assert screen.Hardware.unselected_adsbee_card(app) is None
    assert screen.sky_ready(app) == (False, expected)
    assert "Ready:" not in screen.Hardware.aircraft_card(app, None)["detail"]


def test_selected_unique_receiver_keeps_single_existing_card_and_ready_path(tmp_path):
    app = make_app(tmp_path, adsb_source="adsbee", adsb_adsbee_serial=SERIAL)
    app.hw.adsbees, app.hw.sdr, app.hw.decoder = [DEVICE], [], ""
    assert screen.Hardware.unselected_adsbee_card(app) is None
    assert screen.sky_ready(app) == (True, "")
    cards = [card for card in screen.Hardware().cards(app) if "ADSBee" in str(card.get("title", ""))]
    assert len(cards) == 1 and "Ready: decoded aircraft" in cards[0]["detail"]
    app.hw.adsbees = []
    assert screen.sky_ready(app) == (False, "ADSBee USB receiver is not connected")


@pytest.mark.parametrize("kind", ["rtl", "system", "node", "node_error", "hackrf", "wardrive"])
def test_an_unselected_receiver_never_overrides_current_source_or_specific_failure(tmp_path, monkeypatch, kind):
    app = make_app(tmp_path)
    app.hw.adsbees, app.hw.sdr = [DEVICE], []
    expected = (True, "")
    if kind == "rtl":
        app.hw.sdr, app.hw.decoder = [{"label": "RTL"}], "/usr/bin/rtl_adsb"
    elif kind == "system":
        app.hw.sky_use = adsb.SYSTEM
    elif kind == "node":
        monkeypatch.setattr(screen, "aircraft_node_status", lambda _: {"sources": ["node"], "detail": "Clock pending"})
        expected = (True, "Clock pending")
    elif kind == "node_error":
        monkeypatch.setattr(screen, "aircraft_node_status", lambda _: {"present": True, "detail": "Node unsupported"})
        expected = (False, "Node unsupported")
    elif kind == "hackrf":
        app.cfg["adsb_source"] = "hackrf"
        monkeypatch.setattr(screen, "hackrf_ready", lambda _: (False, "Explicit HackRF error"))
        expected = (False, "Explicit HackRF error")
    else:
        app.drive = SimpleNamespace(state="running", aircraft=None)
        expected = (False, "This wardrive does not listen for aircraft")
    assert screen.sky_ready(app) == expected
    assert screen.Hardware.unselected_adsbee_card(app)["right"] == "Not selected"


@pytest.mark.parametrize("code", language.CODES)
def test_discovery_words_follow_existing_language_packs(tmp_path, code):
    app = make_app(tmp_path)
    app.hw.adsbees, app.hw.sdr = [DEVICE], []
    try:
        language.set_language(code)
        messages = language.read_pack(code)["messages"]
        card = screen.Hardware.unselected_adsbee_card(app)
        assert str(card["detail"]) == messages[HINT]
        assert str(card["right"]) == messages["Not selected"]
        assert str(screen.sky_ready(app)[1]) == messages[HINT]
    finally:
        language.set_language("en")
