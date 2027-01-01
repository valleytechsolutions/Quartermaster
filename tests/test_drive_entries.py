"""One long drive is one entry in Logs, although its files stay in parts."""

import shutil

import pytest

from quartermaster.logbook import drives
from quartermaster.online import uploads
from quartermaster.system import performance
from quartermaster.ui import screens
from tests.test_report_screen import read_report
from tests.test_ui import KEYS, NOW, make_app, press, screen_text


def saved_drive(app, tmp_path, parts=3, seconds=61.234567, stamp="20260102-0304%02d"):
    """A finished drive in parts, made from a real saved log, with the report the engine writes beside each part."""
    # Only the first part of a drive has a summary, and a folder is listed in no fixed order.
    source = next(path for path in sorted((tmp_path / "logs").glob("*.wigle.csv"))
                  if path.with_name(path.name.replace(".wigle.", ".summary.")).exists())
    paths = [source.with_name("quartermaster_%s.wigle.csv" % (stamp % number)) for number in range(parts)]
    drive = performance.DrivePerformance()
    found = dict(drive.snapshot(), complete=True, seconds=seconds, save_seconds=2.5, rows=900, parts=parts)
    for path in paths:
        shutil.copy(source, path)
        performance.write(performance.path_for(path), found)
    shutil.copy(source.with_name(source.name.replace(".wigle.", ".summary.")),
                paths[0].with_name(paths[0].name.replace(".wigle.", ".summary.")))
    app.stale()
    return paths


@pytest.fixture
def app(tmp_path):
    app = make_app(tmp_path, keys=KEYS, auto_upload=False)
    press(app, "W", "ESC", "SPACE", "ENTER", "ESC")
    return app


def the_drive(app):
    return next(entry for entry in app.log_files(refresh=True) if entry.get("parts"))


def test_the_parts_of_a_drive_are_one_entry_and_other_drives_stay_apart(app, tmp_path):
    paths = saved_drive(app, tmp_path)
    other = saved_drive(app, tmp_path, seconds=61.234568, stamp="20260103-0304%02d")
    files = app.log_files(refresh=True)
    assert len(files) == 3 and [drives.names(entry) for entry in files if entry.get("parts")] == \
        [tuple(path.name for path in drive) for drive in (other, paths)]
    entry = the_drive(app)
    assert entry["path"] == entry["parts"][0]["path"] and entry["size"] == sum(p["size"] for p in entry["parts"])


@pytest.mark.parametrize("change", ("missing", "incomplete", "too-few", "different"))
def test_files_without_proof_of_one_drive_are_not_joined(app, tmp_path, change):
    paths = saved_drive(app, tmp_path, parts=2)
    reports = [performance.path_for(path) for path in paths]
    if change == "missing":
        reports[1].unlink()
    elif change == "different":
        reports[1].write_bytes(reports[1].read_bytes().replace(b"61.234567", b"61.234568"))
    else:
        old, new = (b'"complete": true', b'"complete": false') if change == "incomplete" else (b'"parts": 2', b'"parts": 1')
        for report in reports:
            assert old in report.read_bytes()
            report.write_bytes(report.read_bytes().replace(old, new))
    assert len(app.log_files(refresh=True)) == 3 and not any(e.get("parts") for e in app.log_files())


def test_delete_names_the_drive_and_removes_only_its_own_files(app, tmp_path):
    paths = saved_drive(app, tmp_path)
    other = saved_drive(app, tmp_path, seconds=99.5, stamp="20260103-0304%02d")
    kept = {path: path.read_bytes() for path in (tmp_path / "logs").iterdir()
            if not path.name.startswith("quartermaster_20260102")}
    entry = next(e for e in app.log_files(refresh=True) if e["path"] == paths[0])
    app.push(screens.LogDetail(entry))
    press(app, "D")
    assert isinstance(app.screen, screens.Confirm) and "3 × .wigle.csv" in app.screen.detail
    assert all(path.exists() for path in paths)
    press(app, "RIGHT", "ENTER")
    assert app.toast_text == "Log deleted" and all(path.exists() for path in other)
    assert {path: path.read_bytes() for path in (tmp_path / "logs").iterdir()} == kept


def test_a_part_that_cannot_be_deleted_leaves_the_rest_listed(app, tmp_path, monkeypatch):
    paths = saved_drive(app, tmp_path)
    real = type(paths[0]).unlink
    monkeypatch.setattr(type(paths[0]), "unlink", lambda self, *a, **k: (_ for _ in ()).throw(OSError("busy"))
                        if self == paths[1] else real(self, *a, **k))
    app.push(screens.Logs())
    app.push(screens.LogDetail(the_drive(app)))
    app.delete_log(app.screen.entry)
    assert app.toast_text == "The log could not be deleted" and isinstance(app.screen, screens.Logs)
    assert drives.names(the_drive(app)) == (paths[0].name, paths[1].name)


def test_upload_queues_every_part_of_that_drive_and_nothing_else(app, tmp_path):
    paths = saved_drive(app, tmp_path)
    app.push(screens.LogDetail(the_drive(app)))
    press(app, "U")
    assert app.toast_text == "Queued: 9 uploads" and app.uploader.run_pass(pending_only=True) is False
    assert sorted(app.sent) == sorted((site, path.name) for site in uploads.SERVICES for path in paths)
    assert set(screens.drive_marks(app, the_drive(app)).values()) == {"done"}
    app.uploader.ledger.record(paths[1].name, "wigle", uploads.Outcome(uploads.REJECTED, "Too large"), NOW)
    assert screens.drive_marks(app, the_drive(app))["wigle"] == "rejected"
    rows = [tuple(row[:2]) for row in app.screen.rows(app)]
    assert ("WiGLE", "1 of 3 · Refused") in rows and ("", "Too large") in rows and ("WDGWars", "3 of 3 · Sent") in rows
    sent = len(app.sent)
    press(app, "U")
    app.uploader.run_pass(pending_only=True)
    assert app.sent[sent:] == [("wigle", paths[1].name)]


def test_the_page_and_report_cover_the_whole_drive(app, tmp_path, drawn):
    saved_drive(app, tmp_path)
    app.push(screens.LogDetail(the_drive(app)))
    screen = app.screen
    screen.rows(app)
    screen.worker.join(5)
    app.step(0)
    rows = [tuple(row[:2]) for row in screen.rows(app)]
    assert ("File", "3 × .wigle.csv") in rows and ("Rows", "1,236") in rows and ("Devices", "412") in rows
    assert "3 × .wigle.csv" in screen_text(app, drawn)
    press(app, "R")
    found = read_report(app).report
    assert found["rows"] == 1236 and found["wifi"] == 412, "a network in several parts is counted once"
