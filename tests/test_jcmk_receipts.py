"""JCMK receipt validation through the real wire parser and retry queue."""

import struct

import pytest

from tests.test_biscuit import PAGER, radiotap
from tests.test_jcmk import CORE, OTHER
from tests.test_radiod import radiod


BSSID = bytes.fromhex("020000000005")
EXPECTED = b"W6,5975"


def incoming(payload, core=CORE):
    return radiotap(2437, -45) + radiod.espnow_frame(PAGER, core, 1, payload, nonce=b"1234")


def changed_length(payload, length):
    return payload[:9] + struct.pack("<H", length) + payload[11:]


class ReceiptRadio:
    def __init__(self, replies=()):
        self.mac, self.now = PAGER, 10.0
        self.sent, self.pending, self.replies = [], [], replies

    def clock(self):
        return self.now

    def send(self, destination, payload):
        self.sent.append((destination, payload))
        kind, counter, _ = radiod.read_enow(payload)
        if kind == radiod.NODE_TEXT:
            self.pending.extend(incoming(radiod.enow(radiod.RECORD_ACK, counter + offset, detail), core)
                                for core, offset, detail in self.replies)
        return True

    def recv(self, timeout):
        self.now += timeout
        ready, self.pending = self.pending, []
        return ready


def make(replies=(), core=CORE):
    radio = ReceiptRadio(replies)
    node = radiod.JcmkNode(lambda freq: None, radio, lambda kind, body: None, {5, 37},
                           core=core, clock=radio.clock)
    node.counter = 100
    node.tune(radiod.BISCUIT_HOME)
    return node, radio


def queue(node):
    node.sighting(BSSID, 5, -60, 0x04, b"Synthetic six")


@pytest.mark.parametrize("paired", [False, True])
@pytest.mark.parametrize("malformed", [
    lambda p: p[:11], lambda p: p[:-1], lambda p: p + b"x",
    lambda p: changed_length(p, 201), lambda p: changed_length(p, 65535),
    lambda p: b"NOPE" + p[4:],
])
def test_invalid_jcmk_frames_cannot_refresh_or_discover_a_core(paired, malformed):
    node, _ = make(core=CORE if paired else None)
    node.frame(incoming(malformed(radiod.enow(radiod.CORE_REPLY, 0, b"DELIVERY=2"))))
    assert node.replied is None and not node.cores


@pytest.mark.parametrize("paired", [False, True])
@pytest.mark.parametrize("text", [b"", b"DELIVERY=2", b"x" * 200])
def test_complete_jcmk_reply_accepts_valid_text_boundaries(paired, text):
    node, radio = make(core=CORE if paired else None)
    node.frame(incoming(radiod.enow(radiod.CORE_REPLY, 0, text)))
    assert (node.replied == radio.now) if paired else (CORE in node.cores)


@pytest.mark.parametrize("detail", [b"W6", b"W6-bad", b"W6,6135", b"W6,5975,extra", b"W6,5975\0", b"W,5975"])
def test_wrong_receipt_detail_preserves_pending_and_late_retransmission(detail):
    node, radio = make([(CORE, 0, detail)])
    queue(node)
    node.drain()
    counter = radiod.read_enow(radio.sent[-1][1])[1]
    assert not node.sent and BSSID in node.queue and node.queue[BSSID][2] == 1
    assert counter in node.late
    node.frame(incoming(radiod.enow(radiod.RECORD_ACK, counter, detail)))
    assert counter in node.late and BSSID in node.queue and not node.sent
    node.frame(incoming(radiod.enow(radiod.RECORD_ACK, counter, EXPECTED)))
    assert counter not in node.late and BSSID not in node.queue and node.sent == {BSSID}


def test_only_selected_core_and_matching_counter_confirm_the_current_record():
    node, _ = make([(OTHER, 0, EXPECTED), (CORE, 1, EXPECTED), (CORE, 0, EXPECTED)])
    queue(node)
    node.drain()
    assert node.sent == {BSSID} and node.updates == 1 and not node.queue and not node.late


@pytest.mark.parametrize("core,offset", [(OTHER, 0), (CORE, 1)])
def test_receipt_from_other_core_or_counter_does_not_clear_retry(core, offset):
    node, radio = make([(core, offset, EXPECTED)])
    queue(node)
    node.drain()
    counter = radiod.read_enow(radio.sent[-1][1])[1]
    assert not node.sent and counter in node.late and BSSID in node.queue


def test_bad_receipt_is_retried_and_an_older_receipt_does_not_count_twice():
    node, radio = make([(CORE, 0, b"W6,6135")])
    queue(node)
    node.drain()
    first = radiod.read_enow(radio.sent[-1][1])[1]
    radio.replies = [(CORE, 0, EXPECTED)]
    node.drain()
    second = radiod.read_enow(radio.sent[-1][1])[1]
    assert second != first and node.sent == {BSSID} and node.updates == 1 and not node.queue
    node.frame(incoming(radiod.enow(radiod.RECORD_ACK, first, EXPECTED)))
    assert node.sent == {BSSID} and node.updates == 1 and not node.queue


def test_late_receipt_for_dropped_record_requires_the_original_frequency():
    node, radio = make()
    queue(node)
    for _ in range(radiod.JCMK_SENDS):
        node.drain()
    counter = radiod.read_enow(radio.sent[-1][1])[1]
    assert node.dropped == 1 and not node.sent and not node.queue
    node.frame(incoming(radiod.enow(radiod.RECORD_ACK, counter, b"W6,6135")))
    assert node.dropped == 1 and not node.sent and counter in node.late
    node.frame(incoming(radiod.enow(radiod.RECORD_ACK, counter, EXPECTED)))
    assert node.dropped == 0 and node.sent == {BSSID} and counter not in node.late


def test_malformed_receipt_cannot_remove_a_queued_retry():
    node, radio = make()
    queue(node)
    node.drain()
    counter = radiod.read_enow(radio.sent[-1][1])[1]
    payload = radiod.enow(radiod.RECORD_ACK, counter, EXPECTED)
    for malformed in (payload[:-1], payload + b"x", changed_length(payload, 201)):
        node.frame(incoming(malformed))
        assert BSSID in node.queue and counter in node.late and not node.sent
    node.frame(incoming(payload))
    assert not node.queue and node.sent == {BSSID}


@pytest.mark.parametrize("after_deadline", [0.0, 0.01, 10.0])
def test_expired_receipt_cannot_remove_a_newer_observation_without_another_drain(after_deadline):
    node, radio = make()
    queue(node)
    node.drain()
    counter = radiod.read_enow(radio.sent[-1][1])[1]
    radio.now += radiod.JCMK_LATE + after_deadline
    node.sighting(BSSID, 37, -40, 0x04, b"Updated six")
    newer = node.queue[BSSID]
    assert b",37,-40,W6" in newer[0] and counter in node.late
    node.frame(incoming(radiod.enow(radiod.RECORD_ACK, counter, EXPECTED)))
    assert counter not in node.late
    assert node.queue[BSSID] == newer and not node.sent and node.updates == 0
    radio.replies = [(CORE, 0, b"W6,6135")]
    node.drain()
    assert not node.queue and node.sent == {BSSID} and node.updates == 1


def test_jcmk_status_exposes_shared_receive_recovery_counters():
    node, _ = make()
    assert node.status()["rx_errors"] == node.status()["rx_retries"] == 0
    node.receive_errors, node.receive_retries = 4, 3
    status = node.status()
    assert status["rx_errors"] == 4 and status["rx_retries"] == 3


@pytest.mark.parametrize("new_channel", [5, 37])
@pytest.mark.parametrize("retry_newer", [False, True])
def test_unexpired_receipt_does_not_remove_a_stronger_replacement_observation(new_channel, retry_newer):
    node, radio = make()
    queue(node)
    node.drain()
    first = radiod.read_enow(radio.sent[-1][1])[1]
    node.sighting(BSSID, new_channel, -40, 0x04, b"Updated six")
    if retry_newer:
        node.drain()
    newer = node.queue[BSSID]
    node.frame(incoming(radiod.enow(radiod.RECORD_ACK, first, EXPECTED)))
    assert node.queue[BSSID] == newer
    assert first not in node.late and not node.sent and node.updates == 0
    radio.replies = [(CORE, 0, b"W6,%d" % (5950 + 5 * new_channel))]
    node.drain()
    assert radiod.read_enow(radio.sent[-1][1])[2] == newer[0]
    assert not node.queue and node.sent == {BSSID} and node.updates == 1


def test_same_record_retry_success_ignores_each_older_receipt_without_double_counting():
    node, radio = make()
    queue(node)
    node.drain()
    node.drain()
    old_counters = [radiod.read_enow(payload)[1] for _, payload in radio.sent]
    radio.replies = [(CORE, 0, EXPECTED)]
    node.drain()
    assert not node.queue and node.sent == {BSSID} and node.updates == 1
    for counter in reversed(old_counters):
        node.frame(incoming(radiod.enow(radiod.RECORD_ACK, counter, EXPECTED)))
        assert not node.queue and node.sent == {BSSID} and node.updates == 1
