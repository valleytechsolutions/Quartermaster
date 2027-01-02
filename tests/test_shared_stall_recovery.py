"""A link recovery is bounded intent; only a new full sweep permits rejoin."""
from copy import deepcopy
import socket
import threading

import pytest

from quartermaster.radio import helper_client, managed_scan, shared_scan
from tests.test_managed_scan import setup as managed_setup
from tests.test_shared_scan import FREQUENCIES, INTERNAL, Harness, Proxy, radio
from tests.test_shared_ordinary_fallback import finish_cleanup


class RecoveringProxy(Proxy):
    instances = []
    result = "recovered"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.last_failure = {}

    def recover_link(self):
        assert self.state == "ready"
        assert self.calls == ["open"]
        self.calls.append("recover")
        return {"state": self.result}


@pytest.fixture
def make():
    items = []
    RecoveringProxy.instances.clear()
    RecoveringProxy.result = "recovered"

    def create(adapters=None, **options):
        test = Harness(adapters or [radio(1)], cfg={"wifi_channel_priority": "auto"}, **options)
        test.subject.proxy_class = RecoveringProxy
        items.append(test)
        return test

    yield create
    for test in items:
        test.finish()


def request(test, number=1):
    source = next(source for source in test.sources() if source["interface"] == "wlan%d" % number)
    return source, source["scan_plan"].prepare(source, test.halt)


def fail(test, *, outcome="aborted", failure=None, number=1):
    source, prepared = request(test, number)
    plan = source["scan_plan"]
    if failure is not None:
        plan.proxy.last_failure = failure
        # A real helper failure closes the worker before the failed hook runs.
        plan.proxy.state = "fallback"
        plan.failed(prepared, helper_client.HelperError("controlled failure"))
        outcome = "error"
    source["scan_observer"](prepared, outcome, .2)
    finish_cleanup(test)
    return source, prepared


def retry(test, seconds=None):
    identity = radio(1)["radio_id"]
    test.now += seconds if seconds is not None else shared_scan.RETRY_SECONDS * test.subject.physical_failures[identity] + .01


def queue(test):
    fail(test)
    retry(test)
    fail(test)
    retry(test)


def late_attempt_without_reset(test):
    """A radio past its quick retries rests, then gets one ordinary full sweep."""
    resets = len([proxy for proxy in RecoveringProxy.instances if "recover" in proxy.calls])
    identity = radio(1)["radio_id"]
    due = test.subject.late_retries[identity]
    assert due - test.now >= shared_scan.LATE_RETRY_SECONDS - 1
    test.now = due - .01
    assert "scan_plan" not in test.sources()[0]
    for test.now in range(int(due) + 1, int(due) + 400, 5):
        source = test.sources()[0]
        if "scan_plan" in source:
            break
    prepared = source["scan_plan"].prepare(source, test.halt)
    assert prepared["scan_freqs"] == FREQUENCIES
    assert len([proxy for proxy in RecoveringProxy.instances if "recover" in proxy.calls]) == resets


def recovered(test):
    source, prepared = request(test)
    record = test.subject.stalls[radio(1)["radio_id"]]
    assert record.state == "verifying" and record.attempts >= 1
    return source, prepared, record


def test_two_actual_failures_recover_only_new_lease_and_require_full_sweep(make):
    test = make([INTERNAL, radio(1), radio(2)])
    test.settle()
    fail(test)
    retry(test)
    assert all("recover" not in proxy.calls for proxy in RecoveringProxy.instances)
    fail(test)
    retry(test)
    source, prepared, record = recovered(test)
    member = test.subject.members[radio(1)["radio_id"]]
    sibling = test.subject.members[radio(2)["radio_id"]]
    assert prepared["scan_freqs"] == FREQUENCIES
    assert not member.ready and member.receipt is None
    assert record.failures == 2
    assert set(sibling.current) == set(FREQUENCIES)
    assert test.subject.status["usb_stall_recovery"][0]["state"] == "verifying"
    source["scan_observer"](dict(prepared, scan_freqs=[2412]), "completed", .1)
    source["scan_observer"](dict(prepared, shared_request=prepared["shared_request"] - 1), "completed", .1)
    assert record.failures == 2 and record.state == "verifying" and not member.ready
    source["scan_observer"](prepared, "completed", 4.65)
    assert member.ready and record.state == "verified" and record.failures == 0
    assert record.attempts == 1 and record.last_attempt == test.now
    test.settle()
    assert set(member.current).isdisjoint(sibling.current)
    assert set(member.current) | set(sibling.current) == set(FREQUENCIES)
    assert not any(proxy.iface == "wlan0" for proxy in RecoveringProxy.instances)
    assert test.adapters[0] == INTERNAL


@pytest.mark.parametrize("category", ["timeout", "busy", "buffers", "aborted"])
def test_owned_scan_error_categories_count_after_worker_closes_and_only_once(make, category):
    test = make()
    first, prepared = fail(test, failure={"phase": "scan", "category": category})
    record = test.subject.stalls[radio(1)["radio_id"]]
    assert record.failures == 1
    first["scan_observer"](prepared, "aborted", .2)
    assert record.failures == 1
    retry(test)
    fail(test, failure={"phase": "scan", "category": category})
    retry(test)
    _, _, record = recovered(test)
    assert record.failures == 2 and record.attempts == 1


@pytest.mark.parametrize("phase", ["scan-trigger", "scan-completion", "scan-results"])
def test_stage_specific_timeouts_keep_existing_recovery_budget(make, phase):
    test = make()
    fail(test, failure={"phase": phase, "category": "timeout"})
    record = test.subject.stalls[radio(1)["radio_id"]]
    assert record.failures == 1 and record.last_failure_phase == phase
    assert test.subject.status["usb_stall_recovery"][0]["last_failure_phase"] == phase
    retry(test)
    fail(test, failure={"phase": phase, "category": "timeout"})
    retry(test)
    _, _, record = recovered(test)
    assert record.failures == 2 and record.attempts == 1


def test_real_proxy_worker_aborts_twice_then_recovers_and_verifies_new_scan(make):
    test = make()
    workers, helpers = [], []

    class SocketProxy(managed_scan.Proxy):
        def _start(proxy):
            lease, system, _, helper, _ = managed_setup()
            system.ident[2] = proxy.expected_ifindex
            helper.features = {managed_scan.FEATURE, managed_scan.SELECTED_FEATURE,
                               managed_scan.RECOVERY_FEATURE}
            request_helper = helper.request

            def helper_request(command, **args):
                result = request_helper(command, **args)
                return {"state": "recovered", "settled": True} if command == "exclusive_recover" else result

            helper.request = helper_request
            if len(helpers) < 2:
                helper.fail["exclusive_scan"] = helper_client.HelperError("scan aborted")
            helpers.append(helper)
            parent, child = socket.socketpair()
            parent.settimeout(2)
            proxy.sock = parent

            def serve():
                try:
                    managed_scan.serve(child, lease)
                finally:
                    child.close()

            worker = threading.Thread(target=serve)
            workers.append(worker)
            worker.start()

    test.subject.proxy_class = SocketProxy
    try:
        for attempt in (1, 2):
            source, prepared = request(test)
            proxy = source["scan_plan"].proxy
            with pytest.raises(helper_client.HelperError, match="scan; aborted") as failure:
                proxy.request("scan", iface="wlan1", freqs=prepared["scan_freqs"])
            assert proxy.state == "fallback"
            assert proxy.last_failure == {"phase": "scan", "category": "aborted"}
            source["scan_plan"].failed(prepared, failure.value)
            source["scan_observer"](prepared, "error", .2)
            finish_cleanup(test)
            assert test.subject.stalls[radio(1)["radio_id"]].failures == attempt
            retry(test)
        source, prepared, record = recovered(test)
        assert len(helpers) == 3
        assert [name for helper in helpers for name, _ in helper.calls].count("exclusive_recover") == 1
        assert record.failures == 2
        assert source["scan_plan"].proxy.request("scan", iface="wlan1", freqs=prepared["scan_freqs"])["settled"]
        source["scan_observer"](prepared, "completed", 4.65)
        assert record.state == "verified" and record.failures == 0 and record.attempts == 1
    finally:
        test.finish()
        for worker in workers:
            worker.join(2)
            assert not worker.is_alive()


@pytest.mark.parametrize("outcome", ["error", "polled", "unverified", "cancelled"])
def test_partial_or_generic_outcomes_do_not_authorize_link_recovery(make, outcome):
    test = make()
    for _ in range(3):
        fail(test, outcome=outcome)
        retry(test)
    assert not test.subject.stalls
    assert "scan_plan" not in test.sources()[0]
    assert all("recover" not in proxy.calls for proxy in RecoveringProxy.instances)


@pytest.mark.parametrize("phase,category", [("preflight", "timeout"), ("ownership", "busy"),
    ("scan", "permission"), ("scan", "identity"), ("scan", "connection"), ("scan", "guard"),
    ("transport", "timeout"), ("restore", "buffers"), ("scan", "helper"), ("scan", "io")])
def test_acquisition_identity_permissions_and_other_errors_never_authorize_reset(make, phase, category):
    test = make()
    for _ in range(3):
        fail(test, failure={"phase": phase, "category": category})
        retry(test)
    assert not test.subject.stalls
    assert "scan_plan" not in test.sources()[0]


def test_verified_full_scan_breaks_failure_streak_without_consuming_reset(make):
    test = make()
    fail(test)
    retry(test)
    source, prepared = request(test)
    source["scan_observer"](prepared, "completed", 1.)
    record = test.subject.stalls[radio(1)["radio_id"]]
    assert record.failures == record.attempts == 0
    fail(test)
    assert record.failures == 1 and record.state == "suspected"
    assert all("recover" not in proxy.calls for proxy in RecoveringProxy.instances)


def test_recovery_cooldown_and_per_recording_budget_preserve_ordinary_fallback(make):
    test = make()
    queue(test)
    _, _, record = recovered(test)
    first_at = record.last_attempt
    fail(test, outcome="deadline")
    retry(test)
    assert record.failures == 3 and record.state == "queued"
    assert test.now - first_at < shared_scan.STALL_RECOVERY_SECONDS
    assert "scan_plan" not in test.sources()[0]
    assert len([proxy for proxy in RecoveringProxy.instances if "recover" in proxy.calls]) == 1
    test.now = first_at + shared_scan.STALL_RECOVERY_SECONDS
    _, _, record = recovered(test)
    assert record.attempts == 2
    fail(test)
    late_attempt_without_reset(test)
    assert record.state == "exhausted" and record.attempts == 2


def test_unsupported_recovery_keeps_existing_scan_and_fallback_path(make):
    test = make()
    RecoveringProxy.result = "unsupported"
    queue(test)
    source, prepared = request(test)
    assert prepared["scan_freqs"] == FREQUENCIES
    record = test.subject.stalls[radio(1)["radio_id"]]
    assert record.state == "unsupported" and record.attempts == 1
    source["scan_observer"](prepared, "aborted", .2)
    finish_cleanup(test)
    late_attempt_without_reset(test)
    assert record.state == "unsupported" and record.attempts == 1


@pytest.mark.parametrize("reply", [None, {}, {"state": "failed"}, RuntimeError("transport lost")])
def test_failed_or_uncertain_recovery_consumes_attempt_and_never_loops(make, monkeypatch, reply):
    test = make()
    queue(test)

    def recover(proxy):
        proxy.calls.append("recover")
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(RecoveringProxy, "recover_link", recover)
    source = test.sources()[0]
    with pytest.raises(Exception) as failure:
        source["scan_plan"].prepare(source, test.halt)
    # Radio.scan reports its original adapter when prepare fails before scan.
    source["scan_plan"].failed(source, failure.value)
    source["scan_observer"](source, "error", .1)
    finish_cleanup(test)
    record = test.subject.stalls[radio(1)["radio_id"]]
    assert record.state == "failed" and record.attempts == 1 and record.failures == 2
    late_attempt_without_reset(test)
    assert record.state == "failed" and record.attempts == 1


def test_recovery_waits_for_previous_worker_to_confirm_restoration(make):
    test = make()
    fail(test)
    retry(test)
    source, prepared = request(test)
    old_proxy = source["scan_plan"].proxy
    old_proxy.recovery_ok = False
    source["scan_observer"](prepared, "aborted", .2)
    retry(test, 20)
    assert test.subject.stalls[radio(1)["radio_id"]].state == "queued"
    assert test.sources()[0]["scan_plan"] is test.subject.paused
    assert all("recover" not in proxy.calls for proxy in RecoveringProxy.instances)
    old_proxy.recovery_ok = True
    finish_cleanup(test)
    finish_cleanup(test)
    recovered(test)


@pytest.mark.parametrize("change", ["replug", "replace", "connected", "default_route", "missing"])
def test_inventory_change_cannot_carry_queued_reset_to_new_or_connected_link(make, change):
    test = make()
    queue(test)
    record = test.subject.stalls[radio(1)["radio_id"]]
    original = deepcopy(test.adapters)
    if change == "replug":
        test.adapters[0]["ifindex"] += 100
    elif change == "replace":
        test.adapters[0] = dict(radio(2), interface="wlan1", phy="phy1")
    elif change == "missing":
        test.adapters.clear()
    else:
        test.adapters[0][change] = True
    test.sources()
    assert record.state == "interrupted" and record.attempts == 0
    test.adapters = original
    test.cycle()
    assert record.attempts == 0
    assert all("recover" not in proxy.calls for proxy in RecoveringProxy.instances)


def test_hotplug_keeps_attempt_budget_and_cooldown(make):
    test = make()
    queue(test)
    source, prepared, record = recovered(test)
    source["scan_observer"](prepared, "completed", 1.)
    last_attempt = record.last_attempt
    test.adapters.clear()
    test.sources()
    assert record.state == "interrupted"
    finish_cleanup(test)
    test.adapters = [dict(radio(1), ifindex=100)]
    test.sources()
    fail(test)
    retry(test)
    fail(test)
    retry(test)
    assert record.attempts == 1 and record.last_attempt == last_attempt
    assert record.state == "queued"
    test.cycle(accept=False)
    assert record.attempts == 1
    test.now = last_attempt + shared_scan.STALL_RECOVERY_SECONDS
    recovered(test)
    assert record.attempts == 2


def test_stopping_cannot_schedule_or_send_recovery(make):
    stopping = [False]
    test = make(stopping=lambda: stopping[0])
    queue(test)
    stopping[0] = True
    test.halt.set()
    test.sources()
    test.subject._tick()
    assert all("recover" not in proxy.calls for proxy in RecoveringProxy.instances)
    assert test.subject.stalls[radio(1)["radio_id"]].attempts == 0


def test_stop_after_safe_acquisition_still_prevents_recovery(make, monkeypatch):
    test = make()
    queue(test)
    original_open = RecoveringProxy.open

    def opened(proxy, **kwargs):
        original_open(proxy, **kwargs)
        test.halt.set()

    monkeypatch.setattr(RecoveringProxy, "open", opened)
    with pytest.raises(shared_scan.managed_scan.Pending):
        request(test)
    assert test.subject.stalls[radio(1)["radio_id"]].attempts == 0
    assert all("recover" not in proxy.calls for proxy in RecoveringProxy.instances)


@pytest.mark.parametrize("reply", ["recovered", "unsupported", "error"])
@pytest.mark.parametrize("change", ["missing", "replug", "replace", "connected", "default_route", "stop", "close", "retire"])
def test_inflight_recovery_cannot_publish_after_owner_changes(make, monkeypatch, change, reply):
    stopping = [False]
    test = make(stopping=lambda: stopping[0])
    queue(test)
    source = test.sources()[0]
    plan = source["scan_plan"]
    record = test.subject.stalls[radio(1)["radio_id"]]
    entered, release = threading.Event(), threading.Event()
    outcomes = []

    def delayed(proxy):
        proxy.calls.append("recover")
        entered.set()
        assert release.wait(3), "test did not release the recovery reply"
        if reply == "error":
            raise helper_client.HelperError("controlled delayed recovery failure")
        return {"state": reply}

    def prepare():
        try:
            outcomes.append(plan.prepare(source, test.halt))
        except Exception as exc:
            outcomes.append(exc)

    monkeypatch.setattr(RecoveringProxy, "recover_link", delayed)
    worker = threading.Thread(target=prepare)
    worker.start()
    try:
        assert entered.wait(3)
        assert record.state == "recovering" and record.attempts == 1
        attempt_time = record.last_attempt
        if change == "missing":
            test.adapters.clear()
        elif change == "replug":
            test.adapters[0]["ifindex"] += 100
        elif change == "replace":
            test.adapters[0] = dict(radio(2), interface="wlan1", phy="phy1")
        elif change == "stop":
            stopping[0] = True
            test.halt.set()
        elif change == "close":
            test.subject.close()
        elif change == "retire":
            with test.subject.lock:
                test.subject._retire_locked("Controlled channel sharing stop")
        else:
            test.adapters[0][change] = True
        test.sources()
        release.set()
        worker.join(3)
        assert not worker.is_alive()
        assert record.state == "interrupted"
        assert record.attempts == 1 and record.last_attempt == attempt_time and record.failures == 2
        assert len(outcomes) == 1 and isinstance(outcomes[0], shared_scan._Transition)
        plan.failed(source, outcomes[0])
        assert record.failures == 2
        assert [p for p in RecoveringProxy.instances if "recover" in p.calls] == [plan.proxy]
    finally:
        release.set()
        worker.join(3)
        test.finish()
    assert "close" in plan.proxy.calls


@pytest.mark.parametrize("reply", ["recovered", "unsupported", "error"])
def test_delayed_recovery_keeps_current_owner_and_full_sweep_verification(make, monkeypatch, reply):
    test = make()
    queue(test)
    source = test.sources()[0]
    plan = source["scan_plan"]
    entered, release = threading.Event(), threading.Event()
    outcomes = []

    def delayed(proxy):
        proxy.calls.append("recover")
        entered.set()
        assert release.wait(3)
        if reply == "error":
            raise helper_client.HelperError("controlled delayed recovery failure")
        return {"state": reply}

    def prepare():
        try:
            outcomes.append(plan.prepare(source, test.halt))
        except Exception as exc:
            outcomes.append(exc)

    monkeypatch.setattr(RecoveringProxy, "recover_link", delayed)
    worker = threading.Thread(target=prepare)
    worker.start()
    try:
        assert entered.wait(3)
        # Inventory refresh is allowed while the same owner waits for its reply.
        assert test.sources()[0]["scan_plan"] is plan
        release.set()
        worker.join(3)
        assert not worker.is_alive() and len(outcomes) == 1
        record = test.subject.stalls[radio(1)["radio_id"]]
        assert record.attempts == 1 and record.failures == 2
        assert record.state == {"recovered": "verifying", "unsupported": "unsupported", "error": "failed"}[reply]
        if reply == "error":
            assert isinstance(outcomes[0], helper_client.HelperError)
            assert not isinstance(outcomes[0], shared_scan._Transition)
        else:
            assert outcomes[0]["scan_freqs"] == FREQUENCIES
            assert not plan.member.ready
            source["scan_observer"](outcomes[0], "completed", 1.)
            assert plan.member.ready and record.failures == 0
            assert record.state == ("verified" if reply == "recovered" else "unsupported")
        assert plan.proxy.calls == ["open", "recover"]
    finally:
        release.set()
        worker.join(3)
        test.finish()


@pytest.mark.parametrize("cfg", [{"deep_scan": True}, {"direct_scan": True}])
def test_monitor_and_direct_modes_never_acquire_or_recover(make, cfg):
    test = make()
    test.subject.close()
    test.subject = shared_scan.Shared(cfg, proxy=RecoveringProxy)
    assert test.sources() == test.adapters
    assert not RecoveringProxy.instances and not test.subject.stalls
