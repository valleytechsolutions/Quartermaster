"""Internal NetworkManager scans stay independent of controlled channel ownership."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from quartermaster.radio import channel_priority, shared_scan, wifi
from quartermaster.ui import channel_priority as labels
from tests import test_shared_scan as helpers
from tests.test_shared_scan import FREQUENCIES, INTERNAL, Nodes, Proxy, assert_partition, radio

make = helpers.make


def internal_request(test, source=None):
    source = source or next(row for row in test.sources() if row.get("external") is False)
    assert "scan_plan" not in source and "scan_freqs" not in source
    assert source.get("scan_policy") in (None, "", "auto") and not source.get("shared_scan")
    return source


@pytest.mark.parametrize("mode", ["auto", "popular", "coordinated"])
@pytest.mark.parametrize("radios", [[], [radio(1, FREQUENCIES[:3])], [radio(1, FREQUENCIES[:9])],
    [radio(1)], [radio(1), radio(2)], [radio(1, FREQUENCIES[:9]), radio(2)],
    [dict(radio(1), scan_selection=["5", "6"])], [radio(1, [2412, 5180, 5955])]])
def test_internal_scans_continue_without_reserving_any_controlled_channels(make, mode, radios):
    original = deepcopy([INTERNAL] + radios)
    test = make(original, cfg={"wifi_channel_priority": mode})
    internal_request(test)
    test.settle()
    controllable = {f for row in radios for f in row["freqs"]
                    if shared_scan.frequency_band(f) in row.get("scan_selection", row["bands"])}
    request = internal_request(test)
    assert request["connected"] and request["default_route"]
    status = test.subject.status
    assert status["internal_scan_independent_count"] == status["independent_participant_count"] == 1
    assert status["internal_background_uncontrolled"] is True
    assert status["fixed_participant_count"] == 0 and not test.subject.fixed
    assert_partition(test.subject, controllable)
    assert test.subject.required == tuple(sorted(controllable)) and not test.subject.uncovered
    if not radios:
        assert test.subject.phase == "independent"
        assert labels.phase_words(status) == "Independent scanning" and not labels.shared_applied(status)
    else:
        assert labels.phase_words(status) == "Some radios scan independently"
    assert test.adapters == original
    assert not any(p.iface == INTERNAL["interface"] for p in Proxy.instances)


def test_both_identical_triband_usb_radios_contribute_disjoint_low_and_high_shares(make):
    test = make([INTERNAL, radio(1), radio(2)])
    test.settle()
    assert_partition(test.subject, FREQUENCIES)
    assert all({shared_scan.frequency_band(f) for f in m.current} == {"2.4", "5", "6"}
               for m in test.subject.members.values())
    internal_request(test)


def test_internal_only_removal_and_return_never_claims_controlled_coverage(make):
    test = make([INTERNAL])
    test.settle()
    test.adapters.clear()
    assert test.sources() == []
    assert test.subject.state == "pending"
    assert test.subject.status["internal_scan_independent_count"] == 0
    test.adapters.append(deepcopy(INTERNAL))
    test.settle()
    internal_request(test)
    assert test.subject.phase == "independent" and not test.subject.required


@pytest.mark.parametrize("failure", ["unplug", "stale", "proxy", "failed", "topology", "retired"])
def test_controlled_coverage_loss_never_changes_internal_requests(make, failure):
    test = make([INTERNAL, radio(1)])
    test.settle()
    pinned = test.sources()[0]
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
    assert request["connected"] and request["default_route"]
    assert test.subject.status["internal_scan_independent_count"] == 1


def test_unplug_and_return_keeps_internal_scans_and_requalifies_controlled_shares(make):
    test = make([INTERNAL, radio(1)])
    test.settle()
    test.adapters.pop()
    test.settle()
    internal_request(test)
    assert not test.subject.fixed and test.subject.uncovered == tuple(FREQUENCIES)
    test.adapters.append(radio(1))
    test.cycle(accept=False)
    internal_request(test)
    assert test.subject.state != "active"
    test.settle()
    internal_request(test)
    assert_partition(test.subject, FREQUENCIES)


def test_internal_observations_are_not_controlled_coverage_receipts(make):
    test = make([INTERNAL, radio(1)])
    test.settle()
    source = internal_request(test)
    member = next(iter(test.subject.members.values()))
    generation, receipt = test.subject.generation, member.receipt
    for outcome in ("completed", "error", "unverified"):
        source["scan_observer"](source, outcome, .3)
        test.subject._tick()
        assert test.subject.generation == generation and member.receipt == receipt
        assert not test.subject.fixed
        assert_partition(test.subject, FREQUENCIES)


def test_old_internal_source_cannot_control_reappeared_interface(make):
    test = make([INTERNAL, radio(1)])
    test.settle()
    old = test.sources()[0]
    test.adapters = [radio(1)]
    test.sources()
    test.adapters.insert(0, deepcopy(INTERNAL))
    test.settle()
    receipts = dict(test.subject.internal_receipts)
    old["scan_observer"](old, "error", .1)
    assert test.subject.internal_receipts == receipts
    internal_request(test, old)
    internal_request(test)


def test_native_node_receipt_and_expiry_never_pause_internal(make):
    nodes = Nodes()
    nodes.rows["node-1"].update(legal_frequencies=tuple(INTERNAL["freqs"]), frequencies=tuple(INTERNAL["freqs"]))
    test = make([INTERNAL], nodes=nodes, owner=object())
    nodes.clock = lambda: test.now
    test.settle()
    internal_request(test)
    assert_partition(test.subject, INTERNAL["freqs"])
    test.now += 10.
    test.subject._tick()
    internal_request(test)
    assert test.subject.state != "active" or test.subject.uncovered


@pytest.mark.parametrize("usb_bands,node_freqs", [
    (("2.4", "5", "6"), FREQUENCIES[:9]),
    (("5", "6"), FREQUENCIES[:9]),
    (("2.4", "5", "6"), FREQUENCIES[3:9]),
])
def test_two_triband_radios_and_scout_keep_exact_controlled_partition(make, usb_bands, node_freqs):
    nodes = Nodes()
    nodes.rows["node-1"].update(legal_frequencies=tuple(node_freqs), frequencies=tuple(node_freqs))
    radios = [dict(radio(1), scan_selection=list(usb_bands)), dict(radio(2), scan_selection=list(usb_bands))]
    test = make([INTERNAL] + radios, nodes=nodes, owner=object())
    nodes.clock = lambda: test.now
    test.settle()
    allowed = {f for f in FREQUENCIES if shared_scan.frequency_band(f) in usb_bands}
    assert_partition(test.subject, allowed | set(node_freqs))
    internal_request(test)
    assert test.subject.status["node_participant_count"] == 1
    assert all(set(m.current) <= allowed for m in test.subject.members.values())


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
    internal_request(test)


def test_internal_adapter_scanner_uses_ordinary_scan_before_and_after_controlled_loss(make):
    test = make([INTERNAL, radio(1)])
    test.settle()
    scanned = []
    scanner = wifi.AdapterScanner(internal_request(test), clock=lambda: test.now,
        requester=SimpleNamespace(close=lambda: None),
        health_reader=lambda *args: {"rfkill": "", "admin_up": True})
    def scan():
        scanned.append(True)
        scanner._scan_outcome = "completed"
        return []
    scanner._scan = scan
    try:
        assert scanner.scan() == []
        assert scanned == [True] and scanner.last_scan_outcome == "completed"
        assert scanner.active_policy == "auto"
        test.adapters.pop()
        test.sources()
        scanner.scan()
        assert scanned == [True, True] and scanner.active_policy == "auto"
    finally:
        scanner.close()


def test_stopping_ordinary_internal_scanner_prevents_another_request(make):
    test = make([INTERNAL])
    test.settle()
    scanner = wifi.AdapterScanner(internal_request(test), requester=SimpleNamespace(close=lambda: None),
        health_reader=lambda *args: {"rfkill": "", "admin_up": True})
    scanner._scan = lambda: pytest.fail("A stopped internal scanner must not request another scan")
    try:
        scanner.halt.set()
        assert scanner.scan() == [] and scanner.last_scan_outcome == "cancelled"
    finally:
        scanner.close()
