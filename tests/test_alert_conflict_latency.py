"""Dense compound alerts must not repeatedly search the same accepted sweep."""

from quartermaster.alerts import drive_watch
from tests.test_drive_watch import watch, wifi


class CountedNetworks(list):
    visits = 0

    def __iter__(self):
        for item in super().__iter__():
            self.visits += 1
            yield item


def test_many_conflict_records_preserve_results_with_one_rssi_pass(tmp_path, monkeypatch):
    watcher = watch(tmp_path)
    networks = CountedNetworks(wifi("10:00:00:%02X:%02X:01" % (i >> 8, i & 255),
                                   "shared", rssi=-30 - i % 60) for i in range(1024))
    conflicts = [("shared", row["bssid"], "20:00:00:00:00:01") for row in networks]
    records = []
    monkeypatch.setattr(watcher, "_incident", lambda *args, **kwargs: records.append((args, kwargs)))
    monkeypatch.setattr(watcher._conflicts, "observe", lambda payload, now: conflicts)

    # Use the unchanged single-incident path as the semantic baseline.
    for ssid, opened, other in conflicts:
        watcher._conflict(ssid, opened, other, networks)
    expected = records[:]
    assert networks.visits > 500_000

    networks.visits = 0
    records.clear()
    watcher._process(("sweep", networks))
    assert records == expected
    assert networks.visits == len(networks)


def test_duplicate_and_absent_rssi_keep_first_observation_semantics():
    opened = "10:00:00:00:00:01"
    absent = "10:00:00:00:00:02"
    first = wifi(opened.lower(), "shared")
    first.pop("rssi")
    networks = [first, wifi(opened, "shared", rssi=-20)]
    found = [("shared", opened, "20:00:00:00:00:01"),
             ("shared", opened, "20:00:00:00:00:02"),
             ("shared", absent, "20:00:00:00:00:03")]
    assert drive_watch._conflict_rssis(found, networks) == {opened: None, absent: None}


def test_rssi_lookup_does_not_retain_other_sweep_observations():
    opened = "10:00:00:00:00:01"
    networks = CountedNetworks([wifi(opened, "shared", rssi=-42),
                                wifi("30:00:00:00:00:01", "unrelated", rssi=-15)])
    found = [("shared", opened, "20:00:00:00:00:01")] * 100
    assert drive_watch._conflict_rssis(found, networks) == {opened: -42}
    assert networks.visits == 1


def test_no_conflicts_do_not_make_an_additional_payload_pass(tmp_path, monkeypatch):
    watcher = watch(tmp_path)
    monkeypatch.setattr(watcher._conflicts, "observe", lambda payload, now: [])
    networks = CountedNetworks([wifi("10:00:00:00:00:01", "ordinary")])
    watcher._process(("sweep", networks))
    assert networks.visits == 0


def test_dense_detector_keeps_admission_and_position_metadata(tmp_path, monkeypatch):
    watcher = watch(tmp_path)
    nets = [wifi("10:00:00:00:00:%02X" % i, "shared", rssi=-60 + i, security="OPEN")
            for i in range(16)]
    nets += [wifi("20:00:00:00:00:%02X" % i, "shared", rssi=-70 + i, security="WPA2")
             for i in range(16)]
    nets[0]["position_unknown"] = True
    watcher._conflicts.observe(nets, 0)
    watcher._conflicts.observe(nets, 0.5)
    # On the third pass the first half's protected peers have not reached three
    # hits yet. A fourth pass exercises every accepted incident without changing
    # the detector's existing confirmation requirement or peer ordering.
    watcher._conflicts.observe(nets, 1)
    expected = watcher._conflicts.observe(nets, 1.5)
    assert len(expected) == len(nets)
    assert {opened for _, opened, _ in expected} == {net["bssid"] for net in nets[:16]}
    assert {other for _, _, other in expected} == {net["bssid"] for net in nets[16:]}
    records = []
    monkeypatch.setattr(watcher, "_incident", lambda *args, **kwargs: records.append((args, kwargs)))
    for ssid, opened, other in expected:
        watcher._conflict(ssid, opened, other, nets)
    baseline = records[:]
    records.clear()
    monkeypatch.setattr(watcher._conflicts, "observe", lambda payload, now: expected)
    watcher._process(("sweep", nets))
    assert records == baseline
    assert any(kwargs["position_unknown"] for _, kwargs in records)
