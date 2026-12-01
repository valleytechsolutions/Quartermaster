import json
import struct

import pytest

from quartermaster import radios, recon
from quartermaster.engine import Wardrive
from quartermaster.recon_engine import Recon
from tests.fakes import NoBle, QuietFleet
from tests.test_core import FIX, NO_COUNTRY, NOW, PHY, one_radio
from tests.test_engine import ADAPTERS, FakeGPS


class Sound:
    played, volume = 0, None

    def play(self, volume="high", tone="beep", kind="recon"):
        Sound.played += 1
        Sound.volume = volume


def make(tmp_path, cfg=None, gps=None, clock=None):
    Sound.played = 0
    settings = {"recon_categories": list(recon.CATEGORIES), "recon_display_min": "low", "recon_alert_min": "medium",
                "recon_sound": True}
    settings.update(cfg or {})
    return Recon(settings, gps or FakeGPS(FIX), root=tmp_path, adapters=ADAPTERS, ble=NoBle(), fleet=QuietFleet,
                 sound=Sound(), clock=clock or (lambda: NOW))


def wifi(bssid, ssid="", rssi=-60):
    return {"bssid": bssid, "ssid": ssid, "rssi": rssi, "channel": 6, "frequency": 2437, "security": "WPA2",
            "band": "2.4"}


def test_classifier_grades_the_known_families():
    assert recon.classify_wifi("00:25:DF:11:22:33", "")["category"] == "axon"
    assert recon.classify_wifi("B4:1E:52:00:00:01", "Flock-1A2B")["category"] == "flock"
    ring = recon.classify_wifi("00:B4:63:00:00:01", "Ring Setup 1f")
    assert ring["category"] == "ring" and ring["confidence"] == recon.MEDIUM
    assert recon.classify_wifi("AA:BB:CC:00:00:01", "My Home WiFi")["category"] is None
    # A locally administered (randomised) address never supplies vendor evidence.
    assert recon.classify_wifi("02:25:DF:11:22:33", "")["category"] is None
    axon = recon.advertisement_from_properties(manufacturer={0x034D: b"\x01\x02"},
                                               uuids=["0000fe6b-0000-1000-8000-00805f9b34fb"])
    graded = recon.classify_ble("11:22:33:44:55:66", 1, axon)
    assert graded["category"] == "axon" and graded["confidence"] == recon.STRONG
    airtag = recon.advertisement_from_properties(manufacturer={0x004C: bytes([0x12, 0x19]) + bytes(25)})
    assert recon.classify_ble("C1:22:33:44:55:66", 1, airtag)["category"] == "airtag"
    ibeacon = bytes([2, 0x15]) + bytes(16) + struct.pack(">HHb", 1, 2, -59)
    beacon = recon.advertisement_from_properties(manufacturer={0x004C: ibeacon})
    assert recon.classify_ble("C1:22:33:44:55:66", 1, beacon)["beacon"]["minor"] == 2
    assert len(recon.VENDOR_PREFIXES) > 150 and set(recon.CATEGORY_LABELS) == set(recon.CATEGORIES)


@pytest.mark.parametrize("name,category", [
    ("Saxon Speaker", None), ("Interflock Headphones", None), ("Lab-AXON", "axon"), ("Flock-1", "flock"),
])
def test_camera_name_hints_respect_word_starts(name, category):
    ad = recon.advertisement_from_properties(name=name)
    result = recon.classify_ble("02:00:00:00:00:01", 1, ad)
    assert result["category"] == category
    assert result["confidence"] == (recon.LOW if category else recon.NONE)


def test_recon_flags_alerts_and_logs_only_flagged_devices(tmp_path):
    r = make(tmp_path)
    r.start()
    r.observe("wifi", wifi("00:25:DF:11:22:33", "", -48))
    r.observe("wifi", wifi("AA:BB:CC:00:00:01", "Coffee Shop"))
    r.observe("ble", {"address": "11:22:33:44:55:66", "address_type": 1, "rssi": -70, "name": "",
                      "manufacturer": {0x004C: bytes([0x12, 0x19]) + bytes(25)}, "uuids": [], "service_data": {}})
    summary = r.summary()
    assert (summary["wifi"], summary["ble"], summary["flagged"]) == (2, 1, 2)
    assert [d["category"] for d in r.device_list()] == ["axon", "airtag"]
    assert len(r.device_list(show_all=True)) == 3
    assert len(r.alerts) == 2 and r.alerts[-1]["category"] == "axon" and Sound.played == 2
    r.observe("wifi", wifi("00:25:DF:11:22:33", "", -40))
    assert len(r.alerts) == 2 and Sound.volume == "medium"
    assert r.device("wifi", "00:25:DF:11:22:33")["best_rssi"] == -40
    r.stop()
    lines = [json.loads(line) for line in r.log_path.read_text().splitlines()]
    assert {line["address"] for line in lines} == {"00:25:DF:11:22:33", "11:22:33:44:55:66"}
    assert lines[0]["confidence"] == "medium" and lines[0]["receiver"]["latitude"] == FIX["latitude"]
    assert r.log_path.stat().st_mode & 0o777 == 0o600 and r.log_path.parent.name == "recon"


def test_recon_respects_the_watch_list_and_evidence_level(tmp_path):
    r = make(tmp_path, {"recon_categories": ["flock"], "recon_display_min": "medium", "recon_sound": False})
    r.start()
    r.observe("wifi", wifi("00:25:DF:11:22:33"))                     # axon: not on the watch list
    r.observe("wifi", wifi("AA:BB:CC:00:00:02", "Flock-test"))       # flock by name only: weak
    r.observe("wifi", wifi("B4:1E:52:00:00:01", "x"))                # flock OUI: medium
    assert [d["address"] for d in r.device_list()] == ["B4:1E:52:00:00:01"] and Sound.played == 0
    r.stop()


def test_recon_alert_sounds_follow_the_saved_choices_from_the_home_screen(tmp_path, monkeypatch):
    from unittest.mock import Mock, call
    from quartermaster.recon_engine import AlertSound
    from quartermaster.ui.screens import Home
    from tests.test_ui import make_app, press

    app = make_app(tmp_path, drive_alert_volume="low", drive_alert_tones=False)
    player = Mock()
    app.recon.sound = AlertSound(player)
    monkeypatch.setattr(app.recon, "classify", lambda transport, item:
                        {"category": item["ssid"], "confidence": recon.STRONG})

    def observe(number, category):
        app.recon.observe("wifi", wifi("02:00:00:00:00:%02X" % number, category))

    press(app, "R", "SPACE", "ESC")
    try:
        assert app.recon_running and isinstance(app.screen, Home)
        observe(1, "flock")
        observe(2, "axon")
        observe(3, "ring")
        app.change("drive_alert_sounds", {"flock": "chirp", "axon": "silent"})
        observe(4, "flock")
        observe(5, "axon")
        app.change("drive_alert_mute", ["flock"])
        observe(6, "flock")
        app.change("recon_sound", False)
        observe(7, "ring")
        assert len(app.recon.alerts) == 7
        assert player.play.call_args_list == [call("caw", "low", kind="recon-flock"),
                                             call("siren", "low", kind="recon-axon"),
                                             call("beep", "low", kind="recon"),
                                             call("chirp", "low", kind="recon-flock")]
    finally:
        app.stop_recon()


def test_recon_notices_a_device_that_travels_with_you(tmp_path):
    clock = [NOW]
    gps = FakeGPS(dict(FIX))
    r = make(tmp_path, gps=gps, clock=lambda: clock[0])
    r.start()
    tag = {"address": "11:22:33:44:55:66", "address_type": 1, "rssi": -70, "name": "", "uuids": [],
           "manufacturer": {0x004C: bytes([0x12, 0x19]) + bytes(25)}, "service_data": {}}
    for minute in range(14):
        clock[0] = NOW + minute * 60
        gps.fix["latitude"] = FIX["latitude"] + minute * 0.001      # about 110 m further each minute
        r.observe("ble", dict(tag, rssi=-70 - minute % 3))
    device = r.device("ble", "11:22:33:44:55:66")
    assert device["follow"] and r.summary()["following"] == 1 and r.alerts[0]["follow"]
    r.stop()


def test_recon_alerts_once_about_devices_that_stay_and_again_when_they_come_back(tmp_path):
    clock = [NOW]
    gps = FakeGPS(dict(FIX))
    r = make(tmp_path, {"drive_alert_volume": "low"}, gps=gps, clock=lambda: clock[0])
    r.start()
    for second in range(0, 3600, 10):
        clock[0] = NOW + second
        r.observe("wifi", wifi("B4:1E:52:00:00:01", "Flock-1"))
        r.observe("wifi", wifi("00:25:DF:11:22:33"))
    assert len(r.alerts) == 2 and Sound.played == 2 and Sound.volume == "low"
    clock[0] += 899
    r.observe("wifi", wifi("B4:1E:52:00:00:01", "Flock-1"))
    assert len(r.alerts) == 2
    clock[0] += 901
    r.observe("wifi", wifi("B4:1E:52:00:00:01", "Flock-1"))
    assert len(r.alerts) == 3
    tag = {"address": "11:22:33:44:55:66", "address_type": 1, "rssi": -70, "name": "", "uuids": [],
           "manufacturer": {0x004C: bytes([0x12, 0x19]) + bytes(25)}, "service_data": {}}
    start = clock[0]
    for minute in range(14):
        clock[0] = start + minute * 60
        gps.fix["latitude"] = FIX["latitude"] + minute * 0.001
        r.observe("ble", tag)
    assert [a["follow"] for a in r.alerts if a["address"] == tag["address"]] == [True, False]
    r.stop()


def test_every_recon_start_asks_iw_again_so_a_wifi_country_set_since_counts(tmp_path, monkeypatch):
    _, asked, said = one_radio(tmp_path, monkeypatch)
    said[0] = NO_COUNTRY
    r = Recon({}, FakeGPS(FIX), root=tmp_path, ble=NoBle(), fleet=QuietFleet, sound=Sound(), clock=lambda: NOW)
    r.start()
    assert [a["bands"] for a in r.adapters] == [a["bands"] for a in r.fleet.adapters] == [["2.4", "5"]]
    r.stop()
    said[0] = PHY
    r.start()
    assert [a["bands"] for a in r.adapters] == [a["bands"] for a in r.fleet.adapters] == [["2.4", "5", "6"]]
    assert len(asked) == 2
    r.stop()


def test_wardrive_and_recon_never_run_together(tmp_path):
    drive = Wardrive({"ble": False}, FakeGPS(FIX), root=tmp_path, adapters=ADAPTERS, fleet=QuietFleet,
                     clock=lambda: NOW)
    r = make(tmp_path)
    drive.start()
    with pytest.raises(radios.Busy, match="Stop the wardrive first"):
        r.start()
    assert r.state == "idle" and radios.owner() == "wardrive"
    drive.stop()
    r.start()
    with pytest.raises(radios.Busy, match="Stop Recon first"):
        Wardrive({"ble": False}, FakeGPS(FIX), root=tmp_path, adapters=ADAPTERS, fleet=QuietFleet).start()
    r.stop()
    assert radios.owner() is None


def remote_id_beacon(oui, address="60601f000001"):
    import struct as s
    basic = bytes([0x02, 0x12]) + b"1581F5FKD229N00A".ljust(20, b"\0") + bytes(3)
    location = bytes([0x12, 0x20, 0, 20, 0]) + s.pack("<ii", 407000000, -740000000) + s.pack("<HHH", 2200, 2200, 2100) + \
        bytes(6)
    pack = bytes([0xF2, 25, 2]) + basic + location
    body = oui + bytes([0x0D, 7]) + pack
    mac = bytes.fromhex(address)
    return b"\x80\x00\x00\x00" + b"\xff" * 6 + mac + mac + b"\x00\x00" + bytes(12) + bytes([0, 0]) + \
        bytes([221, len(body)]) + body


@pytest.mark.parametrize("oui", [b"\xfa\x0b\xbc", b"\x90\x3a\xe6"])
def test_a_drone_remote_id_beacon_decodes_under_both_vendor_ids(oui):
    result = recon.classify_wifi("60:60:1F:00:00:01", frame=remote_id_beacon(oui))
    assert (result["category"], result["confidence"]) == ("drone", recon.STRONG)
    assert result["remote_id"]["id"] == "1581F5FKD229N00A"
    assert round(result["remote_id"]["latitude"], 3) == 40.7


def test_an_unknown_vendor_element_is_not_a_drone():
    result = recon.classify_wifi("AA:BB:CC:00:00:01", frame=remote_id_beacon(b"\x00\x11\x22", "aabbcc000001"))
    assert result["category"] is None
    for oui in (b"\xfa\x0b\xbc", b"\x90\x3a\xe6"):
        result = recon.classify_wifi("AA:BB:CC:00:00:01", frame=remote_id_beacon(oui, "aabbcc000001"))
        assert result["category"] == "drone" and result["remote_id"]["has_location"]
