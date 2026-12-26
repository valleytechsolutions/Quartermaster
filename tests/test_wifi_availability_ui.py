"""Missing 6 GHz is explained from cached OS facts, never enabled by a UI diagnostic."""

from copy import deepcopy
import json
from unittest.mock import patch

import pytest

from quartermaster.system import config, diagnostics, radio_choices
from quartermaster.ui import wifi_availability
from quartermaster.ui.screens.hardware import Hardware
from quartermaster.ui.screens.performance import Diagnostics
from tests.test_ui import make_app


def radio(six="disabled", country="00"):
    return dict(interface="wlan1", label="USB tri-band", band_label="dual-band", external=True,
                bands=["2.4", "5"], driver="mt7921u", usb_id="0e8d:7961", radio_id="wifi:" + "a" * 32,
                mac="private", serial="private", band_availability={
                    "state": "known", "enabled_counts": {"2.4": 11, "5": 28, "6": 59 if six == "enabled" else 0},
                    "disabled_counts": {"2.4": 3, "5": 0, "6": 59 if six == "disabled" else 0}, "six_ghz": six},
                wifi_regulatory={"state": "known", "country": country, "source": "phy", "self_managed": True})


def test_disabled_six_explains_world_domain_without_promising_a_fix():
    adapter = radio()
    assert wifi_availability.hint(adapter) == "Check OS Wi-Fi country for 6 GHz"
    rows = wifi_availability.rows([diagnostics.wifi_band_status(adapter)])
    assert ("OS Wi-Fi country", "00 (world)") in rows
    assert ("6 GHz enabled", "0") in rows
    assert ("6 GHz disabled", "59") in rows
    assert ("6 GHz", "6 GHz disabled by Linux") in rows
    assert ("Regulatory source", "Per-radio") in rows
    assert wifi_availability.hint(radio(country="US")) == "6 GHz disabled by Linux"


@pytest.mark.parametrize("state", ["enabled", "unreported"])
def test_no_disabled_hint_when_band_is_enabled_or_not_reported(state):
    adapter = radio(state)
    assert not wifi_availability.hint(adapter)
    rows = wifi_availability.rows([adapter])
    assert ("6 GHz", "Enabled" if state == "enabled" else "6 GHz not reported") in rows


@pytest.mark.parametrize("bad", [True, -1, 513, "59", [], float("nan")])
def test_invalid_or_stale_counts_are_unknown_not_disabled(bad):
    adapter = radio()
    adapter["band_availability"]["disabled_counts"]["6"] = bad
    assert diagnostics.wifi_band_status(adapter)["band_availability"] == {"state": "unknown", "six_ghz": "unknown"}
    assert not wifi_availability.hint(adapter)
    adapter = radio()
    adapter["band_availability"]["state"] = "unknown"
    assert not wifi_availability.hint(adapter)


def test_export_allowlists_country_counts_and_drops_raw_data_without_mutation():
    adapter = radio()
    adapter["band_availability"].update(raw="private", frequencies=[5975])
    adapter["wifi_regulatory"].update(raw="private", bssid="private")
    cfg = dict(config.DEFAULTS, country="FR", deep_scan="debug", private="secret")
    before = deepcopy((cfg, adapter))
    found = diagnostics.collect(cfg, [adapter])
    exported = json.dumps(found)
    assert "private" not in exported and "secret" not in exported and "5975" not in exported
    assert found["radios"][0]["wifi_regulatory"]["country"] == "00"
    assert before == (cfg, adapter)
    assert found["settings"]["deep_scan"] == "debug"
    adapter["wifi_regulatory"]["country"] = "private"
    assert diagnostics.wifi_band_status(adapter)["wifi_regulatory"]["state"] == "unknown"


@pytest.mark.parametrize("count", [0, 512])
def test_empty_or_oversized_aggregate_inventory_is_unknown(count):
    adapter = radio("unreported")
    adapter["band_availability"]["enabled_counts"] = dict.fromkeys(("2.4", "5", "6"), count)
    adapter["band_availability"]["disabled_counts"] = dict.fromkeys(("2.4", "5", "6"), count)
    assert diagnostics.wifi_band_status(adapter)["band_availability"]["state"] == "unknown"


def test_hardware_and_diagnostics_use_cached_fields_and_keep_other_bands(tmp_path, monkeypatch):
    from quartermaster.system import wifi_regulatory
    monkeypatch.setattr(wifi_regulatory, "snapshot", lambda _: pytest.fail("UI must not probe"))
    app = make_app(tmp_path)
    app.hw.adapters = [radio()]
    before = deepcopy(app.cfg)
    cards = Hardware().cards(app)
    card = next(c for c in cards if c.get("radio") is app.hw.adapters[0])
    assert card["detail"] == "Check OS Wi-Fi country for 6 GHz"
    assert card["bands"] == ["2.4", "5"]
    assert ("OS Wi-Fi country", "00 (world)") in Diagnostics().rows(app)
    assert app.cfg == before


def test_other_error_and_disabled_preference_keep_priority(tmp_path):
    app = make_app(tmp_path)
    adapter = radio()
    app.hw.adapters = [adapter]
    adapter["wifi_health"] = {}
    with patch("quartermaster.ui.screens.hardware.wifi_health.words", return_value="Wi-Fi blocked"):
        card = next(c for c in Hardware().cards(app) if c.get("radio") is adapter)
        assert card["detail"] == "Wi-Fi blocked"
    app.cfg["radio_assignments"] = radio_choices.changed(app.cfg, adapter, "off")
    card = next(c for c in Hardware().cards(app) if c.get("radio") is adapter)
    assert card["detail"] == "Disabled for wardrive and Recon"
    assert card["bands"] == ()


def test_older_inventory_does_not_invent_availability():
    assert diagnostics.wifi_band_status({"bands": ["2.4", "5"]}) == {}
    assert wifi_availability.rows([{"bands": ["2.4", "5"]}]) == []
