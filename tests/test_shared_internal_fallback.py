"""Internal connection preservation and receipt-gated application scan fallback."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from quartermaster.radio import channel_priority, shared_scan, wifi
from tests import test_shared_scan as helpers
from tests.test_shared_scan import FREQUENCIES, INTERNAL, Nodes, Proxy, assert_partition, radio

make = helpers.make


def internal_request(test, source=None):
    source = source or test.sources()[0]
    return source["scan_plan"].prepare(source, test.halt)


@pytest.mark.parametrize("radios", [[], [radio(1, FREQUENCIES[:9])], [radio(1), radio(2)],
    [radio(1, FREQUENCIES[:9]), radio(2)],
    [dict(radio(1), scan_selection=["5", "6"])],
    [radio(1, [2412, 5180, 5955])]])
def test_internal_app_fallback_respects_complete_capability_and_saved_limits(make, radios):
    original = deepcopy([INTERNAL] + radios)
    test = make(original)
    before = internal_request(test)
    assert "scan_freqs" not in before and "scan_plan" not in before
    test.settle()
    controllable = {f for row in radios for f in row["freqs"]
                    if shared_scan.frequency_band(f) in row.get("scan_selection", row["bands"])}
    covered = set(INTERNAL["freqs"]).issubset(controllable)
    prepared = internal_request(test)
    assert (prepared.get("scan_policy") == "shared-idle") is covered
    assert test.subject.status["internal_scan_paused_count"] == int(covered)
    assert test.subject.status["internal_scan_fallback_count"] == int(not covered)
    assert test.subject.status["internal_background_uncontrolled"] is True
    assert test.subject.status["fixed_participant_count"] == int(not covered)
    assert_partition(test.subject, set(INTERNAL["freqs"]) | controllable)
    if not covered:
        # The ordinary fallback cannot select only missing channels. Its whole
        # band stays together, avoiding a permanent partial USB overlap.
        assert not any(set(INTERNAL["freqs"]) & set(m.current) for m in test.subject.members.values())
    assert test.adapters == original
    assert not any(p.iface == INTERNAL["interface"] for p in Proxy.instances)


def test_both_identical_triband_usb_radios_contribute_disjoint_low_and_high_shares(make):
    test = make([INTERNAL, radio(1), radio(2)])
    test.settle()
    assert_partition(test.subject, FREQUENCIES)
    assert all({shared_scan.frequency_band(f) for f in m.current} == {"2.4", "5", "6"}
               for m in test.subject.members.values())
    assert internal_request(test)["scan_policy"] == "shared-idle"


@pytest.mark.parametrize("failure", ["unplug", "stale", "proxy", "failed", "topology", "retired"])
def test_internal_resumes_at_next_boundary_when_confirmed_replacement_is_lost(make, failure):
    test = make([INTERNAL, radio(1)])
    test.settle()
    pinned = test.sources()[0]
    assert internal_request(test, pinned)["scan_policy"] == "shared-idle"
    member = next(iter(test.subject.members.values()))
    if failure == "unplug":
        test.adapters.pop()
        test.sources()
    elif failure == "stale":
        test.now += shared_scan.FRESH_SECONDS
    elif failure == "proxy":
        member.plan.proxy.state = "pending"
    elif failure == "failed":
        member.plan.failed(member.original, OSError("synthetic scan failure"))
    elif failure == "topology":
        test.subject._request_topology_locked()
    else:
        test.subject._retire_locked("synthetic retirement")
    request = internal_request(test, pinned)
    assert "scan_freqs" not in request and "scan_plan" not in request
    assert request["connected"] and request["default_route"]
    assert not test.subject.status["internal_scan_paused_count"]


def test_unplug_and_return_restores_then_pauses_internal_only_after_full_receipt(make):
    test = make([INTERNAL, radio(1)])
    test.settle()
    test.adapters.pop()
    test.settle()
    assert "scan_freqs" not in internal_request(test)
    assert test.subject.fixed
    test.adapters.append(radio(1))
    test.cycle(accept=False)
    assert "scan_freqs" not in internal_request(test)
    test.settle()
    assert internal_request(test)["scan_policy"] == "shared-idle"
    assert_partition(test.subject, FREQUENCIES)


def test_old_internal_plan_cannot_suppress_a_reused_interface(make):
    test = make([INTERNAL, radio(1)])
    test.settle()
    old = test.sources()[0]
    test.adapters = [radio(1)]
    test.sources()
    test.adapters.insert(0, deepcopy(INTERNAL))
    test.settle()
    assert "scan_freqs" not in internal_request(test, old)
    assert internal_request(test)["scan_policy"] == "shared-idle"


def test_old_internal_failure_cannot_clear_replacement_receipt(make):
    test = make([INTERNAL])
    test.settle()
    old = test.sources()[0]
    test.adapters.clear()
    test.sources()
    test.adapters.append(deepcopy(INTERNAL))
    test.settle()
    receipts = dict(test.subject.internal_receipts)
    old["scan_plan"].failed(old, OSError("late failure"))
    assert test.subject.internal_receipts == receipts


def test_stop_during_internal_prepare_cannot_start_an_ordinary_request(make):
    stopped = []
    test = make([INTERNAL], stopping=lambda: bool(stopped))
    source = test.sources()[0]
    test.subject._tick = lambda: stopped.append(True)
    with pytest.raises(shared_scan._Transition, match="stopping"):
        internal_request(test, source)


def test_native_node_full_receipts_can_cover_internal_but_expiry_restores_fallback(make):
    nodes = Nodes()
    nodes.rows["node-1"].update(legal_frequencies=tuple(INTERNAL["freqs"]), frequencies=tuple(INTERNAL["freqs"]))
    test = make([INTERNAL], nodes=nodes, owner=object())
    nodes.clock = lambda: test.now
    test.settle()
    assert internal_request(test)["scan_policy"] == "shared-idle"
    assert_partition(test.subject, INTERNAL["freqs"])
    test.now += 10.
    assert "scan_freqs" not in internal_request(test)


def test_popular_usb_ownership_includes_low_band_with_internal_and_node(make, tmp_path):
    nodes = Nodes()
    nodes.rows["node-1"].update(legal_frequencies=tuple(FREQUENCIES[:9]), frequencies=tuple(FREQUENCIES[:9]))
    popular = (2412, 2437, 2462, 5180, 5200, 5220)
    profile = channel_priority.Profile(tuple((f, 1) for f in popular), 1000., 1000.)
    history = SimpleNamespace(start=lambda: None, snapshot=lambda: profile, close=lambda: None)
    test = make([INTERNAL, radio(1), radio(2)], nodes=nodes, owner=object(), logs=tmp_path,
                history_factory=lambda *a, **kw: history, wall_clock=lambda: 1000.)
    nodes.clock = lambda: test.now
    test.settle()
    assert_partition(test.subject, FREQUENCIES)
    assert set(popular).isdisjoint(test.subject.node_targets["node-1"])
    assert set(popular) <= {f for m in test.subject.members.values() for f in m.current}
    assert internal_request(test)["scan_policy"] == "shared-idle"


def test_paused_internal_scanner_sends_no_nm_trigger_and_resumes_real_scan_on_loss(make):
    test = make([INTERNAL, radio(1)])
    test.settle()
    source = test.sources()[0]
    scanned = []
    scanner = wifi.AdapterScanner(source, clock=lambda: test.now,
        requester=SimpleNamespace(close=lambda: None),
        health_reader=lambda *args: {"rfkill": "", "admin_up": True})
    def scan():
        scanned.append(True)
        scanner._scan_outcome = "completed"
        return []
    scanner._scan = scan
    try:
        assert scanner.scan() == []
        assert scanned == [] and scanner.last_scan_outcome == "unverified"
        assert scanner.active_policy == "shared-idle" and scanner.sweeps == 0
        test.adapters.pop()
        test.sources()
        scanner.scan()
        assert scanned == [True] and scanner.active_policy == "auto"
    finally:
        scanner.close()
