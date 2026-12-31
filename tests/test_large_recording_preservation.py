"""Large synthetic recordings must keep their rows through upkeep and saving."""

import csv

import pytest

from quartermaster.modes import engine
from quartermaster.logbook import wigle
from tests.fakes import QuietFleet
from tests.test_core import FIX, NOW
from tests.test_engine import ADAPTERS, FakeGPS, summary_of


def batch(start, count):
    frequencies = (("2.4", 2412, 1), ("5", 5180, 36), ("6", 5955, 1))
    rows = []
    for number in range(start, start + count):
        band, frequency, channel = frequencies[number % 3]
        rows.append({"bssid": "02:00:%02X:%02X:%02X:%02X" % (
            number >> 24 & 255, number >> 16 & 255, number >> 8 & 255, number & 255),
            "ssid": "Synthetic", "rssi": -50, "frequency": frequency, "channel": channel,
            "band": band, "security": "WPA2", "capabilities": "[WPA2-PSK-CCMP][ESS]"})
    return rows


@pytest.mark.parametrize("mode", ("extremes", "track"))
def test_forty_thousand_devices_survive_upkeep_rotation_and_stop(tmp_path, monkeypatch, mode):
    # Drive upkeep explicitly; the synthetic clock must not race a real timer.
    monkeypatch.setattr(engine.Wardrive, "_housekeeping", lambda self: None)
    clock = [NOW]
    drive = engine.Wardrive({"ble": False, "adsb": False, "power_guard": False,
                            "log_rows": mode}, FakeGPS(dict(FIX, accuracy=3.0)),
                           root=tmp_path, adapters=ADAPTERS, fleet=QuietFleet,
                           clock=lambda: clock[0])
    drive.start()
    count = 40_000
    try:
        for start in range(0, count, 1000):
            heard = batch(start, 1000)
            drive._wifi_sink(heard, ADAPTERS[0])
            drive._wifi_sink([dict(row, rssi=-80) for row in heard], ADAPTERS[1])
            clock[0] += 180
            drive._tidy()
            status = drive.status()
            assert status["wifi"] == start + 1000
            assert not status["failed"] and not status["write_fault"]
            cap = engine.MAX_TRACKED_EXTREMES if mode == "extremes" else engine.MAX_TRACKED
            assert len(drive.tracker.devices) <= cap
    finally:
        drive.stop()

    addresses, saved_rows = set(), 0
    for path in drive.log_paths:
        with path.open(encoding="utf-8", newline="") as handle:
            next(handle)
            for row in csv.DictReader(handle):
                addresses.add(row["MAC"])
                saved_rows += 1
        assert not wigle.journal_path(path).exists()
    assert len(addresses) == count
    assert saved_rows == drive.rows == count * 2
    summary = summary_of(drive.log_paths[0])
    assert len(summary) == count
    assert {row["MAC"] for row in summary} == addresses
    assert sum(int(row["LogRows"]) for row in summary) == saved_rows
    assert drive.status()["state"] == "stopped"
    assert not drive.failed and not drive.write_fault
