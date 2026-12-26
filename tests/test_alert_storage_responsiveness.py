import json
import threading

from quartermaster.alerts import drive_watch
from tests.test_drive_watch import watch


def test_slow_alert_sync_does_not_block_live_display_state(tmp_path, monkeypatch):
    alerts = watch(tmp_path)
    entered, release, displayed = threading.Event(), threading.Event(), threading.Event()
    sync = drive_watch.wigle.fsync

    def slow_sync(fd):
        entered.set()
        assert release.wait(5)
        return sync(fd)

    monkeypatch.setattr(drive_watch.wigle, "fsync", slow_sync)
    writer = threading.Thread(target=alerts._write_record, args=({"event": "accepted"},))

    def read_display():
        alerts.status()
        alerts.banner()
        alerts.alert_list()
        alerts.summary()
        displayed.set()

    viewer = threading.Thread(target=read_display)
    try:
        writer.start()
        assert entered.wait(2)
        viewer.start()
        assert displayed.wait(1), "Disk sync held the display-state lock"
        assert writer.is_alive(), "The display test must run while storage is blocked"
    finally:
        release.set()
        writer.join(3)
        if viewer.ident is not None:
            viewer.join(3)
        alerts.stop()
    assert not writer.is_alive() and not viewer.is_alive()
    assert [json.loads(line) for line in alerts.log_path.read_text().splitlines()] == [{"event": "accepted"}]


def test_discard_still_fences_a_slow_accepted_write(tmp_path, monkeypatch):
    alerts = watch(tmp_path)
    entered, release, discarded = threading.Event(), threading.Event(), threading.Event()

    def slow_sync(fd):
        entered.set()
        assert release.wait(5)

    monkeypatch.setattr(drive_watch.wigle, "fsync", slow_sync)
    writer = threading.Thread(target=alerts._write_record, args=({"event": "accepted"},))

    def discard():
        assert alerts.discard()
        discarded.set()

    remover = threading.Thread(target=discard)
    try:
        writer.start()
        assert entered.wait(2)
        remover.start()
        assert alerts._discarded.wait(2)
        assert not discarded.is_set()
    finally:
        release.set()
        writer.join(3)
        if remover.ident is not None:
            remover.join(3)
        alerts.stop()
    assert discarded.is_set()
    alerts._write_record({"event": "late"})
    assert not alerts.log_path.exists()
