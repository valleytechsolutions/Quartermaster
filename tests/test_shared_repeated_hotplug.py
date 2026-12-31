"""Unplug/replug aborts cannot consume a replacement's sharing admission."""
import pytest

from quartermaster.radio import managed_scan, shared_scan
from tests.test_shared_scan import FREQUENCIES, Harness, assert_partition, radio


@pytest.fixture
def make():
    items = []

    def create(**options):
        item = Harness([radio(1), radio(2)], **options)
        items.append(item)
        return item

    yield create
    for item in items:
        item.finish()


def cleanup(test):
    for member, _ in tuple(test.subject.retiring.values()):
        if member.plan.cleanup:
            member.plan.cleanup.join(2)
    test.subject._tick()


@pytest.mark.parametrize("mode", ["auto", "popular", "coordinated"])
@pytest.mark.parametrize("failure", ["aborted", "identity"])
def test_four_replaced_usb_attachments_requalify_and_share_without_losing_sibling_coverage(make, mode, failure):
    test = make(cfg={"wifi_channel_priority": mode})
    test.settle()
    identity, sibling = radio(1)["radio_id"], radio(2)["radio_id"]
    for replacement in range(1, 5):
        source = next(row for row in test.sources() if row["radio_id"] == identity)
        previous = test.subject.members[identity]
        prepared = source["scan_plan"].prepare(source, test.halt)
        # Kernel replacement precedes the old callback; refreshed inventory
        # reaches attach afterward, just as it can during a physical unplug.
        test.adapters[0].update(phy="phy%d" % (20 + replacement), ifindex=100 + replacement)
        if failure == "aborted":
            source["scan_observer"](prepared, "aborted", 1.0)
        else:
            previous.plan.proxy.last_failure = {"phase": "scan", "category": "identity"}
            previous.plan.failed(prepared, managed_scan.Pending("USB scan adapter identity changed"))
        assert set(test.subject.members[sibling].current) == set(FREQUENCIES)
        cleanup(test)
        test.now += 30
        test.cycle(accept=False)
        current = test.subject.members[identity]
        assert current is not previous and not current.ready
        assert identity not in test.subject.physical_failures
        assert set(test.subject.members[sibling].current) == set(FREQUENCIES)
        test.settle()
        assert len(test.subject.members) == 2
        assert_partition(test.subject, FREQUENCIES)
        generation = test.subject.generation
        source["scan_observer"](prepared, "completed", 1.0)
        previous.plan.failed(prepared, RuntimeError("late old attachment error"))
        assert test.subject.generation == generation
        assert identity not in test.subject.physical_failures


@pytest.mark.parametrize("change", ["none", "bands", "driver", "mac", "name"])
def test_same_kernel_attachment_stays_bounded_despite_non_attachment_changes(make, change):
    test = make()
    test.settle()
    identity = radio(1)["radio_id"]
    for attempt in range(1, shared_scan.MAX_PHYSICAL_FAILURES + 1):
        source = next(row for row in test.sources() if row["radio_id"] == identity)
        prepared = source["scan_plan"].prepare(source, test.halt)
        source["scan_observer"](prepared, "error", .1)
        cleanup(test)
        test.now += shared_scan.RETRY_SECONDS * attempt + .01
        test.settle()
        assert test.subject.physical_failures[identity] == attempt
    assert identity not in test.subject.members
    if change == "bands":
        test.adapters[0]["scan_selection"] = ["5"]
    elif change == "driver":
        test.adapters[0]["driver"] = "other_driver"
    elif change == "mac":
        test.adapters[0]["mac"] = "02:00:00:00:00:17"
    elif change == "name":
        test.adapters[0]["interface"] = "wlan7"
    for _ in range(3):
        test.now += 30
        test.cycle()
    assert test.subject.physical_failures[identity] == shared_scan.MAX_PHYSICAL_FAILURES
    assert identity not in test.subject.members
    assert set(test.subject.members[radio(2)["radio_id"]].current) == set(FREQUENCIES)


def test_replacement_admission_does_not_replenish_physical_link_reset_budget(make):
    test = make()
    test.settle()
    identity = radio(1)["radio_id"]
    member = test.subject.members[identity]
    record = shared_scan._Stall(shared_scan._incarnation(member.fingerprint),
                               attempts=shared_scan.STALL_RECOVERY_LIMIT, state="exhausted")
    test.subject.stalls[identity] = record
    source = next(row for row in test.sources() if row["radio_id"] == identity)
    prepared = source["scan_plan"].prepare(source, test.halt)
    source["scan_observer"](prepared, "aborted", .1)
    test.adapters[0].update(phy="phy99", ifindex=99)
    cleanup(test)
    test.now += 30
    test.settle()
    assert_partition(test.subject, FREQUENCIES)
    assert test.subject.stalls[identity] is record
    assert record.attempts == shared_scan.STALL_RECOVERY_LIMIT
    assert not test.subject.members[identity].recovery_required


def test_replacement_waits_for_old_ownership_cleanup_then_full_sweep(make):
    test = make()
    test.settle()
    identity, sibling = radio(1)["radio_id"], radio(2)["radio_id"]
    source = next(row for row in test.sources() if row["radio_id"] == identity)
    previous = test.subject.members[identity]
    prepared = source["scan_plan"].prepare(source, test.halt)
    previous.plan.proxy.recovery_ok = False
    source["scan_observer"](prepared, "error", .1)
    cleanup(test)
    test.adapters[0].update(phy="phy99", ifindex=99)
    fresh = next(row for row in test.sources() if row["radio_id"] == identity)
    assert identity not in test.subject.members
    assert fresh["scan_plan"] is test.subject.paused
    assert set(test.subject.members[sibling].current) == set(FREQUENCIES)
    with pytest.raises(shared_scan._Transition):
        source["scan_plan"].prepare(fresh, test.halt)
    previous.plan.proxy.recovery_ok = True
    cleanup(test)
    cleanup(test)
    test.cycle(accept=False)
    assert not test.subject.members[identity].ready
    assert set(test.subject.members[sibling].current) == set(FREQUENCIES)
    test.settle()
    assert_partition(test.subject, FREQUENCIES)


@pytest.mark.parametrize("bad_index,bad_phy", [(None, "phy99"), (True, "phy99"), (99, "not-a-phy")])
def test_unconfirmed_attachment_cannot_replenish_failure_budget(make, bad_index, bad_phy):
    test = make()
    test.settle()
    identity = radio(1)["radio_id"]
    source = next(row for row in test.sources() if row["radio_id"] == identity)
    prepared = source["scan_plan"].prepare(source, test.halt)
    source["scan_observer"](prepared, "error", .1)
    cleanup(test)
    test.adapters[0].update(ifindex=bad_index, phy=bad_phy)
    test.sources()
    assert test.subject.physical_failures[identity] == 1
