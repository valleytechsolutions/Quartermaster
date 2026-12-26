"""Periodic display refresh must not wait behind a durable upload receipt."""

import threading
from types import SimpleNamespace

from quartermaster.online import uploads
from tests.test_core import NOW
from tests.test_ui import KEYS, make_app
from tests.test_uploads import make_log


def test_display_keeps_complete_counts_during_slow_receipt_save(tmp_path, monkeypatch):
    app = make_app(tmp_path, keys=KEYS)
    log = make_log(app.logs_dir)
    initial = app.upload_status()
    assert initial["services"]["wardrift"]["sent"] == 0
    entered, release, displayed = threading.Event(), threading.Event(), threading.Event()
    result, accepted = [], []
    sync = uploads.wigle.fsync

    def stalled_sync(fd):
        entered.set()
        assert release.wait(5)
        sync(fd)

    monkeypatch.setattr(uploads.wigle, "fsync", stalled_sync)

    def record():
        accepted.append(app.uploader.ledger.record(
            log.name, "wardrift", uploads.Outcome(uploads.DONE, "Accepted"), NOW))

    def display():
        # Invalidation must not throw away the previous complete display value.
        app.stale()
        result.append(app.upload_status())
        displayed.set()

    writer = threading.Thread(target=record)
    reader = threading.Thread(target=display)
    try:
        writer.start()
        assert entered.wait(2)
        reader.start()
        assert displayed.wait(1), "Upload receipt fsync blocked display refresh"
        assert writer.is_alive() and not accepted
        assert result == [initial]
        assert result[0]["services"]["wardrift"]["sent"] == 0
    finally:
        release.set()
        writer.join(5)
        if reader.ident is not None:
            reader.join(5)
    assert not writer.is_alive() and not reader.is_alive() and accepted == [True]
    app.stale()
    assert app.upload_status()["services"]["wardrift"]["sent"] == 1
    assert uploads.Ledger(app.uploader.ledger.path).state(log.name, "wardrift") == uploads.DONE


def test_status_snapshot_is_detached_and_reads_only_requested_files(tmp_path):
    ledger = uploads.Ledger(tmp_path / "uploads.json")
    name = "quartermaster_20261226-120000.wigle.csv"
    ledger.data = {name: {"wardrift": {
        "state": uploads.RETRY, "detail": "Queued", "counts": {"accepted": 123},
        "manual": {"token": "a" * 32, "size": 1, "mtime_ns": 1, "failures": 0, "polls": 0}}},
        "old.wigle.csv": {"wardrift": {"state": uploads.DONE}}}
    snapshot, unsaved = ledger.status_entries([name])
    entry = snapshot[name, "wardrift"]
    assert not unsaved and all(key[0] == name for key in snapshot)
    assert "counts" not in entry
    assert set(entry["manual"]) == {"failures", "polls"}
    entry["manual"]["failures"] = 3
    assert ledger.entry(name, "wardrift")["manual"]["failures"] == 0
    with ledger.lock:
        assert ledger.status_entries([name], wait=False) is None


def test_deferred_refresh_keeps_the_existing_poll_interval(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    initial = app.upload_status()
    calls = []
    monkeypatch.setattr(app.uploader, "poll_status", lambda: calls.append(True))
    app.stale()
    for _ in range(10):
        assert app.upload_status() is initial
    assert calls == [True]


def test_explicit_upload_uses_fresh_files_even_when_display_poll_is_deferred(tmp_path, monkeypatch):
    app = make_app(tmp_path, keys=KEYS)
    assert app.upload_status()["files"] == 0
    make_log(app.logs_dir)
    monkeypatch.setattr(app.uploader, "poll_status", lambda: None)
    queued = []
    monkeypatch.setattr(app.uploader, "send_again", lambda name: queued.append(name) or 1)
    app.upload_now()
    assert queued == [None]
    assert app._upload["files"] == 1


def test_injected_uploader_without_poll_api_remains_supported(tmp_path):
    app = make_app(tmp_path)
    results = iter(({"sequence": 1}, {"sequence": 2}))
    app.uploader = SimpleNamespace(status=lambda: next(results))
    assert app.upload_status() == {"sequence": 1}
    app.stale()
    assert app.upload_status() == {"sequence": 2}
