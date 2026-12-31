"""Bounded scan balancing from fresh steady execution receipts."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from quartermaster.radio import channel_priority, shared_scan
from quartermaster.radio.wifi import ScanUnavailable
from tests.test_scan_observer import scanner
from tests.test_shared_scan import Harness, INTERNAL, Nodes, assert_partition, radio

FREQUENCIES = ([2412 + 5 * i for i in range(11)] + [5180 + 20 * i for i in range(28)] +
               [5955 + 20 * i for i in range(59)])
# Acceptance kernel means divided by share sizes; a model, not an RF benchmark.
BIASED = {"wlan1": .075, "wlan2": .054}
STEADY = {"wlan1": .05573984396926161, "wlan2": .05388818453541261}

@pytest.fixture
def make():
    items = []
    def create(adapters=None, **options):
        options.setdefault("cfg", {"wifi_channel_priority": "auto"})
        item = Harness([radio(1, FREQUENCIES), radio(2, FREQUENCIES)] if adapters is None else adapters, **options)
        items.append(item)
        return item
    yield create
    for item in items:
        item.finish()

def cycle(test, costs=STEADY, *, step=2., complete=True):
    if test.subject.nodes is not None:
        for row in test.subject.nodes.rows.values():
            row["status_at"] = test.now
    for source in test.sources():
        try:
            result = source["scan_plan"].prepare(source, test.halt) if "scan_plan" in source else source
        except shared_scan._Transition:
            continue
        if result.get("scan_policy") == "selected-bands" and complete:
            elapsed = len(result["scan_freqs"]) * costs[source["interface"]]
            source["scan_observer"](dict(result, scan_execution_seconds=elapsed), "completed", elapsed + 20.)
    test.subject._tick()
    test.now += step

def settle(test, costs=BIASED):
    for _ in range(30):
        cycle(test, costs)
        if test.subject.state == "active":
            return
    raise AssertionError(test.subject.status)

def run_for(test, seconds, costs=STEADY):
    end = test.now + seconds
    while test.now < end:
        cycle(test, costs)

def sizes(test):
    return {m.original["interface"]: len(m.current) for m in test.subject.members.values()}

def test_execution_receipt_excludes_preparation_and_cannot_leak_on_failure():
    now, seen = [10.], []
    class Plan:
        fail = False
        def failed(self, source, error):
            pass
        def prepare(self, source, halt):
            now[0] += 20.
            if self.fail:
                raise ScanUnavailable("preparation failed")
            return dict(source)
    plan = Plan()
    original = dict(interface="wlan1", shared_scan=True, scan_plan=plan, scan_execution_seconds=999.,
                    scan_observer=lambda *args: seen.append(args))
    subject = scanner(original, lambda: now[0])
    def scan():
        now[0] += 2.
        subject._scan_outcome = "completed"
        return []
    subject._scan = scan
    subject.scan()
    observed, outcome, duration = seen.pop()
    assert outcome == "completed" and duration == 22.
    assert observed["scan_execution_seconds"] == 2.
    assert original["scan_execution_seconds"] == 999.
    plan.fail = True
    with pytest.raises(ScanUnavailable):
        subject.scan()
    assert "scan_execution_seconds" not in seen.pop()[0]

def test_preparatory_sweeps_use_execution_cost_without_steady_samples(make):
    test = make()
    settle(test)
    for member in test.subject.members.values():
        assert member.cost_ms == pytest.approx(BIASED[member.original["interface"]] * 1000)
        assert not member.cost_samples

@pytest.mark.parametrize("mode", ["popular", "coordinated"])
def test_visit_policy_and_internal_radio_survive_balance(make, mode):
    test = make([INTERNAL, radio(1, FREQUENCIES), radio(2, FREQUENCIES)], cfg={"wifi_channel_priority": mode})
    profile = channel_priority.Profile(((5180, 40), (5955, 30)), 1000., 1000.)
    test.subject.history = SimpleNamespace(snapshot=lambda: profile, close=lambda: None)
    test.subject.wall_clock = lambda: 1000.
    settle(test)
    proxies = {key: m.plan.proxy for key, m in test.subject.members.items()}
    popular = test.subject.popular
    run_for(test, 240)
    assert sizes(test) == {"wlan1": 48, "wlan2": 50}
    assert test.subject.balance_attempts == 1
    assert_partition(test.subject, FREQUENCIES)
    assert all(m.plan.proxy is proxies[key] and m.plan.proxy.calls == ["open"]
               for key, m in test.subject.members.items())
    assert test.adapters[0] == INTERNAL and test.subject.popular == popular
    assert test.subject.visit_mode == mode

def test_first_proposal_waits_for_separate_hysteresis_check(make):
    test = make()
    settle(test)
    run_for(test, 120)
    assert test.subject.balance_candidate and not test.subject.balance_attempts
    run_for(test, 26)
    assert not test.subject.balance_attempts
    run_for(test, 6)
    assert test.subject.balance_attempts == 1

def test_pinned_proposal_expands_existing_coverage_before_reduction(make):
    test = make()
    settle(test)
    run_for(test, 146)
    test.now = test.subject.balance_next_check
    test.subject._maybe_balance_locked({})
    proposal = dict(test.subject.balance_plan[1].assignments)
    assert all(set(m.current) == set(FREQUENCIES) for m in test.subject.members.values())
    for member in test.subject.members.values():
        member.cost_ms = 50000. if member.original["interface"] == "wlan1" else .1
    cycle(test, complete=False)
    assert test.subject.phase == "expanding"
    assert all(set(m.current) == set(FREQUENCIES) for m in test.subject.members.values())
    assert {key: m.desired for key, m in test.subject.members.items()} == proposal
    settle(test, STEADY)
    assert {key: m.current for key, m in test.subject.members.items()} == proposal
    assert_partition(test.subject, FREQUENCIES)

def test_synthetic_41_57_model_preserves_coverage_and_stops_after_one_handoff(make):
    test = make()
    settle(test)
    assert sizes(test) == {"wlan1": 41, "wlan2": 57}
    run_for(test, 116)
    assert test.subject.balance_attempts == 0
    run_for(test, 100)
    assert sizes(test) == {"wlan1": 48, "wlan2": 50}
    assert test.subject.balance_attempts == 1
    assert_partition(test.subject, FREQUENCIES)
    run_for(test, 600)
    assert test.subject.balance_attempts == 1

@pytest.mark.parametrize("case", ["noisy", "slow-payback", "balanced"])
def test_no_handoff_without_stable_material_amortized_benefit(make, case):
    test = make()
    settle(test, STEADY if case == "balanced" else BIASED)
    for index in range(250):
        costs = STEADY
        if case == "noisy":
            costs = {"wlan1": .035 if index % 2 else .095, "wlan2": .054}
        elif case == "slow-payback":
            costs = {"wlan1": .6, "wlan2": .6}
        cycle(test, costs)
    assert test.subject.balance_attempts == 0
    assert all(len(m.cost_samples) <= shared_scan.BALANCE_SAMPLES for m in test.subject.members.values())

@pytest.mark.parametrize("value", [None, True, -1., 0., "2", float("nan"), float("inf"), 1000.])
def test_invalid_execution_duration_cannot_learn(make, value):
    test = make()
    settle(test)
    source = test.sources()[0]
    prepared = source["scan_plan"].prepare(source, test.halt)
    source["scan_observer"](dict(prepared, scan_execution_seconds=value), "completed", 2.)
    assert not test.subject.members[source["radio_id"]].cost_samples

def test_only_matching_once_completed_full_receipts_learn(make):
    test = make()
    settle(test)
    source = test.sources()[0]
    prepared = dict(source["scan_plan"].prepare(source, test.halt), scan_execution_seconds=2.)
    member = test.subject.members[source["radio_id"]]
    for receipt in [dict(prepared, shared_generation=99), dict(prepared, shared_revision=99),
                    dict(prepared, scan_freqs=prepared["scan_freqs"][:-1])]:
        source["scan_observer"](receipt, "completed", 22.)
        assert not member.cost_samples
    source["scan_observer"](prepared, "completed", 22.)
    source["scan_observer"](prepared, "completed", 22.)
    assert len(member.cost_samples) == 1

def test_request_started_before_active_phase_cannot_become_steady_evidence(make):
    test = make()
    settle(test)
    source = test.sources()[0]
    member = test.subject.members[source["radio_id"]]
    test.subject.state, test.subject.phase = "pending", "settling"
    requested, kind, token = test.subject._request_locked(member)
    test.subject.state, test.subject.phase = "active", "shared"
    prepared = dict(source, scan_policy="selected-bands", scan_freqs=requested,
        shared_generation=test.subject.generation, shared_revision=member.revision,
        shared_request=token, shared_request_kind=kind, shared_assigned_freqs=member.current,
        scan_result_bands=member.fingerprint[4], scan_execution_seconds=2.)
    source["scan_observer"](prepared, "completed", 2.)
    assert member.receipt and not member.cost_samples

def test_priority_subset_cannot_change_steady_cost_samples(make):
    test = make(cfg={"wifi_channel_priority": "popular"})
    profile = channel_priority.Profile(((5180, 40), (5955, 30)), 1000., 1000.)
    test.subject.history = SimpleNamespace(snapshot=lambda: profile, close=lambda: None)
    test.subject.wall_clock = lambda: 1000.
    settle(test)
    for _ in range(12):
        for source in test.sources():
            prepared = source["scan_plan"].prepare(source, test.halt)
            member = test.subject.members[source["radio_id"]]
            before, cost = member.cost_samples, member.cost_ms
            source["scan_observer"](dict(prepared, scan_execution_seconds=2.), "completed", 2.)
            if prepared["shared_request_kind"] == "priority":
                assert member.cost_samples == before and member.cost_ms == cost
                return
        test.now += 2.
    raise AssertionError("Expected a priority request in Popular mode")

@pytest.mark.parametrize("change", ["topology", "incarnation", "capability", "saved-bands", "failure", "stop"])
def test_context_changes_clear_proposal_and_cost_evidence(make, change):
    test = make()
    settle(test)
    run_for(test, 120)
    assert test.subject.balance_candidate
    if change == "topology":
        test.adapters.append(radio(3, FREQUENCIES))
    elif change == "incarnation":
        test.adapters[0]["ifindex"] += 100
    elif change == "capability":
        test.adapters[0]["freqs"].pop()
    elif change == "saved-bands":
        test.adapters[0]["scan_selection"] = ["5", "6"]
    elif change == "failure":
        source = test.sources()[0]
        prepared = source["scan_plan"].prepare(source, test.halt)
        source["scan_observer"](prepared, "aborted", 1.)
    else:
        test.subject.close()
    test.sources()
    assert not test.subject.balance_candidate and not test.subject.balance_attempts
    assert all(not m.cost_samples for m in test.subject.members.values())

@pytest.mark.parametrize("state", ["suspected", "queued", "recovering", "verifying", "failed", "unsupported"])
def test_stall_recovery_does_not_trigger_optimization(make, state):
    test = make()
    settle(test)
    member = next(iter(test.subject.members.values()))
    test.subject.stalls[member.identity] = shared_scan._Stall(shared_scan._incarnation(member.fingerprint), state=state)
    run_for(test, 500)
    assert not test.subject.balance_attempts

def test_idle_usb_has_no_cost_probe_or_optional_handoff(make):
    test = make([radio(1, [2412]), radio(2, [2412])])
    settle(test)
    proxies = [m.plan.proxy for m in test.subject.members.values()]
    run_for(test, 500)
    assert not test.subject.balance_attempts
    assert sum(bool(m.current) for m in test.subject.members.values()) == 1
    assert all(proxy.calls == ["open"] for proxy in proxies)

def test_stale_or_insufficient_cost_evidence_discards_proposal(make):
    test = make()
    settle(test)
    run_for(test, 120)
    member = next(iter(test.subject.members.values()))
    member.cost_samples = member.cost_samples[-7:]
    test.subject.balance_next_check = 0.
    test.subject._maybe_balance_locked({})
    assert not test.subject.balance_candidate
    run_for(test, 40)
    member.cost_samples = tuple((test.now - 181., cost) for _, cost in member.cost_samples)
    test.subject.balance_next_check = 0.
    test.subject._maybe_balance_locked({})
    assert not test.subject.balance_candidate and not test.subject.balance_attempts

def test_minimum_interval_and_per_recording_handoff_budget(make):
    test = make()
    settle(test)
    run_for(test, 160)
    first = test.subject.balance_last
    assert test.subject.balance_attempts == 1
    drift = {"wlan1": .12, "wlan2": .03}
    while test.now < first + shared_scan.BALANCE_INTERVAL:
        cycle(test, drift)
    assert test.subject.balance_attempts == 1
    run_for(test, 60, drift)
    assert test.subject.balance_attempts == 2
    test.subject.balance_attempts = shared_scan.BALANCE_LIMIT
    run_for(test, 400, {"wlan1": .03, "wlan2": .12})
    assert test.subject.balance_attempts == shared_scan.BALANCE_LIMIT

def test_manual_usb_scope_and_24ghz_node_remain_constrained(make):
    nodes = Nodes()
    nodes.rows["node-1"].update(legal_frequencies=(2412, 2437, 2462), frequencies=(2412, 2437, 2462))
    first = dict(radio(1, FREQUENCIES), scan_selection=["5", "6"], scan_selection_mode="5+6")
    original = deepcopy([INTERNAL, first, radio(2, FREQUENCIES)])
    test = make(original, nodes=nodes, owner=object())
    nodes.clock = lambda: test.now
    settle(test)
    run_for(test, 220)
    assert test.subject.balance_attempts == 1
    assert_partition(test.subject, FREQUENCIES)
    assert all(f >= 4900 for f in test.subject.members[first["radio_id"]].current)
    assert set(test.subject.node_targets["node-1"]) <= {2412, 2437, 2462}
    assert test.adapters == original and test.subject.fixed == ()

@pytest.mark.parametrize("setting", ["deep_scan", "direct_scan"])
def test_incompatible_scan_modes_remain_independent(make, setting):
    test = make(cfg={"wifi_channel_priority": "auto", setting: True})
    assert test.sources() == test.adapters
    assert not test.subject.members and not test.subject.balance_attempts

def test_popularity_is_captured_once_and_stale_plan_cannot_cross_context(make, monkeypatch):
    test = make()
    settle(test)
    run_for(test, 118)
    calls, popular = [], [(5180,)]
    def snapshot():
        calls.append(popular[0])
        return SimpleNamespace(preferred=lambda *args: popular[0])
    test.subject.history = SimpleNamespace(snapshot=snapshot, close=lambda: None)
    test.subject.balance_next_check = 0.
    test.now = test.subject.balance_stable_since + 120.
    test.subject._maybe_balance_locked({})
    assert len(calls) == 1 and test.subject.balance_candidate[0][-1] == (5180,)
    test.now += 30.
    for member in test.subject.members.values():
        member.receipt = (*member.receipt[:3], test.now)
        member.cost_samples = tuple((test.now, cost) for _, cost in member.cost_samples)
    test.subject._maybe_balance_locked({})
    assert len(calls) == 2 and test.subject.balance_plan
    popular[0] = (5955,)
    allocations, original = [], shared_scan.work_plan.allocate
    def allocate(*args, **kwargs):
        allocations.append(kwargs["popular"])
        return original(*args, **kwargs)
    monkeypatch.setattr(shared_scan.work_plan, "allocate", allocate)
    test.subject._layout_locked()
    assert len(calls) == 3 and allocations == [(5955,)]
    assert test.subject.popular == (5955,) and test.subject.balance_plan is None
