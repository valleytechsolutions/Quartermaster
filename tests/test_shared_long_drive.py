"""One radio's trouble must not end channel sharing, or that radio, for a whole drive."""

import types

import pytest

from quartermaster.radio import managed_scan, scan_roles, selected_scan, shared_scan
from tests.test_shared_recovery import advance, cleanup, drive, make, retire  # noqa: F401
from tests.test_shared_scan import FREQUENCIES, INTERNAL, assert_partition, radio


def member(test, number):
    return test.subject.members[radio(number)["radio_id"]]


def fail(test, *numbers, released=True):
    """A failed scan, whose old lease may or may not confirm its release."""
    members = [member(test, number) for number in numbers]
    for item in members:
        item.plan.proxy.recovery_ok = released
    with test.subject.lock:
        for item in members:
            test.subject._quarantine_locked(item)
    if released:
        for item in members:
            item.plan.cleanup.join(2)
    return members


def scans(test):
    """What each external radio does now: its assigned channels, every channel, or nothing."""
    result = {}
    for source in test.sources():
        if source.get("external") is not True:
            continue
        try:
            row = source["scan_plan"].prepare(source, test.halt) if "scan_plan" in source else source
        except shared_scan._Transition:
            row = None
        result[source["interface"]] = None if row is None else tuple(row.get("scan_freqs", ("all",)))
    return result


@pytest.mark.parametrize("numbers", [(1,), (1, 2)])
def test_survivors_keep_exact_shares_and_stuck_radios_rejoin_when_released(make, numbers):
    test = make([INTERNAL, radio(1), radio(2), radio(3)])
    test.settle()
    stuck = fail(test, *numbers, released=False)
    drive(test, shared_scan.TRANSITION_SECONDS + 30)
    assert not test.subject.retired and test.subject.status["phase"] == "shared"
    assert_partition(test.subject, FREQUENCIES)
    now = scans(test)
    for number in (1, 2, 3):
        assert (now["wlan%d" % number] is None) is (number in numbers)
    drive(test, 3600)
    assert_partition(test.subject, FREQUENCIES)
    assert test.subject.status["recovering_participant_count"] == len(numbers)
    for item in stuck:
        item.plan.proxy.recovery_ok = True
        item.plan.cleanup.join(3)
    drive(test, 60)
    assert len(test.subject.members) == 3 and not test.subject.retiring
    assert_partition(test.subject, FREQUENCIES)
    assert test.subject.recovery_attempts == 0


def test_group_restart_leaves_only_the_unreleased_radio_out(make):
    test = make([radio(1), radio(2), radio(3)])
    test.settle()
    stuck = member(test, 1)
    stuck.plan.proxy.recovery_ok = False
    retire(test)
    advance(test, 60)
    assert test.subject.retired and test.subject.recovery_attempts == 0
    advance(test, 60)
    assert not test.subject.retired and [m for m, _ in test.subject.retiring.values()] == [stuck]
    test.settle()
    assert set(test.subject.members) == {radio(2)["radio_id"], radio(3)["radio_id"]}
    assert_partition(test.subject, FREQUENCIES)
    assert scans(test)["wlan1"] is None
    stuck.plan.proxy.recovery_ok = True
    stuck.plan.cleanup.join(3)
    drive(test, 30)
    assert len(test.subject.members) == 3
    assert_partition(test.subject, FREQUENCIES)


def test_released_radio_scans_again_even_when_sharing_cannot_restart(make):
    test = make([radio(1), radio(2)])
    test.settle()
    fail(test, 1, released=False)
    retire(test, "Invalid shared scan receipt; restoring ordinary scans")
    assert scans(test)["wlan1"] is None and test.subject.status["recovery_state"] == "terminal"
    for item, _ in test.subject.retiring.values():
        item.plan.proxy.recovery_ok = True
    cleanup(test)
    advance(test, shared_scan.RETRY_SECONDS)
    assert test.subject.ordinary_restored
    assert scans(test) == {"wlan1": ("all",), "wlan2": ("all",)}


def test_scattered_failures_on_a_long_drive_never_exclude_a_radio(make):
    test = make([radio(1), radio(2)])
    test.settle()
    for _ in range(6):
        fail(test, 1)
        assert test.subject.physical_failures[radio(1)["radio_id"]] == 1
        drive(test, 30)
        assert_partition(test.subject, FREQUENCIES)
        drive(test, shared_scan.HEALTHY_SECONDS)
    assert len(test.subject.members) == 2


def test_repeatedly_failing_radio_is_tried_again_less_and_less_often(make):
    test = make([radio(1), radio(2)])
    test.settle()
    identity = radio(1)["radio_id"]
    for expected in (5, 10, 300, 600, 1200, 1800, 1800):
        began = test.now
        fail(test, 1)
        due = test.subject.late_retries if expected >= shared_scan.LATE_RETRY_SECONDS else test.subject.quarantined
        assert due[identity] - began == expected
        if expected >= shared_scan.LATE_RETRY_SECONDS:
            drive(test, 30)
            assert scans(test)["wlan1"] == ("all",) and scans(test)["wlan2"] == tuple(FREQUENCIES)
        test.now = began + expected
        drive(test, 40)
        assert identity in test.subject.members
        assert_partition(test.subject, FREQUENCIES)


def test_stuck_cleanup_starts_fewer_and_fewer_workers(monkeypatch):
    now, started = [0.], []
    monkeypatch.setattr(scan_roles, "time", types.SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds)))

    class Proxy:
        process, state = object(), "pending"

        def close(self, **_):
            return False

        def restore(self, **_):
            # The previous worker must exit before another one can start.
            if not started or now[0] - started[-1] >= 1:
                started.append(now[0])
                self.process = object()
            return False

    roles, proxy = scan_roles.Roles([]), Proxy()
    roles.closed = True
    for _ in range(5):
        roles._finish(proxy)
    assert now[0] >= 600
    assert started[1] - started[0] <= 1.25
    assert len(started) < 60
    assert len([at for at in started if at >= 300]) <= (now[0] - 300) / 10


def test_slow_cleanup_is_still_confirmed_promptly(monkeypatch):
    now = [0.]
    monkeypatch.setattr(scan_roles, "time", types.SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds)))
    proxy = types.SimpleNamespace(process=object(), state="pending", close=lambda **_: False,
                                  restore=lambda **_: now[0] >= 20)
    roles = scan_roles.Roles([])
    roles.closed = True
    roles._finish(proxy)
    assert now[0] == 20 and roles.reason == "restored"


@pytest.mark.parametrize("busy", [90, 150, 1500])
def test_cleanup_outlives_its_own_deadline(make, monkeypatch, busy):
    fast, real = [1000.0], scan_roles.time.sleep
    monkeypatch.setattr(scan_roles, "time", types.SimpleNamespace(
        monotonic=lambda: fast[0], sleep=lambda wait: (fast.__setitem__(0, fast[0] + wait), real(.0005))))
    test = make([INTERNAL, radio(1), radio(2), radio(3)])
    test.settle()
    item = fail(test, 1, released=False)[0]
    while fast[0] < 1000 + busy:
        item.plan.cleanup.join(10)
        drive(test, 2)
    item.plan.proxy.recovery_ok = True
    drive(test, 300)
    item.plan.cleanup.join(10)
    drive(test, 300)
    assert len(test.subject.members) == 3 and not test.subject.retiring
    assert_partition(test.subject, FREQUENCIES)


def test_failing_radio_without_a_seat_keeps_scanning_on_its_own(make):
    test = make([radio(number) for number in range(1, 8)])
    test.settle()
    for _ in range(shared_scan.MAX_PHYSICAL_FAILURES):
        if radio(1)["radio_id"] in test.subject.members:
            fail(test, 1)
        drive(test, 60)
    for wait in (60, shared_scan.LATE_RETRY_SECONDS, 3600):
        drive(test, wait)
        assert len(test.subject.members) == 6 and scans(test)["wlan1"] == ("all",)


def stall(test, *numbers, category="network-manager"):
    """NetworkManager stops answering, so each radio's next scan fails."""
    for number in numbers:
        item = test.subject.members.get(radio(number)["radio_id"])
        source = next(s for s in test.sources() if s["interface"] == "wlan%d" % number)
        if item is None or item.plan.proxy is None:
            continue
        item.plan.proxy.last_failure = {"phase": "scan", "category": category}
        item.plan.failed(source, RuntimeError("scan failed"))
        item.plan.cleanup.join(2)


def failures(test):
    return set(test.subject.physical_failures.values())


def test_repeated_service_pauses_never_rest_a_sharing_radio(make):
    test = make([INTERNAL, radio(1), radio(2), radio(3)])
    test.settle()
    for _ in range(8):
        stall(test, 1, 2, 3)
        assert failures(test) == {1}
        drive(test, 60)
        assert_partition(test.subject, FREQUENCIES)
        drive(test, 120)


def test_long_service_outage_ends_with_sharing_within_two_minutes(make):
    test = make([INTERNAL, radio(1), radio(2), radio(3)])
    test.settle()
    stall(test, 1, 2, 3)
    answers = test.subject.proxy_class

    class Silent(answers):
        def open(self, *, cancelled):
            self.last_failure = {"phase": "preflight", "category": "network-manager"}
            raise managed_scan.Declined("unavailable")

    test.subject.proxy_class = Silent
    until, refused = test.now + 60, 0
    while test.now < until:
        for source in test.sources():
            try:
                if "scan_plan" in source:
                    source["scan_plan"].prepare(source, test.halt)
            except shared_scan._Transition:
                continue
            except selected_scan.ScanUnavailable as exc:
                refused += 1
                source["scan_plan"].failed(source, exc)
        cleanup(test)
        advance(test, 5)
    assert refused and min(failures(test)) >= shared_scan.MAX_PHYSICAL_FAILURES
    test.subject.proxy_class = answers
    drive(test, 120)
    assert len(test.subject.members) == 3
    assert_partition(test.subject, FREQUENCIES)


def test_radio_the_service_never_answers_for_is_tried_ever_less_often(make):
    test = make([INTERNAL, radio(1), radio(2), radio(3)])
    test.settle()
    tries, until = [], test.now + 3600
    while test.now < until:
        if radio(1)["radio_id"] in test.subject.members:
            stall(test, 1)
            tries.append(test.now)
        drive(test, 5)
    assert all(later - earlier >= shared_scan.LATE_RETRY_SECONDS for earlier, later in zip(tries[8:], tries[9:]))
    assert len(tries) <= 20
    drive(test, 120)
    assert_partition(test.subject, FREQUENCIES)


def test_one_radio_failing_alone_after_each_rejoin_is_rested(make):
    test = make([INTERNAL, radio(1), radio(2), radio(3)])
    test.settle()
    identity, tries, until = radio(1)["radio_id"], 0, test.now + 3600
    while test.now < until:
        member_ = test.subject.members.get(identity)
        if member_ is not None and member_.ready_since is not None and test.now - member_.ready_since >= 65:
            stall(test, 1)
            tries += 1
        drive(test, 5)
    assert tries <= 15


def test_radios_that_share_again_are_not_reported_as_paused(make):
    test = make([INTERNAL, radio(1), radio(2)])
    test.settle()
    for _ in range(shared_scan.MAX_PHYSICAL_FAILURES):
        stall(test, 1, category="helper")
        drive(test, 120)
    assert test.subject.status["quarantined_participant_count"] == 0  # scans on its own
    drive(test, shared_scan.LATE_RETRY_SECONDS)
    assert len(test.subject.members) == 2
    assert test.subject.status["quarantined_participant_count"] == 0


def test_a_radio_fault_still_rests_for_the_full_time(make):
    test = make([INTERNAL, radio(1), radio(2)])
    test.settle()
    for _ in range(shared_scan.MAX_PHYSICAL_FAILURES):
        stall(test, 1, category="helper")
        drive(test, 120)
    drive(test, shared_scan.LATE_RETRY_SECONDS - 180)
    assert radio(1)["radio_id"] not in test.subject.members
    drive(test, 180)
    assert len(test.subject.members) == 2


def test_service_failures_neither_hide_nor_add_to_a_radio_fault(make):
    test = make([INTERNAL, radio(1), radio(2), radio(3)])
    test.settle()
    faults, until = 0, test.now + 3600
    while test.now < until:
        if radio(1)["radio_id"] in test.subject.members:
            stall(test, 1, category="helper")
            faults += 1
        drive(test, 90)
        stall(test, 1)
        drive(test, 90)
    assert faults <= 6


def test_one_radio_fault_after_an_outage_is_retried_at_once(make):
    test = make([INTERNAL, radio(1), radio(2), radio(3)])
    test.settle()
    identity = radio(1)["radio_id"]
    test.subject.physical_failures[identity] = test.subject.service_failures[identity] = 6
    test.subject.service_events[identity] = test.now, True
    drive(test, 120)
    stall(test, 1, category="busy")
    assert test.subject.physical_failures[identity] == 1
    drive(test, 60)
    assert_partition(test.subject, FREQUENCIES)
