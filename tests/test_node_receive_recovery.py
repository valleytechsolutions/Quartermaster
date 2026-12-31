"""Receive interruptions keep completed reads and never replace a node's owned radio."""

import errno
from types import SimpleNamespace

import pytest

from tests.test_radiod import radiod


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


class Event:
    def __init__(self, clock, cancel_on_wait=False):
        self.clock, self.cancel_on_wait = clock, cancel_on_wait
        self.set_now = False
        self.waits = []

    def is_set(self):
        return self.set_now

    def set(self):
        self.set_now = True

    def wait(self, seconds):
        self.waits.append(seconds)
        if self.cancel_on_wait:
            self.set_now = True
        else:
            self.clock.now += seconds
        return self.set_now


class Radio:
    mac = bytes.fromhex("020000000001")

    def __init__(self, clock, replies=(), persistent=None):
        self.clock, self.replies, self.persistent = clock, list(replies), persistent
        self.reads, self.closed, self.sent = 0, False, []

    def recv(self, timeout):
        self.reads += 1
        if self.replies:
            result = self.replies.pop(0)
        elif self.persistent is not None:
            result = OSError(self.persistent, "synthetic receive failure")
        else:
            self.clock.now += timeout
            return []
        if isinstance(result, BaseException):
            raise result
        return result

    def send(self, *args):
        self.sent.append(args)
        return True

    def close(self):
        self.closed = True


def receiver(replies=(), persistent=None, cancel_on_wait=False):
    clock = Clock()
    radio = Radio(clock, replies, persistent)
    node = radiod.SixGhzNode("test", lambda _: None, radio, lambda *_: None, {5}, clock)
    node.stopped = Event(clock, cancel_on_wait)
    frames = []
    node.frame = frames.append
    return node, radio, frames


@pytest.mark.parametrize("number", [errno.EINTR, errno.ENOBUFS])
def test_socket_preserves_packets_read_before_a_transient_error(monkeypatch, number):
    replies = [b"first", b"second", OSError(number, "synthetic receive failure")]

    def recv(*unused):
        result = replies.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    radio = radiod.NodeSocket.__new__(radiod.NodeSocket)
    radio.sock = SimpleNamespace(recv=recv)
    monkeypatch.setattr(radiod.select, "select", lambda *unused: ([radio.sock], [], []))
    with pytest.raises(radiod.NodeReceiveRetry) as caught:
        radio.recv(0.05)
    assert caught.value.errno == number
    assert caught.value.frames == [b"first", b"second"]
    assert not replies


def test_select_interruption_has_no_invented_partial_packets(monkeypatch):
    def interrupted(*unused):
        raise InterruptedError(errno.EINTR, "synthetic interrupted select")

    radio = radiod.NodeSocket.__new__(radiod.NodeSocket)
    radio.sock = object()
    monkeypatch.setattr(radiod.select, "select", interrupted)
    with pytest.raises(radiod.NodeReceiveRetry) as caught:
        radio.recv(0.05)
    assert caught.value.errno == errno.EINTR and caught.value.frames == []


@pytest.mark.parametrize("number", [errno.ENETDOWN, errno.ENODEV, errno.EPERM])
def test_socket_does_not_relabel_terminal_errors(monkeypatch, number):
    failure = OSError(number, "synthetic terminal failure")

    def recv(*unused):
        raise failure

    radio = radiod.NodeSocket.__new__(radiod.NodeSocket)
    radio.sock = SimpleNamespace(recv=recv)
    monkeypatch.setattr(radiod.select, "select", lambda *unused: ([radio.sock], [], []))
    with pytest.raises(OSError) as caught:
        radio.recv(0.05)
    assert caught.value is failure


@pytest.mark.parametrize("number", [errno.EINTR, errno.ENOBUFS])
def test_listener_recovers_in_place_and_keeps_both_sides_of_partial_read(number):
    error = radiod.NodeReceiveRetry(OSError(number, "synthetic transient"), [b"before"])
    node, radio, frames = receiver([error, [b"after"]])
    original_radio = node.radio
    node.listen(0.2)
    assert frames == [b"before", b"after"]
    assert node.radio is original_radio and not radio.closed
    assert node.receive_errors == node.receive_retries == 1
    assert node._receive_streak == 0 and node.stopped.waits == [0.05]


def test_a_successful_read_resets_only_the_consecutive_failure_budget():
    failures = lambda: [OSError(errno.ENOBUFS, "synthetic transient") for _ in range(3)]
    node, radio, frames = receiver(failures() + [[]] + failures() + [[b"received"]])
    node.listen(1.0)
    assert frames == [b"received"] and not radio.closed
    assert node.receive_errors == node.receive_retries == 6
    assert node.stopped.waits == [0.05, 0.1, 0.2, 0.05, 0.1, 0.2]
    assert node._receive_streak == 0


def test_short_channel_slots_do_not_reset_the_failure_budget():
    node, radio, _ = receiver(persistent=errno.ENOBUFS)
    for _ in range(3):
        node.listen(0.01)
    with pytest.raises(OSError) as caught:
        node.listen(0.01)
    assert caught.value.errno == errno.ENOBUFS
    assert radio.reads == 4 and node.receive_errors == 4 and node.receive_retries == 3
    assert node.stopped.waits == pytest.approx([0.01, 0.01, 0.01])


@pytest.mark.parametrize("number,retries", [(errno.ENOBUFS, 3), (errno.EINTR, 3),
                                            (errno.ENODEV, 0), (errno.ENETDOWN, 0)])
def test_biscuit_persistent_or_terminal_receive_failure_closes_its_owned_radio(number, retries):
    clock = Clock()
    radio, reports = Radio(clock, persistent=number), []
    node = radiod.BiscuitNode(lambda _: None, radio, lambda *args: reports.append(args), {5}, clock=clock)
    node.stopped = Event(clock)
    node.run()
    assert radio.closed and radio.reads == retries + 1
    assert node.receive_retries == retries
    assert reports[-1][0] == "error" and "[Errno %d]" % number in reports[-1][1]["error"]


def test_stop_interrupts_receive_backoff_without_another_read():
    node, radio, _ = receiver(persistent=errno.ENOBUFS, cancel_on_wait=True)
    node.listen(1.0)
    assert node.stopped.is_set() and radio.reads == 1
    assert node.clock() == 0.0


def test_partial_reply_can_complete_a_wait_without_an_extra_retry():
    error = radiod.NodeReceiveRetry(OSError(errno.ENOBUFS, "synthetic transient"), [b"reply"])
    node, radio, frames = receiver([error], persistent=errno.ENOBUFS)
    node.listen(1.0, done=lambda: bool(frames))
    assert frames == [b"reply"] and radio.reads == 1
    assert node.receive_errors == 1 and node.receive_retries == 0 and node.stopped.waits == []


CORE = bytes.fromhex("020000000002")
OTHER = bytes.fromhex("020000000003")
REPLY = b"wdbatch=1 nodecfg=1 ap6=1"


def biscuit_node():
    clock = Clock()
    radio = Radio(clock)
    node = radiod.BiscuitNode(lambda _: None, radio, lambda *_: None, {5}, clock=clock)
    node.stopped = Event(clock)
    node.freq = radiod.BISCUIT_HOME
    return node, radio, clock


def test_contact_age_is_current_manager_evidence_and_resets_on_loss():
    node, radio, clock = biscuit_node()
    assert node.status()["last_contact_age"] is None
    assert node.status()["last_ack_age"] is None
    node.handle(CORE, radiod.CORE_REPLY, 0, REPLY)
    node.handle(CORE, radiod.ROLE_ASSIGN, 0, b"\x01TEST")
    clock.now = 15
    assert node.status()["last_contact_age"] == 15
    node.handle(OTHER, radiod.CORE_REPLY, 0, REPLY)
    node.handle(OTHER, radiod.NODE_HEARTBEAT, 1, b"")
    node.handle(CORE, 255, 1, b"unknown")
    assert node.status()["last_contact_age"] == 15
    node.handle(CORE, radiod.CORE_REPLY, 0, REPLY)
    assert node.status()["last_contact_age"] == 0
    node.last_ack = 15
    node.lost()
    assert node.status()["last_contact_age"] is None and node.status()["last_ack_age"] is None
    clock.now = 30
    node.handle(OTHER, radiod.CORE_REPLY, 0, REPLY)
    assert node.status()["last_contact_age"] == 0 and node.status()["last_ack_age"] is None


def test_live_manager_traffic_does_not_require_visible_link_layer_acks():
    node, radio, clock = biscuit_node()
    node.handle(CORE, radiod.CORE_REPLY, 0, REPLY)
    node.handle(CORE, radiod.ROLE_ASSIGN, 0, b"\x01TEST")
    clock.now = 60
    node.handle(CORE, radiod.NODE_HEARTBEAT, 1, b"")
    node.home(0.01)
    assert node.state == "scanning" and node.core == CORE and node.last_ack is None
    status = node.status()
    assert status["last_contact_age"] < 1 and status["last_ack_age"] is None
    assert status["rx_errors"] == status["rx_retries"] == 0


def test_radio_ack_age_stays_distinct_from_manager_message_age():
    node, radio, clock = biscuit_node()
    node.handle(CORE, radiod.CORE_REPLY, 0, REPLY)
    clock.now = 15
    radio.replies = [
        [radiod.NODE_RADIOTAP + b"\xd4\x00\x00\x00" + radio.mac],
    ]
    node.home(0.01)
    status = node.status()
    assert node.acks == 1
    assert status["last_contact_age"] == 15 and status["last_ack_age"] == 0
