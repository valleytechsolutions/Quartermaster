"""A full helper defers admission without spending a radio's failure budget."""
import queue
import socket
import threading

import pytest

from quartermaster.radio import autoconnect, helper_client, managed_scan, shared_scan, wifi
from tests import test_shared_scan
from tests.test_managed_scan import setup
from tests.test_radiod import Radios, radiod
from tests.test_selected_scan import make as selected, SelectedHelper
from tests.test_shared_scan import FREQUENCIES, Proxy, assert_partition, radio

make = test_shared_scan.make


def test_helper_limits_and_guard_capacity_are_separate_from_shared_seats():
    assert (radiod.MAX_SCANS, radiod.MAX_CLIENTS, radiod.SCAN_THREADS) == (8, 12, 16)
    assert shared_scan.MAX_USB_SHARES == 6
    assert autoconnect.MAX_ADAPTERS == 8


@pytest.fixture
def full(tmp_path):
    helper = radiod.Helper(Radios(tmp_path).system())
    for _ in range(radiod.MAX_CLIENTS):
        assert helper.open_session(lambda data: None) is not None
    calls = []

    class Probe(SelectedHelper):
        def open(self):
            self.session = helper.open_session(lambda data: None)
            calls.append(self)
            return self

        def request(self, command, **kwargs):
            if command == "hello":
                if self.session is None:
                    raise helper_client.HelperError("busy")
                return {"features": list(SelectedHelper.features)}
            return connect.report(command, **kwargs)

        def close(self):
            if self.session is not None:
                helper.close_session(self.session)
            self.closed = True

    def connect():
        return helper_client.connect(client=lambda path: Probe())

    connect.report = SelectedHelper().request
    yield helper, calls, connect
    helper.restore_all()
    assert all(probe.closed for probe in calls)


def test_capacity_reply_can_arrive_before_hello_is_registered():
    # radiod rejects excess connections without waiting to read a request id.
    parent, peer = socket.socketpair(type=socket.SOCK_SEQPACKET)
    with peer:
        peer.send(b'J{"ok":false,"error":"busy"}')

    class Early(helper_client.Client):
        def open(self):
            super().open()
            self.reader.join(2)
            assert not self.reader.is_alive()
            return self

    result = helper_client.connect(client=lambda path: Early(connect=lambda _: parent))
    assert result == (None, "error", "busy")
    assert parent.fileno() == -1


def test_capacity_reply_survives_a_close_with_hello_unread():
    parent, peer = socket.socketpair(type=socket.SOCK_SEQPACKET)

    class UnreadHello(helper_client.Client):
        def _read(self):
            # Force the peer to close after hello arrived but before the first
            # client read. Peeking leaves hello queued, as when radiod is full.
            with peer:
                peer.settimeout(2)
                assert b'"cmd":"hello"' in peer.recv(4096, socket.MSG_PEEK)
                peer.send(b'J{"ok":false,"error":"busy"}')
            super()._read()

    with parent:
        result = helper_client.connect(client=lambda path: UnreadHello(connect=lambda _: parent))
        assert result == (None, "error", "busy")
        assert parent.fileno() == -1


@pytest.mark.parametrize("queued,busy", [
    (ConnectionResetError(), False), (BlockingIOError(), False), (b"", False),
    (b'J{"ok":true,"id":1}', False),
    (b'J{"ok":false,"error":"device busy"}', False),
    (b'J{"ok":false,"error":"busy","id":1}', False),
    (b'J{"error":"busy","ok":false}', True),
])
def test_reset_checks_once_for_a_queued_capacity_refusal(queued, busy):
    calls = []

    class Reset:
        def recv(self, size, flags=0):
            calls.append(flags)
            if len(calls) == 1:
                raise ConnectionResetError()
            assert len(calls) == 2
            if isinstance(queued, OSError):
                raise queued
            return queued

    client = helper_client.Client()
    client.sock = Reset()
    client._next_id = 1
    answer = client._waiting[1] = queue.Queue()
    client._read()
    assert calls == [0, socket.MSG_DONTWAIT]
    assert client.closed.is_set() and not client._waiting
    assert answer.get_nowait() == ({"ok": False, "error": "busy"} if busy else None)


def test_selected_retries_only_after_delay_and_keeps_bands(full):
    helper, calls, connect = full
    now = [0.]
    plan, adapter, halt = selected(connect=connect, clock=lambda: now[0])
    for tick in (0, 1, 4, 5, 9, 10, 15, 19):
        now[0] = tick
        with pytest.raises(wifi.ScanUnavailable, match="helper.*busy"):
            plan.prepare(adapter, halt)
        assert plan.attempts == 0 and plan.proxy is None
        assert plan.status["state"] == "pending" and not plan.status["bands"]
    assert len(calls) == 4 and len(helper.sessions) == radiod.MAX_CLIENTS
    helper.close_session(helper.sessions[0])
    now[0] = 20
    result = plan.prepare(adapter, halt)
    assert result["scan_freqs"] == [5180, 5260, 5955, 6115]
    assert len(helper.sessions) == radiod.MAX_CLIENTS - 1 and len(calls) == 5
    plan.close()


def test_shared_third_radio_waits_without_interrupting_siblings(make, full):
    helper, calls, connect = full
    test = make([radio(1), radio(2)])
    test.settle()
    subject = test.subject
    ready = [member.plan.proxy for member in subject.members.values()]
    subject.connect = connect
    connect.report = test.request
    test.adapters.append(dict(radio(3), scan_selection=["5"]))
    source = test.sources()[-1]
    scanner = wifi.AdapterScanner(source, health_reader=lambda *_: {})
    scanner._scan = lambda: pytest.fail("no ordinary scan while waiting")
    for tick in range(0, 130, 2):
        test.now = 100. + tick
        with pytest.raises(wifi.ScanUnavailable, match="helper.*busy"):
            scanner.scan()
        assert not any((subject.physical_failures, subject.quarantined, subject.failure_attachments, subject.stalls))
        assert not subject.retired and source["scan_plan"].attempts == 0
        for sibling in test.sources()[:2]:
            result = sibling["scan_plan"].prepare(sibling, test.halt)
            assert result["helper"] in ready
            sibling["scan_observer"](result, "completed", .1)
    assert 1 < len(calls) <= 26
    assert "busy" in subject.status["reason"]
    assert all(proxy.calls == ["open"] for proxy in ready)
    helper.close_session(helper.sessions[0])
    test.now += 6
    test.settle()
    assert len(subject.members) == 3 and not subject.physical_failures
    assert source["scan_plan"].proxy.state == "ready" and len(helper.sessions) == radiod.MAX_CLIENTS - 1
    assert set(subject.members[source["radio_id"]].current) <= {f for f in source["freqs"] if 4900 <= f < 5925}


def test_auto_keeps_ordinary_sweeps_while_full_then_joins_sharing(make, full):
    helper, calls, connect = full
    test = make([radio(1), radio(2)])
    test.settle()
    subject = test.subject
    subject.connect = connect
    connect.report = test.request
    test.adapters.append(radio(3))
    third = test.sources()[-1]
    plan = third["scan_plan"]
    scanner = wifi.AdapterScanner(third, health_reader=lambda *_: {})
    ordinary = []

    def sweep():
        assert scanner.scan_adapter == radio(3)
        ordinary.append(test.now)
        scanner._scan_outcome = "completed"
        return []

    scanner._scan = sweep
    for tick in range(0, 150, 2):
        test.now = 100. + tick
        scanner.scan()
        for sibling in test.sources()[:2]:
            result = sibling["scan_plan"].prepare(sibling, test.halt)
            sibling["scan_observer"](result, "completed", .1)
    assert len(ordinary) == 75 and len(calls) == 25
    assert plan.proxy is None and plan.member.receipt is None and not plan.attempts
    assert not subject.physical_failures and not subject.quarantined and not subject.stalls
    assert subject.status["independent_participant_count"] == 1
    assert "busy" in subject.status["reason"]
    helper.close_session(helper.sessions[0])
    test.now += 5
    test.settle()
    assert plan.proxy.state == "ready" and not subject.waiting
    assert len(subject.members) == 3 and subject.status["independent_participant_count"] == 0
    assert_partition(subject, FREQUENCIES)


def test_late_capacity_refusal_cannot_start_auto_after_removal(make, full):
    _, calls, connect = full
    test = make([radio(1)])

    def unplugged():
        result = connect()
        test.adapters.clear()
        test.sources()
        return result

    test.subject.connect = unplugged
    source = test.sources()[0]
    with pytest.raises((wifi.ScanUnavailable, shared_scan._Transition)):
        source["scan_plan"].prepare(source, test.halt)
    assert source["scan_plan"].closed and not test.subject.waiting
    assert len(calls) == 1 and not test.subject.physical_failures


@pytest.fixture
def waiting_sixth(make, full):
    _, _, connect = full
    held = {"wlan%d" % i for i in range(1, 7)}
    test = make([radio(i) for i in range(1, 6)], held=held.__contains__)
    test.settle()
    test.subject.connect = connect
    connect.report = test.request
    test.adapters.extend([dict(radio(6), scan_selection=["5"]), radio(7)])
    sixth, spare = test.sources()[-2:]
    assert spare["scan_plan"] is test.subject.paused
    with pytest.raises(wifi.ScanUnavailable, match="helper.*busy"):
        wifi.AdapterScanner(sixth, health_reader=lambda *_: {}).scan()
    assert len(test.subject.members) == 5 and set(test.subject.waiting) == {sixth["radio_id"]}
    return test, held, sixth


def test_waiter_keeps_its_deadline_until_guard_precedence_changes(waiting_sixth, full):
    helper, calls, _ = full
    test, held, sixth = waiting_sixth
    subject, plan = test.subject, sixth["scan_plan"]
    # The guard can protect seven adapters. A newly held, wider spare must
    # not reset an existing seated adapter's five-second retry interval.
    held.add("wlan7")
    test.now += 4
    current, spare = test.sources()[-2:]
    assert current["scan_plan"] is plan and spare["scan_plan"] is subject.paused
    with pytest.raises(wifi.ScanUnavailable, match="helper.*busy"):
        plan.prepare(current, test.halt)
    assert len(calls) == 1 and not plan.attempts

    held.remove("wlan6")
    helper.close_session(helper.sessions[0])
    test.settle()
    assert plan.closed and plan.proxy is None and not subject.waiting
    assert test.sources()[-2]["scan_plan"] is subject.paused
    assert radio(7)["radio_id"] in subject.members and len(subject.members) == 6
    assert_partition(subject, FREQUENCIES)
    test.now += 2
    with pytest.raises(shared_scan._Transition):
        plan.prepare(sixth, test.halt)
    plan.failed(sixth, RuntimeError("late refusal"))
    assert len(calls) == 2 and not subject.physical_failures and not subject.quarantined


def test_guard_lost_during_retry_inventory_prevents_worker_start(waiting_sixth, full):
    helper, calls, connect = full
    test, held, sixth = waiting_sixth
    plan = sixth["scan_plan"]
    helper.close_session(helper.sessions[0])
    test.now += 5

    def losing_guard(*args, **kwargs):
        held.remove("wlan6")
        return test.request(*args, **kwargs)

    connect.report = losing_guard
    with pytest.raises(shared_scan._Transition):
        plan.prepare(sixth, test.halt)
    assert plan.proxy is None and not plan.attempts and calls[-1].closed
    assert sixth["radio_id"] in test.subject.waiting and not test.subject.physical_failures
    test.now += 5
    with pytest.raises(shared_scan._Transition):
        plan.prepare(sixth, test.halt)
    assert len(calls) == 2
    connect.report = test.request
    held.add("wlan6")
    test.settle()
    assert len(test.subject.members) == 6 and not test.subject.waiting
    assert plan.proxy.state == "ready" and plan.assignment["freqs"]
    assert all(4900 <= freq < 5925 for freq in plan.assignment["freqs"])
    assert_partition(test.subject, FREQUENCIES)


@pytest.mark.parametrize("refresh_in_flight", [True, False])
def test_seat_change_during_worker_open_drains_late_lease_before_takeover(waiting_sixth, full, refresh_in_flight):
    helper, calls, _ = full
    test, held, sixth = waiting_sixth
    subject, plan = test.subject, sixth["scan_plan"]
    helper.close_session(helper.sessions[0])
    test.now += 5

    class LateProxy(Proxy):
        def open(self, *, cancelled):
            super().open(cancelled=cancelled)
            self.recovery_ok = False
            # The guard changes while the ready reply is in flight.
            held.remove("wlan6")
            held.add("wlan7")
            if refresh_in_flight:
                assert test.sources()[-2]["scan_plan"] is subject.paused

    plan.proxy_class = LateProxy
    try:
        with pytest.raises(managed_scan.Pending):
            plan.prepare(sixth, test.halt)
        assert plan.closed and not subject.retrying and sixth["radio_id"] not in subject.members
        spare = test.sources()[-1]
        assert subject.retiring and not subject.waiting and spare["scan_plan"] is subject.paused
        with pytest.raises(shared_scan._Transition):
            spare["scan_plan"].prepare(spare, test.halt)
        assert len(calls) == 2
    finally:
        if plan.proxy is not None:
            plan.proxy.recovery_ok = True
        if plan.cleanup:
            plan.cleanup.join(2)
    test.settle()
    assert plan.proxy.state == "restored" and not subject.retiring
    assert radio(7)["radio_id"] in subject.members and len(subject.members) == 6
    plan.failed(sixth, RuntimeError("late worker result"))
    assert not subject.physical_failures and not subject.quarantined
    assert_partition(subject, FREQUENCIES)


def test_worker_losing_last_slot_reports_capacity_across_rpc(make, full):
    helper, calls, connect = full
    helper.close_session(helper.sessions[0])
    lease, system, journal, _, _ = setup()
    lease.connect = connect
    workers = []

    class LocalProxy(managed_scan.Proxy):
        def _start(self):
            assert len(helper.sessions) == radiod.MAX_CLIENTS - 1
            assert helper.open_session(lambda data: None) is not None
            self.sock, child = socket.socketpair()
            self.sock.settimeout(2)
            worker = threading.Thread(target=managed_scan.serve, args=(child, lease), daemon=True)
            workers.append(worker)
            worker.start()

    test = make([dict(radio(1), ifindex=7, scan_selection=["5"])])
    test.subject.connect = connect
    connect.report = test.request
    test.subject.proxy_class = LocalProxy
    source = test.sources()[0]
    scanner = wifi.AdapterScanner(source, health_reader=lambda *_: {})
    with pytest.raises(wifi.ScanUnavailable, match="helper.*busy"):
        scanner.scan()
    assert test.requests == ["adapters"] and len(calls) == 2 and len(workers) == 1
    workers[0].join(2)
    assert not workers[0].is_alive() and not journal.writes and not system.changes
    assert source["scan_plan"].proxy is None and source["scan_plan"].attempts == 0
    assert not test.subject.physical_failures and not test.subject.stalls
    test.adapters.clear()
    test.sources()
    test.now += 10
    with pytest.raises(shared_scan._Transition):
        source["scan_plan"].prepare(source, test.halt)
    assert len(calls) == 2


def test_every_waiter_gets_a_turn_and_close_fences_late_admission(make, full):
    helper, calls, connect = full
    test = make([dict(radio(1), scan_selection=["5"]), dict(radio(2), scan_selection=["5"]), radio(3)])
    subject = test.subject
    subject.connect = connect
    sources = test.sources()
    for source in sources[:2]:
        with pytest.raises(wifi.ScanUnavailable, match="helper.*busy"):
            wifi.AdapterScanner(source, health_reader=lambda *_: {}).scan()
    auto = sources[2]
    assert auto["scan_plan"].prepare(auto, test.halt) == radio(3)
    assert len(calls) == 3
    for _ in range(4):
        test.sources()
    assert not subject.retired and not subject.members and "busy" in subject.status["reason"]
    assert subject.status["state"] == "pending"
    assert not subject.physical_failures and not subject.quarantined

    helper.close_session(helper.sessions[0])
    test.now += 6

    def late_report(*args, **kwargs):
        # A second waiter cannot race the open session for the same slot.
        with pytest.raises(wifi.ScanUnavailable, match="helper.*busy"):
            sources[1]["scan_plan"].prepare(sources[1], test.halt)
        assert auto["scan_plan"].prepare(auto, test.halt) == radio(3)
        assert len(calls) == 4
        subject.close()
        return test.request(*args, **kwargs)

    connect.report = late_report
    with pytest.raises((wifi.ScanUnavailable, managed_scan.Pending)):
        sources[0]["scan_plan"].prepare(sources[0], test.halt)
    assert len(calls) == 4 and calls[-1].closed
    assert all(s["scan_plan"].closed and s["scan_plan"].proxy is None for s in sources)
    assert subject.ordinary_restored and not subject.physical_failures


def test_inventory_mismatch_on_retry_is_still_a_real_failure(make, full):
    helper, _, connect = full
    test = make([dict(radio(1), ifindex=17, scan_selection=["5"])])
    test.subject.connect = connect
    source = test.sources()[0]
    scanner = wifi.AdapterScanner(source, health_reader=lambda *_: {})
    with pytest.raises(wifi.ScanUnavailable, match="helper.*busy"):
        scanner.scan()
    helper.close_session(helper.sessions[0])
    test.now += 5
    # The separate helper sees the same interface and PHY at index 4.
    with pytest.raises(wifi.ScanUnavailable, match="identity"):
        scanner.scan()
    assert test.subject.physical_failures == {source["radio_id"]: 1}
    assert source["scan_plan"].proxy is None


@pytest.mark.parametrize("state,detail", [("missing", ""), ("no_group", "busy"),
    ("error", "busy: a scan is running"), ("error", "device or resource busy (-16)"),
    ("error", "exclusive owner busy")])
def test_other_refusals_keep_existing_failure_budget(make, state, detail):
    test = make([radio(1)])
    test.subject.connect = lambda: (None, state, detail)
    source = test.sources()[0]
    with pytest.raises(wifi.ScanUnavailable):
        wifi.AdapterScanner(source, health_reader=lambda *_: {}).scan()
    assert source["scan_plan"].attempts == 1
    assert test.subject.physical_failures == {source["radio_id"]: 1}


def test_stop_during_capacity_wait_skips_retry(full):
    _, calls, connect = full
    plan, adapter, halt = selected(connect=connect)
    with pytest.raises(wifi.ScanUnavailable, match="helper.*busy"):
        plan.prepare(adapter, halt)
    halt.set()
    with pytest.raises(managed_scan.Pending):
        plan.prepare(adapter, halt)
    plan.close()
    assert len(calls) == 1 and plan.proxy is None and plan.status["state"] == "stopped"
