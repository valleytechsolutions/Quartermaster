"""Wardrift capture counts prove delivery independently of reward credit."""
import gzip
import json
import time

import pytest

from quartermaster.aircraft import adsb
from quartermaster.online import uploads
from tests.test_uploads import KEYS, make_aircraft


def receipt(count, credited=0):
    return {"accepted": True, "duplicate": False, "item_count": 0,
            "capture": {"aircraft_count": count}, "adsb_count": credited}


@pytest.mark.parametrize("credited", [0, 1, 2])
def test_capture_receipt_confirms_delivery_not_rewards(tmp_path, monkeypatch, credited):
    path = make_aircraft(tmp_path, time.time(), count=2)
    before = path.read_bytes()
    answer = receipt(2, credited)
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, json.dumps(answer).encode()))
    result = uploads.upload("wardrift", path, KEYS)
    direct = uploads._wardrift_receipt(answer, "aircraft", 2)
    assert result.state == direct.state == uploads.DONE
    assert result.detail == direct.detail == "Wardrift accepted upload; 2 aircraft parsed; %d credited" % credited
    assert path.read_bytes() == before


@pytest.mark.parametrize("changes,state", [
    ({"accepted": False}, uploads.REJECTED),
    ({"accepted": "true"}, uploads.REJECTED),
    ({"accepted": 1}, uploads.REJECTED),
    ({"ok": False}, uploads.REJECTED),
    ({"success": False}, uploads.REJECTED),
    ({"error": "invalid capture"}, uploads.REJECTED),
    ({"capture": None}, uploads.RETRY),
    ({"capture": []}, uploads.RETRY),
    ({"capture": {}}, uploads.RETRY),
    ({"capture": {"aircraft_count": None}}, uploads.RETRY),
    ({"capture": {"aircraft_count": True}}, uploads.RETRY),
    ({"capture": {"aircraft_count": "2"}}, uploads.RETRY),
    ({"capture": {"aircraft_count": -1}}, uploads.RETRY),
    ({"capture": {"aircraft_count": 0}}, uploads.REJECTED),
    ({"capture": {"aircraft_count": 1}}, uploads.REJECTED),
    ({"capture": {"aircraft_count": 3}}, uploads.REJECTED),
    ({"item_count": None}, uploads.RETRY),
    ({"item_count": True}, uploads.RETRY),
    ({"item_count": -1}, uploads.RETRY),
    ({"adsb_count": None}, uploads.RETRY),
    ({"adsb_count": True}, uploads.RETRY),
    ({"adsb_count": -1}, uploads.RETRY),
    ({"adsb_count": 3}, uploads.RETRY),
])
def test_invalid_capture_does_not_settle(tmp_path, monkeypatch, changes, state):
    path = make_aircraft(tmp_path, time.time(), count=2)
    before = path.read_bytes()
    answer = dict(receipt(2), **changes)
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, json.dumps(answer).encode()))
    result = uploads.upload("wardrift", path, KEYS)
    assert result.state == state and result.sent == 0
    assert path.read_bytes() == before


def test_absent_reward_count_stays_unknown(tmp_path, monkeypatch):
    path = make_aircraft(tmp_path, time.time(), count=2)
    answer = receipt(2)
    del answer["adsb_count"]
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: (200, json.dumps(answer).encode()))
    result = uploads.upload("wardrift", path, KEYS)
    assert result.state == uploads.DONE
    assert result.detail == "Wardrift accepted upload; 2 aircraft parsed; credit count unavailable"


@pytest.mark.parametrize("duplicate_first", [False, True])
def test_capture_resume_retains_totals_without_resending(tmp_path, monkeypatch, duplicate_first):
    path = make_aircraft(tmp_path, time.time(), count=5)
    before = path.read_bytes()
    monkeypatch.setattr(adsb, "WARDRIFT_BATCH", 2)
    ledger = uploads.Ledger(tmp_path / "uploads.json")
    calls = []

    def request(method, url, headers, parts, **kwargs):
        records = json.loads(gzip.decompress(parts[0]))["aircraft"]
        calls.append([item["hex"] for item in records])
        if len(calls) == 2:
            return 200, b"{}"
        answer = {"duplicate": True} if duplicate_first and len(calls) == 1 else receipt(len(records))
        return 200, json.dumps(answer).encode()

    def progress(outcome):
        return ledger.record(path.name, "wardrift", outcome, time.time())

    monkeypatch.setattr(uploads, "_request", request)
    result = uploads.upload("wardrift", path, KEYS, progress=progress)
    assert result.state == uploads.RETRY and result.sent == 1
    saved = uploads.Ledger(ledger.path).entry(path.name, "wardrift")
    assert saved["counts"]["accepted"] == (0 if duplicate_first else 2)
    assert saved["counts"]["credited"] == 0
    assert saved["counts"].get("capture_parts", 0) == int(not duplicate_first)
    result = uploads.upload("wardrift", path, KEYS, sent=saved["sent"], counts=saved["counts"], progress=progress)
    assert result.state == uploads.DONE
    assert result.detail == "Wardrift accepted upload; %d aircraft parsed; 0 credited" % (3 if duplicate_first else 5)
    assert len(calls) == 4 and calls[1] == calls[2] and calls.count(calls[0]) == 1
    assert path.read_bytes() == before


def test_durable_final_capture_checkpoint_needs_no_second_upload(tmp_path, monkeypatch):
    path = make_aircraft(tmp_path, time.time(), count=5)
    monkeypatch.setattr(adsb, "WARDRIFT_BATCH", 2)
    ledger = uploads.Ledger(tmp_path / "uploads.json")
    calls = []

    def request(method, url, headers, parts, **kwargs):
        count = len(json.loads(gzip.decompress(parts[0]))["aircraft"])
        calls.append(count)
        return 200, json.dumps(receipt(count)).encode()

    def progress(outcome):
        assert ledger.record(path.name, "wardrift", outcome, time.time())
        return outcome.sent < 3

    monkeypatch.setattr(uploads, "_request", request)
    result = uploads.upload("wardrift", path, KEYS, progress=progress)
    assert result.state == uploads.RETRY and result.sent == 3
    saved = uploads.Ledger(ledger.path).entry(path.name, "wardrift")
    monkeypatch.setattr(uploads, "_request", lambda *a, **k: pytest.fail("confirmed batch resent"))
    result = uploads.upload("wardrift", path, KEYS, sent=saved["sent"], counts=saved["counts"])
    assert result.state == uploads.DONE and result.detail == "Wardrift accepted upload; 5 aircraft parsed; 0 credited"
    assert calls == [2, 2, 1]


@pytest.mark.parametrize("bad", [True, -1, "1", None])
def test_bad_capture_checkpoint_count_is_held_for_review(tmp_path, bad):
    path = tmp_path / "uploads.json"
    path.write_text(json.dumps({"test.aircraft.json.gz": {"wardrift": {
        "state": "retry", "sent": 1, "counts": {"capture_parts": bad}}}}))
    entry = uploads.Ledger(path).entry("test.aircraft.json.gz", "wardrift")
    assert entry.get("review") is True
