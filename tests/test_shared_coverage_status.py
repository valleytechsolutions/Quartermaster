"""Explain independent fallback without changing any controlled channel ownership."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from quartermaster.radio import shared_scan, wifi
from tests import test_shared_scan as helpers


make = helpers.make
LOW = tuple(range(2412, 2463, 5))
HIGH = (5180, 5200, 5220, 5240)
SIX = (5955, 5975, 6115)


def removed_radio(make, *, mode="auto", extra=(), internal=None):
    node = helpers.Nodes()
    node.rows["node-1"].update(legal_frequencies=HIGH, frequencies=HIGH)
    internal = dict(helpers.INTERNAL, freqs=list(LOW)) if internal is None else internal
    test = make([internal, helpers.radio(1, LOW + extra)], nodes=node, owner=object(),
                cfg={"wifi_channel_priority": mode})
    node.clock = lambda: test.now
    test.settle()
    test.adapters = [row for row in test.adapters if row.get("external") is False]
    test.settle()
    assert test.subject.uncovered == tuple(sorted(LOW + extra))
    return test


def internal_request(test):
    return next(row for row in test.sources() if row.get("external") is False)


def classified(test, independent, unserved, *, fresh=1):
    state = test.subject.status
    assert state["uncovered_independent_channels"] == len(independent)
    assert state["uncovered_unserved_channels"] == len(unserved)
    assert state["uncovered_channels"] == len(independent) + len(unserved)
    assert state["internal_scan_fresh_count"] == fresh
    for key, frequencies in (("uncovered_independent_bands", independent),
                             ("uncovered_unserved_bands", unserved)):
        assert state[key] == tuple(b for b in shared_scan.BANDS
            if any(shared_scan.frequency_band(f) == b for f in frequencies))
    assert not test.subject.fixed and state["fixed_participant_count"] == 0
    return state


@pytest.mark.parametrize("mode", ["auto", "popular", "coordinated"])
def test_removed_2_4_radio_is_explained_by_fresh_independent_internal_scan(make, mode):
    test = removed_radio(make, mode=mode)
    saved = deepcopy(test.adapters)
    subject = test.subject
    before = (subject.required, subject.uncovered, deepcopy(subject.target_sources),
              subject.generation, deepcopy(subject.node_targets), subject.ticket)
    state = classified(test, LOW, ())
    assert state["node_participant_count"] == 1 and state["usb_participant_count"] == 0
    assert state["independent_participant_count"] == 1
    assert set(subject.node_targets["node-1"]) == set(HIGH)
    request = internal_request(test)
    assert "scan_freqs" not in request and "scan_plan" not in request
    for _ in range(3):
        classified(test, LOW, ())
    after = (subject.required, subject.uncovered, subject.target_sources,
             subject.generation, subject.node_targets, subject.ticket)
    assert before == after and test.adapters == saved


def test_missing_six_ghz_stays_unserved_with_fresh_internal_2_4(make):
    test = removed_radio(make, extra=SIX)
    classified(test, LOW, SIX)
    assert test.subject.uncovered == tuple(sorted(LOW + SIX))


@pytest.mark.parametrize("age", [shared_scan.FRESH_SECONDS, shared_scan.FRESH_SECONDS + 1])
def test_status_expiry_needs_no_inventory_refresh_or_new_scan(make, age):
    test = removed_radio(make)
    test.now += age
    classified(test, (), LOW, fresh=0)
    assert test.subject.uncovered == LOW


@pytest.mark.parametrize("stamp", [None, True, "100", float("nan"), float("inf"), -1, 101])
def test_invalid_or_future_internal_receipt_cannot_hide_unassigned_work(make, stamp):
    test = removed_radio(make)
    fingerprint = next(iter(test.subject.internal))
    test.subject.internal_receipts[fingerprint] = stamp
    classified(test, (), LOW, fresh=0)


@pytest.mark.parametrize("outcome", ["error", "unverified", "cancelled"])
def test_failed_internal_scan_retracts_classification_and_later_success_restores_it(make, outcome):
    test = removed_radio(make)
    request = internal_request(test)
    generation, target = test.subject.generation, deepcopy(test.subject.target_sources)
    request["scan_observer"](request, outcome, .1)
    classified(test, (), LOW, fresh=0)
    request["scan_observer"](request, "completed", .1)
    classified(test, LOW, ())
    assert test.subject.generation == generation and test.subject.target_sources == target


@pytest.mark.parametrize("block", ["soft", "hard"])
def test_real_scanner_rfkill_failure_retracts_fresh_independent_status(make, block):
    test = removed_radio(make)
    request = internal_request(test)
    scanner = wifi.AdapterScanner(request, clock=lambda: test.now,
        requester=SimpleNamespace(close=lambda: None, wireless_disabled=lambda: False),
        health_reader=lambda *_: {"rfkill": block, "admin_up": True})
    scanner._scan = lambda: pytest.fail("A blocked radio must not request a scan")
    try:
        with pytest.raises(wifi.ScanUnavailable):
            scanner.scan()
        assert scanner.last_scan_outcome == "error"
        classified(test, (), LOW, fresh=0)
    finally:
        scanner.close()


def test_disabled_internal_radio_cannot_reuse_a_recent_completion(make):
    test = removed_radio(make)
    old = internal_request(test)
    test.adapters[0]["disabled"] = True
    disabled = internal_request(test)
    assert "scan_observer" not in disabled and "scan_plan" not in disabled
    classified(test, (), LOW, fresh=0)
    test.adapters[0]["disabled"] = False
    current = internal_request(test)
    old["scan_observer"](old, "completed", .1)
    classified(test, (), LOW, fresh=0)
    current["scan_observer"](current, "completed", .1)
    classified(test, LOW, ())


def test_removed_and_reappeared_internal_radio_requires_new_matching_receipt(make):
    test = removed_radio(make)
    old = internal_request(test)
    saved = deepcopy(test.adapters[0])
    test.adapters.clear()
    test.sources()
    classified(test, (), LOW, fresh=0)
    test.adapters.append(saved)
    current = internal_request(test)
    old["scan_observer"](old, "completed", .1)
    classified(test, (), LOW, fresh=0)
    current["scan_observer"](current, "completed", .1)
    classified(test, LOW, ())


def test_changed_enabled_frequency_scope_requires_fresh_evidence_and_exact_intersection(make):
    test = removed_radio(make)
    old = internal_request(test)
    supported = (LOW[0], LOW[5])
    test.adapters[0]["freqs"] = list(supported)
    current = internal_request(test)
    old["scan_observer"](old, "completed", .1)
    classified(test, (), LOW, fresh=0)
    current["scan_observer"](current, "completed", .1)
    classified(test, supported, tuple(f for f in LOW if f not in supported))


def test_multiple_internal_radios_union_capability_without_counting_a_frequency_twice(make):
    test = removed_radio(make)
    second = dict(test.adapters[0], interface="wlan9", phy="phy9")
    test.adapters.append(second)
    test.cycle()
    classified(test, LOW, (), fresh=2)


def test_reconnected_controlled_radio_reclaims_work_without_independent_ownership(make):
    test = removed_radio(make)
    test.adapters.append(helpers.radio(1, LOW))
    test.settle()
    classified(test, (), ())
    assert set().union(*(set(m.current or ()) for m in test.subject.members.values())) == set(LOW)
    assert not test.subject.uncovered


def test_closed_session_cannot_keep_claiming_recent_internal_activity(make):
    test = removed_radio(make)
    test.subject.close()
    classified(test, (), LOW, fresh=0)
