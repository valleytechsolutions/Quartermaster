"""Six eligible USB radios can hold distinct settled shares, with additional radios waiting as spares."""

import threading

import pytest

from quartermaster.radio import autoconnect, shared_scan
from tests import test_shared_scan
from tests.test_exclusive_scans import Events, OwnedRadios
from tests.test_radiod import ask, radiod
from tests.test_shared_scan import INTERNAL, assert_partition, owned, radio

make = test_shared_scan.make

TRI_BAND = ([2412 + 5 * i for i in range(11)] + [5180 + 20 * i for i in range(8)] +
            [5500 + 20 * i for i in range(12)] + [5745 + 20 * i for i in range(5)] +
            [5955 + 20 * i for i in range(59)])


@pytest.fixture
def hub(tmp_path):
    radios = OwnedRadios(tmp_path)
    for number in range(3, 18):
        name = "wlan%d" % number
        radios.add(name, "phy%d" % number, "mt7921u", mac="00:c0:ca:00:00:%02x" % number)
        (radios.net / name / "ifindex").write_text(str(number + 1))
        (radios.net / name / "flags").write_text("0x0")
    system = radios.system()
    system.scan_events = Events
    helper = radiod.Helper(system, str(tmp_path / "helper-state.json"))
    yield radios, helper
    helper.restore_all()


def lease(helper, number):
    session = helper.open_session(lambda _: None)
    assert session is not None, "the helper has no room for adapter %d" % number
    answer = ask(session, cmd="exclusive_start", iface="wlan%d" % number, expected_phy="phy%d" % number,
                 expected_ifindex=number + 1)
    assert answer == {"settled": True, "ok": True}
    return session


@pytest.mark.parametrize("count", [1, 2, 3, 4, 5, 6, 8])
def test_every_adapter_holds_a_lease_and_scans_at_the_same_time(hub, count):
    radios, helper = hub
    sessions = {number: lease(helper, number) for number in range(1, count + 1)}
    together, real = threading.Barrier(count, timeout=5), radios.run

    def run(args, **kwargs):
        if "trigger" in args:
            together.wait()
        return real(args, **kwargs)

    helper.system.runner = run
    answers = {}
    threads = [threading.Thread(target=lambda n=n, s=s: answers.update(
        {n: ask(s, cmd="exclusive_scan", iface="wlan%d" % n, freqs=[5180])})) for n, s in sessions.items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert set(answers) == set(sessions) and all(answer["ok"] for answer in answers.values()), answers
    assert not together.broken


def test_capability_checks_still_fit_beside_a_full_set_of_leases(hub):
    _, helper = hub
    for number in range(1, autoconnect.MAX_ADAPTERS + 1):
        lease(helper, number)
    spare = helper.open_session(lambda _: None)
    assert spare is not None and ask(spare, cmd="adapters")["ok"]


def test_helper_limits_cover_every_adapter_the_connection_guard_takes():
    assert radiod.MAX_SCANS >= autoconnect.MAX_ADAPTERS
    assert radiod.MAX_CLIENTS > autoconnect.MAX_ADAPTERS
    assert shared_scan.MAX_USB_SHARES < autoconnect.MAX_ADAPTERS


@pytest.mark.parametrize("count", [3, 4, 5, 6])
def test_tri_band_adapters_split_every_channel_without_overlap(make, count):
    test = make([INTERNAL] + [radio(number, TRI_BAND) for number in range(1, count + 1)])
    test.settle()
    assert_partition(test.subject, TRI_BAND)
    sizes = [len(share) for share in owned(test.subject).values()]
    assert len(sizes) == count and max(sizes) - min(sizes) <= 1
    scans = [adapter for adapter in test.cycle() if adapter.get("external")]
    requested = [freq for adapter in scans for freq in adapter["scan_freqs"]]
    assert sorted(requested) == sorted(TRI_BAND)


def test_adapters_plugged_in_one_by_one_and_pulled_keep_every_channel(make):
    test = make([INTERNAL, radio(1, TRI_BAND), radio(2, TRI_BAND)])
    test.settle()
    pair = owned(test.subject)
    for number in range(3, 7):
        test.adapters.append(radio(number, TRI_BAND))
        test.settle()
        assert_partition(test.subject, TRI_BAND)
        assert len(owned(test.subject)) == number
    while len(test.adapters) > 3:
        test.adapters.pop()
        test.settle()
        assert_partition(test.subject, TRI_BAND)
    assert {name: len(share) for name, share in owned(test.subject).items()} == \
        {name: len(share) for name, share in pair.items()}


LOW = [freq for freq in TRI_BAND if freq < 3000]
DUAL = [freq for freq in TRI_BAND if freq < 5900]


@pytest.mark.parametrize("low,dual,tri", [(1, 0, 2), (2, 2, 2), (4, 1, 1), (0, 6, 0), (6, 0, 0), (1, 4, 1), (3, 2, 1)])
def test_any_mix_of_bands_splits_without_overlap(make, low, dual, tri):
    bands = [LOW] * low + [DUAL] * dual + [TRI_BAND] * tri
    test = make([INTERNAL] + [radio(number, freqs) for number, freqs in enumerate(bands, 1)])
    test.settle()
    assert_partition(test.subject, set().union(*bands))
    for _ in range(5):
        requested = [freq for adapter in test.cycle() if adapter.get("external") for freq in adapter["scan_freqs"]]
        assert sorted(requested) == sorted(set().union(*bands))
        test.now += 1


def test_adapters_past_the_limit_wait_and_take_over_when_one_leaves(make):
    limit = shared_scan.MAX_USB_SHARES
    test = make([radio(number, TRI_BAND) for number in range(1, limit + 4)])
    test.settle()
    assert_partition(test.subject, TRI_BAND)
    assert len(owned(test.subject)) == limit
    scans = test.cycle()
    requested = [freq for adapter in scans for freq in adapter["scan_freqs"]]
    assert sorted(requested) == sorted(TRI_BAND)
    test.adapters = test.adapters[3:]
    test.settle()
    assert_partition(test.subject, TRI_BAND)
    assert len(owned(test.subject)) == limit


def test_the_adapters_the_connection_guard_holds_get_the_seats(make):
    limit = shared_scan.MAX_USB_SHARES
    held = {"wlan%d" % number for number in range(3, limit + 3)}
    test = make([radio(number, TRI_BAND) for number in range(1, limit + 3)], held=lambda iface: iface in held)
    test.settle()
    assert_partition(test.subject, TRI_BAND)
    assert {member.original["interface"] for member in test.subject.members.values()} == held


@pytest.mark.parametrize("selected", [False, True])
def test_exhausted_adapter_releases_its_seat_only_after_cleanup(make, selected):
    test = make([radio(i, TRI_BAND) for i in range(1, 7)])
    if selected:
        test.adapters[0]["scan_selection"] = ["5"]
    test.settle()
    subject = test.subject
    old = test.sources()[0]
    member = subject.members[old["radio_id"]]
    prepared = member.plan.prepare(old, test.halt)
    subject.physical_failures[member.identity] = shared_scan.MAX_PHYSICAL_FAILURES - 1
    # The narrower spare would rank below the exhausted adapter.
    test.adapters.append(radio(7, LOW))
    spare = test.adapters[-1]["radio_id"]
    member.plan.proxy.recovery_ok = False
    try:
        old["scan_observer"](prepared, "error", .1)
        sources = test.sources()
        assert sources[0]["scan_plan"] is sources[-1]["scan_plan"] is subject.paused
        assert len(subject.members) == 5 and subject.retiring and spare not in subject.members
    finally:
        member.plan.proxy.recovery_ok = True
        if member.plan.cleanup:
            member.plan.cleanup.join(2)

    sources = test.sources()
    assert spare in subject.members and len(subject.members) == 6
    assert subject.members[spare].receipt is None
    if selected:
        assert sources[0]["scan_plan"] is subject.paused and sources[0]["scan_selection"] == ["5"]
    else:
        assert "scan_plan" not in sources[0] and "scan_observer" not in sources[0]
    test.settle()
    assert_partition(subject, TRI_BAND)
    assert subject.members[spare].receipt and subject.members[spare].current
    assert subject.physical_failures == {member.identity: shared_scan.MAX_PHYSICAL_FAILURES}
    assert subject.status["independent_participant_count"] == (0 if selected else 1)
    assert subject.status["quarantined_participant_count"] == (1 if selected else 0)


@pytest.mark.parametrize("previous,current,replaced", [(None, 4, False), (4, None, False), (4, 4, False), (4, 99, True)])
def test_only_confirmed_replacement_can_rank_against_a_spare(make, previous, current, replaced):
    test = make([radio(i, TRI_BAND) for i in range(1, 7)] + [radio(7, LOW)])
    subject = test.subject
    failed = test.adapters[0]["radio_id"]
    test.adapters[0]["ifindex"] = current
    subject.physical_failures[failed] = shared_scan.MAX_PHYSICAL_FAILURES
    subject.failure_attachments[failed] = ("phy1", previous) if previous else None
    test.settle()
    assert_partition(subject, TRI_BAND)
    assert len(subject.members) == shared_scan.MAX_USB_SHARES
    if replaced:
        assert failed in subject.members and failed not in subject.physical_failures
        assert subject.members[failed].plan.proxy.expected["expected_ifindex"] == current
    else:
        assert failed not in subject.members and test.adapters[-1]["radio_id"] in subject.members
        assert subject.physical_failures[failed] == shared_scan.MAX_PHYSICAL_FAILURES


def test_a_spare_with_more_bands_does_not_hold_up_the_six(make):
    test = make([radio(number, LOW) for number in range(1, 7)], held=lambda iface: iface != "wlan7")
    test.settle()
    test.adapters.append(radio(7, TRI_BAND))
    test.settle()
    for _ in range(5):
        requested = [freq for adapter in test.cycle() for freq in adapter["scan_freqs"]]
        assert sorted(requested) == sorted(LOW)
        test.now += 1


def test_an_adapter_that_is_never_released_does_not_keep_a_spare_out(make):
    test = make([radio(i, TRI_BAND) for i in range(1, 8)])
    test.settle()
    subject = test.subject
    old = next(source for source in test.sources() if source.get("radio_id") in subject.members)
    member = subject.members[old["radio_id"]]
    spare = next(a["radio_id"] for a in test.adapters if a["radio_id"] not in subject.members)
    prepared = member.plan.prepare(old, test.halt)
    subject.physical_failures[member.identity] = shared_scan.MAX_PHYSICAL_FAILURES - 1
    member.plan.proxy.recovery_ok = False
    try:
        old["scan_observer"](prepared, "error", .1)
        test.sources()
        assert spare not in subject.members
        test.now += shared_scan.TRANSITION_SECONDS + 1
        test.settle()
        assert spare in subject.members and member.identity not in subject.members
        assert len(subject.members) == shared_scan.MAX_USB_SHARES
        assert_partition(subject, TRI_BAND)
    finally:
        member.plan.proxy.recovery_ok = True
        member.plan.stopping = True
        if member.plan.cleanup:
            member.plan.cleanup.join(2)


def test_stop_does_not_wait_out_the_pause_between_two_release_attempts(make):
    test = make([radio(1, TRI_BAND)])
    test.settle()
    plan = next(iter(test.subject.members.values())).plan
    plan.cleanup_delay = 60
    proxy, attempts = plan.proxy, []

    def restore(recording=False):
        attempts.append(recording)
        proxy.process = object()
        return len(attempts) > 1

    proxy.close = proxy.restore = restore
    proxy.close = lambda recording=False: False
    test.subject.close()
    plan.next_recovery = 0
    plan.cleanup.join(3)
    assert not plan.cleanup.is_alive() and len(attempts) == 2
