"""Large ordinary ESS groups must not spend time looking for absent open/protected peers."""

import pytest

from quartermaster.alerts.drive_watch import SsidConflicts


def network(number, *, name="Synthetic campus", security="WPA2", **fields):
    return dict(bssid="10:%02X:%02X:00:%02X:%02X" % (
        number >> 24 & 255, number >> 16 & 255, number >> 8 & 255, number & 255),
        ssid=name, security=security, **fields)


class NoPeerWalk(set):
    def __iter__(self):
        raise AssertionError("A single-security SSID group needs no peer search")


@pytest.mark.parametrize("security", ("OPEN", "WPA2"))
def test_large_single_security_group_never_walks_peer_members(security):
    conflicts = SsidConflicts()
    batch = [network(index, security=security) for index in range(conflicts.LIMIT)]
    assert conflicts.observe(batch, 0) == []
    assert conflicts.observe(batch, 1) == []
    conflicts.names["Synthetic campus"] = NoPeerWalk(conflicts.names["Synthetic campus"])
    assert conflicts.observe(batch, 2) == []
    assert len(conflicts.aps) == conflicts.LIMIT


def test_mixed_group_keeps_hit_spacing_and_conflict_order():
    conflicts = SsidConflicts()
    protected, opened = network(1), network(1 << 24, security="OPEN")
    batch = [protected, opened]
    expected = (protected["ssid"], opened["bssid"], protected["bssid"])
    assert conflicts.observe(batch, 0) == []
    assert conflicts.observe(batch, 0.1) == []
    assert conflicts.observe(batch, 0.2) == []
    assert conflicts.observe(batch, 0.5) == [expected]
    assert conflicts.observe(batch, 1) == [expected, expected]


def assert_index_matches_live_groups(conflicts):
    expected = {}
    for ap in conflicts.aps.values():
        expected.setdefault(ap["ssid"], 0)
        expected[ap["ssid"]] += int(ap["open"])
    assert conflicts._open_counts == expected
    assert set(conflicts.names) == set(expected)
    assert sum(map(len, conflicts.names.values())) == len(conflicts.aps)


def test_security_change_rename_expiry_and_eviction_keep_index_current():
    conflicts = SsidConflicts()
    conflicts.LIMIT = 3
    protected, opened = network(1), network(1 << 24, security="OPEN")
    batches = [([protected, opened], 0), ([protected, opened], 1), ([protected, opened], 2),
               ([dict(opened, security="WPA3")], 3),
               ([dict(protected, ssid="Renamed", security="OPEN")], 4),
               ([dict(opened, security="OPEN")], 35),
               ([network(2), network(3), network(4)], 36),
               ([protected, opened], 37)]
    for batch, now in batches:
        conflicts.observe(batch, now)
        assert_index_matches_live_groups(conflicts)
        assert len(conflicts.aps) <= conflicts.LIMIT


def test_first_opposite_security_arrival_still_detects_after_three_sightings():
    conflicts = SsidConflicts()
    protected, opened = network(1), network(1 << 24, security="OPEN")
    for now in (0, 1, 2):
        assert conflicts.observe([protected], now) == []
    assert conflicts.observe([opened], 3) == []
    assert conflicts.observe([opened], 4) == []
    assert conflicts.observe([opened], 5) == [(protected["ssid"], opened["bssid"], protected["bssid"])]
    assert_index_matches_live_groups(conflicts)


def test_same_vendor_and_stale_peers_remain_ineligible():
    conflicts = SsidConflicts()
    protected, same_vendor = network(1), network(2, security="OPEN")
    for now in (0, 1, 2, 3):
        assert conflicts.observe([protected, same_vendor], now) == []
    opened = network(1 << 24, security="OPEN", position_unknown=True)
    for now in (20, 21, 22):
        assert conflicts.observe([opened], now) == []
    assert conflicts.aps[opened["bssid"]]["position_unknown"] is True
    expected = (protected["ssid"], opened["bssid"], protected["bssid"])
    assert conflicts.observe([protected], 23) == [expected]
    assert_index_matches_live_groups(conflicts)
