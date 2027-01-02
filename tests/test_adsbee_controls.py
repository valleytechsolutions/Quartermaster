"""ADSBee is an explicit aircraft source and never becomes a GPS or ESP32 probe."""

import json
from types import SimpleNamespace

import pytest

from quartermaster.aircraft import adsb, adsbee
from quartermaster.nodes.esp32 import NodeManager
from quartermaster.system import config, hardware, language
from quartermaster.ui import radio_screens, screens, sky_screens
from quartermaster.ui.app import serial_ports
from quartermaster.ui.screens.hardware import Hardware, sky_ready
from tests.fakes import usb_serial
from tests.test_ui import make_app, press


SERIAL = "E463A8572B4C1D06"
DEVICE = {"path": "/dev/serial/by-id/usb-Pants_for_Birds_ADSBee_1090_test-if00",
          "real": "/dev/ttyACM0", "serial": SERIAL, "label": "ADSBee 1090", "usb_id": "2e8a:000a"}


def descriptors(root, name, *, manufacturer="Pants for Birds", product="ADSBee 1090", serial=SERIAL):
    folder = root / "usb" / name
    for key, value in (("manufacturer", manufacturer), ("product", product), ("serial", serial)):
        (folder / key).write_text(value + "\n")


def test_passive_inventory_excludes_generic_rp2040_bootloader_and_gps(tmp_path):
    link = "usb-Pants_for_Birds_ADSBee_1090_test-if00"
    sys_tty, dev, by_id = usb_serial(tmp_path, {
        "ttyACM0": ("2e8a:000a", link), "ttyACM1": ("2e8a:000a", ""),
        "ttyACM2": ("2e8a:0003", ""), "ttyUSB0": ("10c4:ea60", "")})
    descriptors(tmp_path, "ttyACM0")
    descriptors(tmp_path, "ttyACM1", manufacturer="Raspberry Pi", product="Pico")
    descriptors(tmp_path, "ttyACM2", manufacturer="Raspberry Pi", product="RP2 Boot")
    descriptors(tmp_path, "ttyUSB0", manufacturer="Quectel", product="LC29H GNSS")
    found = hardware.adsbee_receivers(sys_tty, dev, by_id)
    assert len(found) == 1
    assert found[0] == dict(DEVICE, path=str(by_id / link), real=str((dev / "ttyACM0").resolve()))
    gps = hardware.gps_candidates(sys_tty, dev, extra=(str(by_id / link),), cardputer=False)
    assert all(row["path"] != str(dev / "ttyACM0") and row["path"] != str(by_id / link) for row in gps)
    assert gps[0]["path"] == str(dev / "ttyUSB0") and gps[0]["likely"]
    assert {row["path"] for row in gps} >= {str(dev / "ttyACM1"), str(dev / "ttyACM2")}


def test_known_adsbee_cannot_be_probed_or_offered_as_esp32_even_on_bridge_id(tmp_path):
    # Positive descriptors win over a bridge ID, including if a future board uses one.
    sys_tty, dev, by_id = usb_serial(tmp_path, {"ttyUSB0": ("10c4:ea60", "")})
    descriptors(tmp_path, "ttyUSB0")
    manager = NodeManager({}, serial_factory=lambda *a, **k: pytest.fail("ADSBee was opened as an ESP32"),
                          sys_tty=sys_tty, dev=dev, by_id=by_id, threads=False, bridge_wait=0)
    manager.scan()
    assert not manager.ports and not manager.links
    assert serial_ports(sys_tty, dev, by_id) == []
    assert hardware.gps_candidates(sys_tty, dev, cardputer=False) == []


def test_receiver_mark_keeps_unknown_serial_out_of_gps_candidates(tmp_path):
    sys_tty, dev, _ = usb_serial(tmp_path, {"ttyACM0": ("2e8a:000a", "")})
    path = str(dev / "ttyACM0")
    hardware.mark_port(path, "adsbee")
    try:
        assert hardware.gps_candidates(sys_tty, dev, cardputer=False) == []
    finally:
        hardware.mark_port(path, None)


def test_adsbee_exclusion_preserves_lg290p_and_lc29h_discovery_together(tmp_path):
    sys_tty, dev, by_id = usb_serial(tmp_path, {
        "ttyACM0": ("2e8a:000a", ""),
        "ttyACM1": ("1a86:55d4", ""),
        "ttyUSB0": ("10c4:ea60", ""),
    })
    descriptors(tmp_path, "ttyACM0")
    descriptors(tmp_path, "ttyACM1", manufacturer="Waveshare", product="Quectel LG290P")
    descriptors(tmp_path, "ttyUSB0", manufacturer="Quectel", product="LC29H GNSS")
    receivers = hardware.adsbee_receivers(sys_tty, dev, by_id)
    assert [row["real"] for row in receivers] == [str((dev / "ttyACM0").resolve())]
    candidates = hardware.gps_candidates(sys_tty, dev, cardputer=False)
    by_path = {row["path"]: row for row in candidates}
    assert set(by_path) == {str(dev / "ttyACM1"), str(dev / "ttyUSB0")}
    assert all(row["likely"] for row in candidates)
    assert by_path[str(dev / "ttyACM1")]["label"] == "LG290P USB GPS"


def test_adsbee_is_opt_in_and_its_identity_round_trips_separately(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"adsb": "auto", "deep_scan": True, "wifi_channel_priority": "popular"}))
    cfg = config.load(path)
    assert cfg["adsb_source"] == "auto" and cfg["adsb_adsbee_serial"] == ""
    cfg.update(adsb_source="adsbee", adsb_adsbee_serial=SERIAL, adsb_hackrf_serial="a" * 32)
    config.save(cfg, path)
    restored = config.load(path)
    assert restored["adsb_source"] == "adsbee" and restored["adsb_adsbee_serial"] == SERIAL
    assert restored["adsb_hackrf_serial"] == "a" * 32
    assert restored["deep_scan"] is True and restored["wifi_channel_priority"] == "popular"


@pytest.mark.parametrize("invalid", [None, True, 7, "a b", "a\n", "x" * 129, "\u202eusb"])
def test_config_does_not_accept_invalid_usb_identity(tmp_path, invalid):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"adsb_source": "adsbee", "adsb_adsbee_serial": invalid}))
    assert config.load(path)["adsb_adsbee_serial"] == ""


@pytest.mark.parametrize("square", [False, True])
def test_adsbee_hardware_ready_without_sdr_tools_and_follows_selected_identity(tmp_path, square):
    app = make_app(tmp_path, adsb_source="adsbee")
    app.square = square
    app.hw.adsbees, app.hw.sdr, app.hw.decoder = [DEVICE], [], ""
    assert sky_ready(app) == (True, "")
    card = Hardware.aircraft_card(app, None)
    assert card["tag"] == "USB" and "ADSBee" in card["title"] and "decoded aircraft" in card["detail"]
    assert "ADSBee" in next(row[3] for row in radio_screens.entries(app) if row[0] == "aircraft")
    assert radio_screens.stick(app)[0] == "Ready"
    app.cfg["adsb_adsbee_serial"] = "missing"
    assert sky_ready(app)[0] is False
    assert "Ready:" not in Hardware.aircraft_card(app, None)["detail"]
    app.hw.adsbees = []
    assert radio_screens.stick(app)[0] == "No receiver"


def test_adsbee_picker_requires_unique_known_serial_and_preserves_unplugged_choice(tmp_path, monkeypatch):
    app = make_app(tmp_path, adsb_source="adsbee", adsb_adsbee_serial="saved")
    app.hw.adsbees = [DEVICE, dict(DEVICE), dict(DEVICE, serial="")]
    monkeypatch.setattr(adsbee, "devices", lambda: pytest.fail("Picker queried USB on the UI thread"))
    settings = screens.Settings()
    settings.index = next(i for i, row in enumerate(settings.items) if row[0] == "adsb_adsbee_serial")
    app.push(settings)
    press(app, "ENTER")
    assert [row[0] for row in app.screen.options] == ["", "saved"]
    assert any("unplugged" in str(row) for row in app.screen.options)


def test_receiver_settings_cannot_change_while_viewer_or_wardrive_owns_them(tmp_path):
    app = make_app(tmp_path, adsb_source="adsbee", adsb_adsbee_serial=SERIAL)
    settings = screens.Settings()
    app.sky = SimpleNamespace()
    assert settings.locked(app, "adsb_adsbee_serial") == "the aircraft viewer"
    app.change("adsb_adsbee_serial", "other")
    app.change("adsb_source", "auto")
    assert app.cfg["adsb_adsbee_serial"] == SERIAL and app.cfg["adsb_source"] == "adsbee"
    app.sky = None
    app.drive = SimpleNamespace(state="running")
    assert settings.locked(app, "adsb_adsbee_serial") == "the wardrive"
    app.change("adsb_adsbee_serial", "other")
    assert app.cfg["adsb_adsbee_serial"] == SERIAL


def test_wardrive_aircraft_failure_keeps_its_specific_reason(tmp_path):
    app = make_app(tmp_path, adsb_source="adsbee")
    status = {"state": adsb.FAILED, "detail": "ADSBee disconnected", "aircraft": 2}
    app.drive = SimpleNamespace(state="running", aircraft=SimpleNamespace(status=lambda: status))
    assert sky_ready(app) == (False, "ADSBee disconnected")
    card = Hardware.aircraft_card(app, {"adsb": status})
    assert card["detail"] == "ADSBee disconnected"


@pytest.mark.parametrize("square, expected", [(False, "Track capture"), (True, "Save track")])
def test_decoded_sources_offer_track_capture_without_claiming_raw_frames(square, expected):
    screen = object.__new__(sky_screens.AircraftList)
    screen.chosen = None
    screen.viewer = SimpleNamespace(capture=None, status=lambda: {"raw": False})
    assert screen.hints(SimpleNamespace(square=square))[0] == ("S", expected)


@pytest.mark.parametrize("code", language.CODES)
def test_runtime_adsbee_messages_localize_at_hardware_and_viewer_boundaries(tmp_path, code):
    app = make_app(tmp_path, adsb_source="adsbee")
    source = "No permission to open the ADSBee USB port"
    status = {"state": adsb.DENIED, "detail": source, "aircraft": 0}
    app.drive = SimpleNamespace(state="running", aircraft=SimpleNamespace(status=lambda: status))
    try:
        language.set_language(code)
        expected = language.read_pack(code)["messages"][source]
        assert str(Hardware.aircraft_card(app, {"adsb": status})["detail"]) == expected
        assert str(sky_ready(app)[1]) == expected
        assert str(sky_screens.viewer_words(source)) == expected
        app.drive = None
        app.hw.adsbees = []
        assert str(sky_ready(app)[1]) == language.read_pack(code)["messages"]["ADSBee USB receiver is not connected"]
        assert sky_screens.viewer_words("raw serial content stays data") == "raw serial content stays data"
    finally:
        language.set_language("en")
