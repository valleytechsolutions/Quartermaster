"""A long monitor-only drive must not retain every classified frame forever."""

from quartermaster.alerts import drive_watch, recon
from tests.test_drive_watch import watch, wifi


def test_thirty_thousand_monitor_observations_are_all_considered_with_bounded_cache(tmp_path, monkeypatch):
    subject = watch(tmp_path)
    counts = {"classified": 0, "considered": 0}

    def classify(address, *args, **kwargs):
        counts["classified"] += 1
        return {"address": address, "category": None}

    def consider(*args, **kwargs):
        counts["considered"] += 1

    monkeypatch.setattr(recon, "classify_wifi", classify)
    monkeypatch.setattr(subject, "_consider", consider)
    for number in range(30_000):
        address = "02:00:00:%02X:%02X:%02X" % (number >> 16, number >> 8 & 255, number & 255)
        subject._process(("frame", {"address": address, "frame": b"synthetic", "frequency": 5180}))
        assert len(subject._cache) <= drive_watch.CLASSIFICATION_CACHE_LIMIT
    assert counts == {"classified": 30_000, "considered": 30_000}
    subject.stop()


def test_hot_classification_survives_eviction_and_all_input_types_share_one_bound(tmp_path, monkeypatch):
    subject = watch(tmp_path)
    monkeypatch.setattr(drive_watch, "CLASSIFICATION_CACHE_LIMIT", 3)
    calls = []
    considered = []

    def classify(address, *args, **kwargs):
        calls.append(address)
        return {"address": address, "category": None}

    monkeypatch.setattr(recon, "classify_wifi", classify)
    monkeypatch.setattr(recon, "classify_ble", classify)
    monkeypatch.setattr(subject, "_consider", lambda *args, **kwargs: considered.append(args))
    hot = ("wifi", wifi("02:00:00:00:00:01", "hot"))
    old = ("wifi", wifi("02:00:00:00:00:02", "old"))
    ble = ("ble", {"address": "02:00:00:00:00:03", "address_type": 1, "raw_ad": b"synthetic"})
    frame = ("frame", {"address": "02:00:00:00:00:04", "frame": b"synthetic"})
    for item in (hot, old, ble, hot, frame, hot):
        subject._process(item)
    assert len(subject._cache) == 3
    assert calls.count(hot[1]["bssid"]) == 1
    assert len(calls) == 4 and len(considered) == 6
    subject._process(old)
    assert calls.count(old[1]["bssid"]) == 2
    assert len(subject._cache) == 3 and len(considered) == 7
    subject.stop()
