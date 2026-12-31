"""Optional shared ownership failures must not permanently disable ordinary Auto."""
from copy import deepcopy

import pytest

from quartermaster.radio import shared_scan
from quartermaster.radio.wifi import ScanUnavailable
from tests.test_shared_scan import FREQUENCIES, INTERNAL, Harness, radio
from tests.test_usb_autoconnect import setup as connection_guard


@pytest.fixture
def make():
    items = []

    def create(adapters, **options):
        item = Harness(adapters, cfg={"wifi_channel_priority": "auto"}, **options)
        items.append(item)
        return item

    yield create
    for item in items:
        item.finish()


def advance_scanning(test, seconds=600):
    # Keep healthy siblings' actual receipts fresh while ownership waits expire.
    for _ in range(seconds):
        test.cycle()
        test.now += 1


def finish_cleanup(test):
    for member, _ in tuple(test.subject.retiring.values()):
        if member.plan.cleanup:
            member.plan.cleanup.join(2)
    test.subject._tick()


def exhaust_ready_member(test, source, *, cleanup=True):
    member = test.subject.members[source["radio_id"]]
    prepared = source["scan_plan"].prepare(source, test.halt)
    test.subject.physical_failures[member.identity] = shared_scan.MAX_PHYSICAL_FAILURES - 1
    member.plan.proxy.recovery_ok = cleanup
    source["scan_observer"](prepared, "error", .1)
    finish_cleanup(test)
    return member


@pytest.mark.parametrize("frequencies,usb_id,driver", [
    ([2412, 2437, 2462], "1111:0001", "driver_24"),
    ([2412, 2437, 5180, 5200], "2222:0002", "driver_dual"),
    (FREQUENCIES, "3333:0003", "driver_tri"),
])
def test_unavailable_guard_keeps_auto_scanning_after_all_retries_without_ownership(make, frequencies, usb_id, driver):
    adapter = dict(radio(1, frequencies), usb_id=usb_id, driver=driver)
    test = make([adapter], held=lambda _: False)
    pinned = test.sources()[0]
    advance_scanning(test)
    source = test.sources()[0]
    assert "scan_plan" not in source and "scan_observer" not in source
    assert test.subject.physical_failures[source["radio_id"]] == shared_scan.MAX_PHYSICAL_FAILURES
    assert not test.requests and not test.subject.members and not test.subject.retiring
    prepared = pinned["scan_plan"].prepare(pinned, test.halt)
    assert "scan_freqs" not in prepared and "scan_observer" not in prepared
    before = test.subject.generation
    pinned["scan_observer"](prepared, "completed", .1)
    assert test.subject.generation == before
    status = test.subject.status
    assert status["independent_participant_count"] == 1
    assert status["quarantined_participant_count"] == status["usb_participant_count"] == 0
    assert status["uncovered_channels"] == len(frequencies)


def test_unmanaged_auto_fallback_coexists_with_healthy_share_and_internal_internet(make):
    original = deepcopy(INTERNAL)
    test = make([INTERNAL, radio(1), radio(2)], held=lambda iface: iface == "wlan2")
    advance_scanning(test)
    sources = {source["interface"]: source for source in test.sources()}
    assert "scan_plan" not in sources["wlan1"]
    assert "scan_plan" not in sources["wlan0"]
    assert all(sources["wlan0"][key] == value for key, value in original.items())
    assert test.subject.members[radio(2)["radio_id"]].ready
    assert test.subject.status["usb_participant_count"] == 1
    assert test.subject.status["independent_participant_count"] == 2
    assert test.subject.status["quarantined_participant_count"] == 0
    assert set(test.subject.members[radio(2)["radio_id"]].current) == set(FREQUENCIES)


def test_late_guard_readiness_joins_after_healthy_radio_preparation(make):
    held = {"wlan2"}
    test = make([radio(1), radio(2)], held=held.__contains__)
    test.sources()
    first, second = (test.subject.members[radio(number)["radio_id"]] for number in (1, 2))
    assert first.current is None and second.current == tuple(FREQUENCIES)
    held.add("wlan1")
    test.sources()
    assert first.current is None  # The already staged sweep still goes first.
    test.cycle()
    assert second.ready and not first.ready
    assert first.plan.proxy is None
    test.settle()
    assert first.ready and second.ready
    assert not test.subject.physical_failures
    assert first.plan.proxy.calls == second.plan.proxy.calls == ["open"]


def test_timeout_does_not_charge_guard_ready_sibling_waiting_for_preparation(make):
    test = make([radio(1), radio(2)])
    test.sources()
    first, second = (test.subject.members[radio(number)["radio_id"]] for number in (1, 2))
    assert first.current is not None and second.current is None
    # No completion from the first radio; the second has never been dispatched.
    test.now += shared_scan.TRANSITION_SECONDS
    test.sources()
    assert test.subject.physical_failures == {first.identity: 1}
    assert test.subject.members[second.identity] is second
    test.cycle()
    assert second.ready


def test_external_unmanaged_configuration_remains_untouched_through_auto_fallback(make):
    guard, system, journal = connection_guard()
    props = system.props[system.paths["wlan1"]]
    props.update(Managed=False, State=10)
    test = make([radio(1)], held=lambda iface: guard.status.get(iface) in ("held", "already-blocked"))
    for _ in range(600):
        assert guard.sync(["wlan1"], now=test.now)["wlan1"] == "unmanaged"
        test.cycle()
        test.now += 1
    assert "scan_plan" not in test.sources()[0]
    assert props["Managed"] is False and props["Autoconnect"] is True
    assert not system.writes and not journal.rows and not test.requests
    guard.restore()
    assert not system.writes and not journal.rows


@pytest.mark.parametrize("field", ["connected", "default_route"])
def test_restored_auto_fallback_continues_when_user_connects_adapter(make, field):
    test = make([radio(1)])
    test.settle()
    source = test.sources()[0]
    exhaust_ready_member(test, source)
    test.adapters[0][field] = True
    fresh = test.sources()[0]
    assert "scan_plan" not in fresh and fresh[field] is True
    assert "scan_freqs" not in source["scan_plan"].prepare(source, test.halt)
    assert not test.subject.members and not test.subject.retiring
    assert test.subject.status["independent_participant_count"] == 1
    assert test.subject.status["quarantined_participant_count"] == 0


def test_exhausted_share_waits_for_cleanup_before_new_and_pinned_auto_fallback(make):
    test = make([radio(1)])
    test.settle()
    source = test.sources()[0]
    member = exhaust_ready_member(test, source, cleanup=False)
    assert test.subject.retiring
    assert test.sources()[0]["scan_plan"] is test.subject.paused
    with pytest.raises(shared_scan._Transition):
        source["scan_plan"].prepare(source, test.halt)
    assert test.subject.status["independent_participant_count"] == 0
    member.plan.proxy.recovery_ok = True
    finish_cleanup(test)
    finish_cleanup(test)
    assert "scan_plan" not in test.sources()[0]
    assert "scan_freqs" not in source["scan_plan"].prepare(source, test.halt)
    assert test.subject.status["independent_participant_count"] == 1


@pytest.mark.parametrize("selection", [["5"], ["2.4", "5", "6"]])
def test_explicit_selected_bands_remain_paused_after_guard_retry_exhaustion(make, selection):
    test = make([dict(radio(1), scan_selection=selection)], held=lambda _: False)
    advance_scanning(test)
    source = test.sources()[0]
    assert source["scan_selection"] == selection
    assert source["scan_plan"] is test.subject.paused
    assert test.subject.status["independent_participant_count"] == 0
    assert test.subject.status["quarantined_participant_count"] == 1
    assert not test.requests


@pytest.mark.parametrize("replacement", ["replug", "interface-reuse"])
def test_old_plan_cannot_use_fallback_on_replaced_incarnation_or_new_owner(make, replacement):
    test = make([radio(1)])
    test.settle()
    source = test.sources()[0]
    exhaust_ready_member(test, source)
    assert "scan_plan" not in test.sources()[0]
    if replacement == "replug":
        test.adapters[0]["ifindex"] += 100
    else:
        test.adapters[0] = dict(radio(2), interface="wlan1", phy="phy1")
    fresh = test.sources()[0]
    for candidate in (source, fresh):
        with pytest.raises(shared_scan._Transition):
            source["scan_plan"].prepare(candidate, test.halt)
    if replacement == "replug":
        assert fresh["scan_plan"] is not source["scan_plan"]
        assert test.subject.status["independent_participant_count"] == 0
        assert not test.subject.members[fresh["radio_id"]].ready
    else:
        assert fresh["scan_plan"] is not source["scan_plan"]
        assert test.subject.status["independent_participant_count"] == 0


@pytest.mark.parametrize("field", ["connected", "default_route"])
def test_fresh_in_use_report_refuses_ownership_before_auto_fallback(make, field):
    test = make([radio(1)])

    def report(command, **kwargs):
        assert command == "adapters"
        test.requests.append(command)
        return {"adapters": [dict(test.adapters[0], usb=True, connected=field == "connected",
                                  default_route=field == "default_route")]}

    test.request = report
    for attempt in range(1, shared_scan.MAX_PHYSICAL_FAILURES + 1):
        source = test.sources()[0]
        plan = source["scan_plan"]
        with pytest.raises(ScanUnavailable, match="connected or routed") as failure:
            plan.prepare(source, test.halt)
        assert plan.proxy is None
        plan.failed(source, failure.value)
        finish_cleanup(test)
        test.now += shared_scan.RETRY_SECONDS * attempt + .01
    assert "scan_plan" not in test.sources()[0]
    assert len(test.requests) == shared_scan.MAX_PHYSICAL_FAILURES
    assert test.subject.status["independent_participant_count"] == 1
