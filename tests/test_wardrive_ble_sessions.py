"""Delayed Bluetooth calls cannot escape the recording session that owns them."""

import threading

import pytest

from quartermaster.modes import engine
from quartermaster.system import ownership
from tests.fakes import QuietFleet
from tests.test_core import FIX
from tests.test_engine import FakeGPS


class Scanner:
    def __init__(self, *, active=lambda: True, **options):
        self.active = active
        self.closed = 0
        self.entered = threading.Event()

    def scan(self):
        self.entered.set()
        return []

    def close(self):
        self.closed += 1


def drive(root, scanner=None):
    cfg = {"ble": True, "wifi": False, "log_rows": "track", "adsb": False, "lora": False,
           "power_guard": False, "deep_scan": False, "drive_alerts": False}
    return engine.Wardrive(cfg, FakeGPS(FIX), root=root, adapters=[], ble=scanner, fleet=QuietFleet,
                          guard=None, deep=None, alerts=None)


@pytest.mark.parametrize("pending", ["scan", "close"])
def test_stop_retains_ownership_until_the_ble_worker_finishes(tmp_path, monkeypatch, pending):
    release, closing = threading.Event(), threading.Event()

    class DelayedScanner(Scanner):
        def scan(self):
            self.entered.set()
            if pending == "scan":
                assert release.wait(10)
            return [{"address": "02:00:00:00:00:01", "rssi": -50}]

        def close(self):
            closing.set()
            if pending == "close":
                assert release.wait(10)
            super().close()

    scanner = DelayedScanner()
    mode = drive(tmp_path / "first", scanner)
    admitted = []
    monkeypatch.setattr(mode, "_ble_sink", lambda *args: admitted.append(args))
    mode.start()
    worker, session = mode._ble_thread, mode._stop
    join = worker.join
    # Exercise an expired bounded join without spending five seconds on a fake call.
    monkeypatch.setattr(worker, "join", lambda timeout=None: join(0))
    try:
        assert scanner.entered.wait(2)
        if pending == "close":
            session.set()
            assert closing.wait(2)
        mode.stop()
        before = len(admitted)
        assert mode.state == "stopped" and scanner.closed == 0
        assert mode._owns_radios and ownership.owner() == "wardrive"
        assert not mode._ble_finished.is_set()
        assert mode.gps.snapshot() == FIX
        with pytest.raises(ownership.Busy):
            ownership.claim("recon")
        with pytest.raises(RuntimeError, match="Bluetooth is still stopping"):
            mode.start()
        other = drive(tmp_path / "next", Scanner())
        with pytest.raises(RuntimeError, match="Bluetooth is still stopping"):
            other.start()
        assert not other.logs.exists()
        release.set()
        join(2)
        assert not worker.is_alive()
        assert scanner.closed == 1 and mode._ble_finished.is_set()
        assert not mode._owns_radios and ownership.owner() is None
        assert session.is_set() and len(admitted) == before
        assert not engine._ble_stopping
        ownership.claim("recon")
        ownership.release("recon")
    finally:
        release.set()
        join(2)
        mode.stop()


def test_owned_scanners_and_stop_tokens_belong_to_one_drive(tmp_path, monkeypatch):
    made = []

    def make(**options):
        scanner = Scanner(**options)
        made.append(scanner)
        return scanner

    monkeypatch.setattr(engine, "BleScanner", make)
    mode = drive(tmp_path)
    mode.start()
    first_session = mode._stop
    assert made[0].entered.wait(2)
    assert made[0].active()
    mode.stop()
    assert first_session.is_set() and not made[0].active() and made[0].closed == 1
    mode.start()
    try:
        assert len(made) == 2 and made[1].entered.wait(2)
        assert mode._stop is not first_session
        assert first_session.is_set() and not made[0].active() and made[1].active()
    finally:
        mode.stop()
    assert [scanner.closed for scanner in made] == [1, 1]


def test_worker_finalizer_closes_only_its_captured_scanner(tmp_path):
    old, replacement = Scanner(), Scanner()
    mode = drive(tmp_path, replacement)
    session, finished = threading.Event(), threading.Event()
    session.set()
    mode._ble_worker(session, old, finished)
    assert old.closed == 1 and replacement.closed == 0
    assert finished.is_set()


def test_failed_ble_thread_start_closes_scanner_and_releases_ownership(tmp_path, monkeypatch):
    scanner = Scanner()
    mode = drive(tmp_path, scanner)
    original = threading.Thread.start

    def start(worker):
        if worker.name == "ble":
            raise RuntimeError("synthetic worker start failure")
        return original(worker)

    monkeypatch.setattr(threading.Thread, "start", start)
    with pytest.raises(RuntimeError, match="synthetic worker start failure"):
        mode.start()
    assert mode.state == "stopped" and scanner.closed == 1
    assert mode._ble_finished.is_set() and not mode._owns_radios
    assert ownership.owner() is None and not engine._ble_stopping
