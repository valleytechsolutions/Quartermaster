import json
import threading

import pytest

from quartermaster.alerts import drive_watch, tones
from quartermaster.logbook import wigle
from tests.fakes import Clock, Gps
from tests.test_core import FIX, NOW
from tests.test_drive_watch import META_BLE, Player, watch, wifi
from tests.test_alert_reliability import player_rig


def test_slow_alert_sync_keeps_radio_and_ui_controls_responsive_without_losing_the_record(tmp_path, monkeypatch):
    entered, release, controlled, stopped = (threading.Event() for _ in range(4))
    failures = []

    def sync(fd):
        entered.set()
        assert release.wait(5)

    monkeypatch.setattr(wigle, "fsync", sync)
    clock, player = Clock(), Player()
    watched = drive_watch.DriveWatch({}, Gps(FIX), tmp_path, player=player, clock=clock, monotonic=clock)
    watched._synced = -1e9
    watched.start(NOW)
    controller = stopper = None

    def control():
        try:
            watched.listening("ble", True)
            watched.status()
            watched.banner()
            assert watched.quiet()
        except Exception as error:
            failures.append(error)
        finally:
            controlled.set()

    def stop():
        watched.stop()
        stopped.set()

    try:
        watched.offer_wifi([wifi("B4:1E:52:00:00:01", "Flock-1A")])
        assert entered.wait(2)
        controller = threading.Thread(target=control)
        controller.start()
        assert controlled.wait(1), "alert-log fsync blocked the BLE/UI control lock"
        assert not failures
        stopper = threading.Thread(target=stop)
        stopper.start()
        assert not stopped.wait(0.05), "stop must wait for the in-flight record"
    finally:
        release.set()
        if controller is not None:
            controller.join(timeout=2)
        if stopper is not None:
            stopper.join(timeout=2)
        watched.stop()
    assert stopped.is_set() and watched._log is None and watched._thread is None
    rows = [json.loads(line) for line in watched.log_path.read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["address"] == "B4:1E:52:00:00:01" and rows[0]["alert"]
    assert rows[0]["receiver"] == {"latitude": FIX["latitude"], "longitude": FIX["longitude"]}
    assert not player.calls and watched.errors == 0


@pytest.mark.parametrize("change", [{"drive_alert_min": "high"}, {"drive_alert_floor": -40}, {"drive_watch": []}])
def test_changed_filters_are_rechecked_after_a_slow_log_write_before_audio(tmp_path, monkeypatch, change):
    own = "drive_watch" in change
    cfg = {"drive_watch": ["Patrol"]} if own else {}
    weak = "drive_alert_min" in change
    if weak:
        cfg["drive_alert_min"] = "low"
    watched = watch(tmp_path, fresh=True, **cfg)
    write = watched._write

    def write_then_change(record):
        write(record)
        # A UI change while storage was busy comes after classification but before the tone is queued.
        watched.configure(dict(cfg, **change))

    monkeypatch.setattr(watched, "_write", write_then_change)
    network = wifi("AA:BB:CC:00:00:02", "Flock-test") if weak else wifi(
        "B4:1E:52:00:00:01", "Patrol" if own else "", rssi=-60)
    watched.offer_wifi([network])
    watched.drain()
    assert not watched.player.calls and not watched.alert_list()[0]["tone"]
    watched.stop()
    assert len(watched.log_path.read_text().splitlines()) == 1


@pytest.mark.parametrize("distinct", [False, True])
def test_a_tone_that_expires_during_speaker_preparation_never_starts(tmp_path, monkeypatch, distinct):
    player, clock, started = player_rig(tmp_path, monkeypatch)
    assert player.play("caw", kind="flock", distinct=distinct)
    deadline = tones.DISTINCT_EXPIRE_SECONDS if distinct else tones.EXPIRE_SECONDS
    clock.advance(deadline - 0.25)

    def prepare(*args, **kwargs):
        clock.advance(0.5)
        return tmp_path / "tone.wav"

    monkeypatch.setattr(player, "path", prepare)
    assert player.step() is None and not started and player._request is None
    assert player.play("ping", kind="glasses", distinct=distinct)
    assert player.step() == "glasses" and len(started) == 1


def test_rotating_ble_handoffs_cannot_keep_evicted_devices_alive(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_watch, "MAX_DEVICES", 8)
    clock = Clock()
    watched = watch(tmp_path, clock, fresh=True)
    devices = [dict(META_BLE, address="C1:22:33:44:55:%02X" % number) for number in range(50)]
    for device in devices:
        watched.offer_ble(device)
        watched.drain()
        clock.advance(1)
    reachable, pending = set(), list(watched.devices.values())
    while pending:
        device = pending.pop()
        if id(device) in reachable:
            continue
        reachable.add(id(device))
        if device.get("handed") is not None:
            pending.append(device["handed"])
        pending.extend(device.get("handed_to", ()))
    assert len(reachable) == len(watched.devices) == 8
    assert len(watched.alert_list()) == 1 and watched.player.calls == [("ping", "glasses")]
    # Two addresses that continue speaking are still distinguished after old history has been evicted.
    for _ in range(3):
        for device in devices[-2:]:
            watched.offer_ble(device)
        watched.drain()
        clock.advance(1)
    assert len(watched.alert_list()) == 2
    watched.stop()
    rows = [json.loads(line) for line in watched.log_path.read_text().splitlines()]
    assert len({row["address"] for row in rows}) == 50 and sum(row["alert"] for row in rows) == 2
