"""Manual destination selection keeps the existing durable upload policy and never sends online."""

from collections import Counter
import copy
import json

import pytest

from quartermaster.logbook import wigle
from quartermaster.online import accounts, uploads
from quartermaster.ui import gfx, screens
from quartermaster.ui.square import SquareUI
from tests.fakes import FIX
from tests.test_core import NOW
from tests.test_ui import make_app, press
from tests.test_upload_manual_batch import KEYS, NAMES, FUTURE, make_uploader, pairs, run_worker


@pytest.mark.parametrize("service", uploads.SERVICES)
def test_selected_platform_drains_only_its_existing_eligible_snapshot(tmp_path, service):
    calls = []
    up = make_uploader(tmp_path, lambda site, path, *a, **kw:
                       calls.append((path.name, site)) or uploads.Outcome(uploads.DONE, "Confirmed"))
    before_keys = up.accounts_path.read_bytes()
    expected = {pair for pair in pairs() if pair[1] == service}
    assert up.send_again(service=service) == len(expected)
    (up.logs_dir / FUTURE).write_bytes(b"later file\n")
    run_worker(up)
    assert set(calls) == expected and len(calls) == len(expected)
    assert all(up.ledger.entry(name, site) == {} for name, site in pairs() - expected)
    assert up.cfg == {"auto_upload": False} and up.accounts_path.read_bytes() == before_keys
    assert all(not up.ledger.entry(FUTURE, site) for site in uploads.SERVICES)


def test_upload_all_after_selected_platform_keeps_confirmed_receipts_and_sends_other_sites(tmp_path):
    calls = Counter()

    def sender(service, path, *args, **kwargs):
        calls[path.name, service] += 1
        return uploads.Outcome(uploads.DONE, "Confirmed", ref="receipt")

    up = make_uploader(tmp_path, sender)
    up.send_again(service="wardrift")
    run_worker(up)
    first = {pair: up.ledger.entry(*pair) for pair in pairs() if pair[1] == "wardrift"}
    assert up.send_again() == len(pairs()) - len(first)
    run_worker(up)
    assert calls == Counter({pair: 1 for pair in pairs()})
    assert {pair: up.ledger.entry(*pair) for pair in first} == first


@pytest.mark.parametrize("service", uploads.SERVICES)
def test_destination_retry_reopens_only_the_named_file_and_site(tmp_path, service):
    calls = []
    up = make_uploader(tmp_path, lambda site, path, *a, **kw:
                       calls.append((path.name, site)) or uploads.Outcome(uploads.DONE))
    for name, site in pairs():
        up.ledger.record(name, site, uploads.Outcome(uploads.REJECTED, "Refused"), up.clock())
    original = copy.deepcopy(up.ledger.data)
    assert up.send_again(NAMES[0], service=service) == 1
    run_worker(up)
    assert calls == [(NAMES[0], service)]
    for name, site in pairs() - {(NAMES[0], service)}:
        assert up.ledger.entry(name, site) == original[name][site]


def test_selected_batch_does_not_clear_review_holds_or_other_service_jobs(tmp_path):
    up = make_uploader(tmp_path, lambda *a, **kw: uploads.Outcome(uploads.DONE))
    up.ledger.data[NAMES[0]] = {
        "wigle": {"state": uploads.REJECTED, "review": True, "detail": "Review first"},
        "wdgwars": {"state": uploads.RETRY, "job": 17, "detail": "Processing"},
        "wardrift": {"state": uploads.REJECTED, "detail": "Refused"}}
    up.ledger._save()
    original = copy.deepcopy(up.ledger.data[NAMES[0]])
    up.send_again(service="wigle")
    assert up.ledger.data[NAMES[0]] == original
    assert all(site == "wigle" for _name, site in up._manual_reset)


def test_missing_selected_key_preserves_its_refused_receipt_and_others(tmp_path):
    up = make_uploader(tmp_path, lambda *a, **kw: pytest.fail("No sender expected"),
                       keys={"wdgwars_key": KEYS["wdgwars_key"]})
    for site in uploads.SERVICES:
        up.ledger.record(NAMES[0], site, uploads.Outcome(uploads.REJECTED, "Refused"), up.clock())
    before = up.ledger.path.read_bytes()
    assert up.send_again(NAMES[0], service="wigle") == 0
    assert up.ledger.path.read_bytes() == before and not up._manual_reset


@pytest.mark.parametrize("service", uploads.SERVICES)
def test_selection_during_inflight_send_does_not_duplicate_the_pair_or_replace_other_work(tmp_path, service):
    calls = Counter()

    def sender(site, path, *args, **kwargs):
        calls[path.name, site] += 1
        if sum(calls.values()) == 1:
            assert up.current == (path.name, site)
            up.send_again(service=service)
            up.send_again(service=service)
        return uploads.Outcome(uploads.DONE, "Confirmed")

    up = make_uploader(tmp_path, sender)
    up.send_again(service="wdgwars")
    run_worker(up)
    expected = {pair for pair in pairs() if pair[1] in ("wdgwars", service)}
    assert calls == Counter({pair: 1 for pair in expected})


@pytest.mark.parametrize("service", uploads.SERVICES)
def test_selected_batch_restart_keeps_its_backoff_and_destination(tmp_path, service):
    calls = Counter()

    def sender(site, path, *args, **kwargs):
        calls[path.name, site] += 1
        return uploads.Outcome(uploads.RETRY if calls[path.name, site] == 1 else uploads.DONE)

    up = make_uploader(tmp_path, sender)
    up.send_again(service=service)
    run_worker(up, passes=1)
    restarted = make_uploader(tmp_path, sender)
    run_worker(restarted)
    expected = {pair for pair in pairs() if pair[1] == service}
    assert set(calls) == expected and set(calls.values()) == {2}
    assert all(restarted.ledger.state(*pair) == uploads.DONE for pair in expected)


def test_unsupported_formats_active_files_and_missing_keys_cannot_be_admitted(tmp_path):
    calls = []
    active = tmp_path / "logs" / NAMES[0]
    up = make_uploader(tmp_path, lambda *a, **kw: calls.append(a), active=lambda: active)
    for suffix in ("summary.csv", "nofix.csv", "track.csv", "frames.csv"):
        (up.logs_dir / ("quartermaster_20261220-140000." + suffix)).write_bytes(b"local data\n")
    for name in (NAMES[1], NAMES[2]):
        assert up.send_again(name, service="wigle") == 0
    assert up.send_again(NAMES[0], service="wigle") == 0
    accounts.save({"wigle_name": KEYS["wigle_name"], "wigle_token": KEYS["wigle_token"]}, up.accounts_path)
    assert up.send_again(service="wdgwars") == 0
    assert up.send_again(service="wigle") == 1
    assert up._manual_reset == {(NAMES[3], "wigle")} and calls == []


@pytest.mark.parametrize("operation", ["reopen", "kick", "send_again"])
def test_invalid_destination_refused_before_receipts_or_queue_change(tmp_path, operation):
    up = make_uploader(tmp_path, lambda *a, **kw: pytest.fail("No sender expected"))
    up.ledger.record(NAMES[0], "wigle", uploads.Outcome(uploads.REJECTED), up.clock())
    before = up.ledger.path.read_bytes()
    target = up.ledger if operation == "reopen" else up
    with pytest.raises(ValueError, match="Unknown upload service"):
        getattr(target, operation)(service="not-a-site")
    assert up.ledger.path.read_bytes() == before and not up._manual_reset


def saved_wifi(app, stamp="120000"):
    path = app.logs_dir / ("quartermaster_20261220-" + stamp + ".wigle.csv")
    writer = wigle.WigleWriter(path)
    writer.write("WIFI", {"mac": "02:00:00:00:00:01", "name": "Synthetic"}, -60, FIX, NOW)
    writer.close()
    app.stale()
    return path


@pytest.mark.parametrize("service", uploads.SERVICES)
@pytest.mark.parametrize("kind", ["all", "wifi", "detail"])
def test_logs_picker_scope_and_selected_platform_reach_existing_queue(tmp_path, service, kind):
    app = make_app(tmp_path, keys=KEYS, auto_upload=False)
    try:
        paths = [saved_wifi(app, stamp) for stamp in ("120000", "130000")]
        screen = screens.Logs("wifi" if kind == "detail" else kind)
        app.push(screen)
        if kind == "detail":
            press(app, "ENTER")
        press(app, "T")
        assert isinstance(app.screen, screens.Picker)
        assert app.screen.title == ("Upload all saved to" if kind == "all" else "Upload this log to")
        assert [item[0] for item in app.screen.options] == list(uploads.SERVICES)
        app.screen.index = uploads.SERVICES.index(service)
        press(app, "ENTER")
        expected = {path.name for path in paths} if kind == "all" else {screen.files(app)[screen.index]["name"]}
        assert app.uploader._manual_reset == {(name, service) for name in expected}
        app.uploader.run_pass(pending_only=True)
        assert set(app.sent) == {(service, name) for name in expected}
        assert app.cfg["auto_upload"] is False
    finally:
        app.shutdown()


@pytest.mark.parametrize("automatic", [False, True])
def test_picker_cancel_has_no_side_effects_and_upload_all_still_works(tmp_path, automatic):
    app = make_app(tmp_path, keys=KEYS, auto_upload=automatic)
    try:
        path = saved_wifi(app)
        app.push(screens.Logs())
        before = json.dumps(app.cfg, sort_keys=True)
        press(app, "T", "ESC")
        assert isinstance(app.screen, screens.Logs) and not app.uploader._manual_reset and not app.sent
        assert not app.uploader.ledger.data
        assert json.dumps(app.cfg, sort_keys=True) == before
        press(app, "U")
        assert app.uploader._manual_reset == {(path.name, site) for site in uploads.SERVICES}
    finally:
        app.shutdown()


def test_aircraft_mesh_and_local_ui_keep_eligibility_and_missing_key_explanation(tmp_path):
    app = make_app(tmp_path, keys={"wigle_name": KEYS["wigle_name"], "wigle_token": KEYS["wigle_token"]}, auto_upload=False)
    try:
        from quartermaster.ui.screens.logs import choose_upload_site
        for suffix in ("aircraft.json.gz", "mesh.json.gz"):
            path = app.logs_dir / ("quartermaster_20261220-120000." + suffix)
            entry = {"path": path, "name": path.name}
            choose_upload_site(app, entry)
            assert [option[0] for option in app.screen.options] == ["wdgwars", "wardrift"]
            assert all(option[2] == "No key saved" for option in app.screen.options)
            press(app, "ENTER")
            assert app.toast_text == "Save the WDGWars key first" and not app.uploader._manual_reset
        path = app.logs_dir / "quartermaster_20261220-120000.nofix.csv"
        current = app.screen
        choose_upload_site(app, {"path": path, "name": path.name})
        assert app.screen is current and app.toast_text == "Local records without GPS are never uploaded"
    finally:
        app.shutdown()


@pytest.mark.parametrize("size", [128, 240])
@pytest.mark.parametrize("view", ["all", "wifi", "detail", "retry"])
def test_diy_actions_offer_platform_picker_without_changing_upload_all(tmp_path, monkeypatch, size, view):
    app = make_app(tmp_path, keys=KEYS, auto_upload=False)
    try:
        saved_wifi(app)
        app.push(screens.Logs())
        if view == "wifi":
            app.screen.kind = "wifi"
        elif view in ("detail", "retry"):
            press(app, "ENTER")
        if view == "retry":
            monkeypatch.setattr(app.uploader, "marks", lambda *args: {"wigle": "rejected", "wdgwars": "pending", "wardrift": "pending"})
        app.square = SquareUI(size)
        label = "Upload all saved" if view == "all" else "Retry this log" if view == "retry" else "Upload this log"
        assert (label, "U") in app.square.options(app)
        assert ("Upload to…", "T") in app.square.options(app)
        press(app, "TAB")
        assert app.square.mode == "actions"
        app.compose().save(tmp_path / ("actions-%d.png" % size))
        press(app, "ESC")
        press(app, "T")
        assert isinstance(app.screen, screens.Picker)
        assert app.compose().size == (size, size)
        app.compose().save(tmp_path / ("picker-%d.png" % size))
    finally:
        app.shutdown()


@pytest.mark.parametrize("view", ["all", "wifi", "detail", "retry"])
def test_cardputer_upload_choice_hint_is_visible_and_inside_footer(tmp_path, monkeypatch, view):
    app = make_app(tmp_path, keys=KEYS, auto_upload=False)
    seen = []
    original = gfx.Canvas.keycap

    def keycap(canvas, x, y, key, label):
        width = original(canvas, x, y, key, label)
        seen.append((key, str(label), x, x + width - 8))
        return width

    try:
        saved_wifi(app)
        app.push(screens.Logs())
        if view == "wifi":
            app.screen.kind = "wifi"
        elif view in ("detail", "retry"):
            press(app, "ENTER")
        if view == "retry":
            monkeypatch.setattr(app.uploader, "marks", lambda *args: {"wigle": "rejected", "wdgwars": "pending", "wardrift": "pending"})
        expected = app.screen.hints(app)
        with monkeypatch.context() as patched:
            patched.setattr(gfx.Canvas, "keycap", keycap)
            image = app.compose()
        image.save(tmp_path / (view + "-320.png"))
        (tmp_path / "footer.json").write_text(json.dumps(seen))
        choice = next(row for row in seen if row[0] == "T")
        assert choice[1] == "To…"
        assert [(key, label) for key, label, _, _ in seen] == expected
        assert expected[-1] == ("Esc", "Back")
        assert all(left <= gfx.W - 36 and right <= gfx.W - 4 for _, _, left, right in seen)
    finally:
        app.shutdown()
