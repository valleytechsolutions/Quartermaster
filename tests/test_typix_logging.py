"""A desktop display profile must reach real CSV output, not only a mocked UI."""

import csv

import pytest

from quartermaster.modes.engine import Wardrive
from quartermaster.radio.wifi import parse_iw_scan
from tests.fakes import QuietFleet
from tests.test_core import FIX, NOW, SCAN
from tests.test_engine import ADAPTERS, FakeGPS


@pytest.mark.parametrize("mode", ["track", "extremes"])
@pytest.mark.parametrize("alerts", [False, True])
def test_typix_records_all_bands_and_bluetooth_after_fix_and_saves_on_stop(tmp_path, mode, alerts):
    gps = FakeGPS({"valid": False})
    drive = Wardrive({"ble": False, "drive_alerts": alerts, "drive_alert_tones": False,
                      "log_rows": mode, "log_without_fix": "off"}, gps, root=tmp_path,
                     adapters=ADAPTERS, fleet=QuietFleet, clock=lambda: NOW, display_profile="typix")
    wifi = parse_iw_scan(SCAN)
    ble = [{"address": "C4:7C:8D:11:22:01", "name": "Test receiver", "rssi": -60, "address_type": 0}]
    drive.start()
    try:
        drive._wifi_sink(wifi, ADAPTERS[0])
        drive._ble_sink(ble, {})
        assert drive.status()["waiting_for_fix"] and drive.status()["rows"] == 0
        assert drive.log_path is None
        gps.fix = FIX
        drive._wifi_sink(wifi, ADAPTERS[0])
        drive._ble_sink(ble, {})
        status = drive.status()
        assert status["gps_usable"] and not status["waiting_for_fix"]
        assert status["bands"] == {"2.4": 1, "5": 1, "6": 1}
        assert status["wifi"] == 3 and status["ble"] == 1 and status["rows"] == 4
        assert drive.writer is not None and not drive.failed and not drive.write_fault
    finally:
        drive.stop()
    with drive.log_path.open(newline="") as stream:
        header = next(csv.reader(stream))
        rows = list(csv.DictReader(stream))
    assert "display=1024x768" in header and len(rows) == 4
    assert [row["Type"] for row in rows].count("WIFI") == 3
    assert [row["Type"] for row in rows].count("BLE") == 1
    assert all(float(row["CurrentLatitude"]) == FIX["latitude"] for row in rows)
    assert all(float(row["CurrentLongitude"]) == FIX["longitude"] for row in rows)
    assert drive.status()["rows"] == 4 and drive.active_log() is None
