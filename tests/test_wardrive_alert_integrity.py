"""Alert pacing must not change the collected observations or saved wardrive data."""

from functools import partial

import pytest

from quartermaster.alerts.drive_watch import DriveWatch
from quartermaster.modes.engine import Wardrive
from tests.fakes import Clock, QuietFleet, networks
from tests.test_core import FIX, NOW
from tests.test_engine import ADAPTERS, FakeGPS


class Player:
    failed = unheard = False

    def __init__(self):
        self.calls = []

    def available(self):
        return True

    def play(self, tone, volume="medium", kind="recon", **kwargs):
        self.calls.append((volume, tone, kind))
        return True

    def cancel(self, *args, **kwargs):
        pass


def replay(root, log_rows, filtered, pacing):
    clock, gps, player = Clock(NOW), FakeGPS({"valid": False}), Player()
    cfg = {"ble": False, "adsb": False, "lora": False, "power_guard": False,
           "log_rows": log_rows, "drive_alerts": pacing is not None,
           "drive_alert_pacing": pacing or "immediate", "drive_alert_types": ["flock", "axon"],
           "drive_alert_sounds": {"flock": "chirp", "axon": "ping"}}
    wifi = networks(120, seed=813)
    for i in range(4):
        wifi[i] = dict(wifi[i], bssid="B4:1E:52:00:00:%02X" % i, ssid="Flock-A%03d" % i, rssi=-55)
    if filtered:
        cfg.update(min_rssi=-80, ble_random=False, log_hidden=False, wifi_bands="2.4",
                   ignore=[wifi[5]["bssid"], wifi[7]["ssid"]])
    drive = Wardrive(cfg, gps, root=root, adapters=ADAPTERS, fleet=QuietFleet, clock=clock,
                     alerts=partial(DriveWatch, threads=False, monotonic=clock), player=player, guard=None, deep=None)
    drive.node_clock = clock
    drive.start()
    last = {}
    try:
        for step in range(72):
            clock.advance(5)
            gps.fix = ({"valid": False} if step < 4 or 28 <= step < 33 else
                       dict(FIX, latitude=FIX["latitude"] + step * 0.0001))
            batch = [dict(net, rssi=net["rssi"] + (step % 7) - 3) for net in wifi]
            # Two adapters hear the same Wi-Fi sweep; their shared tracker still deduplicates its rows.
            drive._wifi_sink(batch, ADAPTERS[0])
            drive._wifi_sink(batch, ADAPTERS[1])
            ble = [{"address": "C0:11:22:33:00:%02X" % i, "address_type": i % 2,
                    "name": "BodyWorn" if i < 4 and step >= 3 else "Device%d" % i,
                    "rssi": -50 - i % 40 + (step // 3) % 5,
                    "manufacturer": {0x034D: bytes([step % 2])} if i < 4 and step >= 3 else {1: b"abc"},
                    "uuids": [], "service_data": {}} for i in range(80)]
            # Identical cached reads and changed evidence at unchanged RSSI must preserve location freshness.
            drive._ble_sink(ble, last)
            drive._ble_sink(ble, last)
            if step % 9 == 0:
                drive._node_ble([dict(ble[4], lag=2.0)])
                drive._wifi_sink([dict(batch[4], lag=2.0)], ADAPTERS[0])
            if drive.watch is not None:
                drive.watch.drain()
    finally:
        drive.stop()
    files = {p.name: p.read_bytes() for p in sorted(drive.logs.iterdir())
             if p.name.endswith((".wigle.csv", ".summary.csv"))}
    assert files and not drive.failed and not drive.error
    summary = drive.tracker.summary()
    assert (summary["wifi"], summary["ble"]) == ((41, 36) if filtered else (120, 80))
    return (files, summary, drive.skipped_no_fix), player.calls


@pytest.mark.parametrize("log_rows", ["track", "extremes"])
@pytest.mark.parametrize("filtered", [False, True])
def test_saved_wardrive_data_is_identical_with_alerts_off_immediate_or_calm(tmp_path, monkeypatch,
                                                                        log_rows, filtered):
    # The trace explicitly advances time and injects observations; background upkeep must not advance it.
    monkeypatch.setattr(Wardrive, "_housekeeping", lambda self: None)
    off, silent = replay(tmp_path / "off", log_rows, filtered, None)
    immediate, tones = replay(tmp_path / "immediate", log_rows, filtered, "immediate")
    calm, _ = replay(tmp_path / "calm", log_rows, filtered, "calm")
    assert immediate == calm == off
    assert not silent and len(tones) == 8
    assert {tone for _, tone, _ in tones} == {"chirp", "ping"}
