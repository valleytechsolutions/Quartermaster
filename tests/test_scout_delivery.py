"""A recording that falls behind must not cost a drive its Scout connection."""

import base64
import json
import threading
import time

from quartermaster.nodes import delivery, esp32
from quartermaster.nodes import scout_companion_transport as transport
from tests.test_scout_companion_transport import native


class Worker:
    """A healthy Scout worker process: one Wi-Fi record every 40 ms, on the real clock."""

    def __init__(self):
        self.stdin = self
        self.stdout = self
        self.code, self.sent = None, 0

    def readline(self, _):
        time.sleep(.04)
        if self.code is not None:
            return b""
        self.sent += 1
        body = b"W,%d,0,00:11:22:33:%02x:%02x,-50,36,5180,3,4,4,0,74657374" % (
            self.sent, self.sent >> 8, self.sent & 255)
        return json.dumps({"kind": "record", "line": base64.b64encode(native(body)).decode(),
                           "at": time.monotonic()}).encode() + b"\n"

    def write(self, raw):
        return len(raw)

    def flush(self):
        pass

    def close(self):
        pass

    def poll(self):
        return self.code

    def terminate(self):
        self.code = 0

    kill = terminate

    def wait(self, timeout=None):
        return self.code


class Recording:
    recording_generation = 1
    owner = None
    _recording_started = None

    def __init__(self, hold=0.0):
        self.lock = threading.RLock()
        self.hold, self.seen, self.lags, self.ended = hold, [], [], []

    def sightings(self, link, wifi, ble, generation=None):
        hold, self.hold = self.hold, 0.0
        time.sleep(hold)
        self.seen += [record["bssid"] for record in wifi]
        self.lags += [record["lag"] for record in wifi]

    def closed(self, link):
        self.ended.append(link.error)


def scout(recording):
    link = esp32.NodeLink("scout", transport.CompanionPort(Worker()), recording)
    link.transport = "scout-gpio-sync2w-v1"
    link.ready, link.hello = True, {"id": "a0b1c2d3e4f5", "capabilities": (), "state": "run"}
    link.said = time.monotonic() + 60
    return link


def test_a_recording_stuck_past_the_transport_limit_keeps_scout_connected_and_loses_nothing():
    recording = Recording(hold=2.8)
    link = scout(recording)
    link.start()
    time.sleep(4.2)
    ended, late = list(recording.ended), link.late
    link.stop()
    assert ended == [] and late == 0
    assert len(recording.seen) > 60
    assert recording.seen == sorted(set(recording.seen))


def test_waiting_counts_as_age():
    taken = threading.Event()

    class Slow(Recording):
        def sightings(self, *args, **kwargs):
            taken.set()
            super().sightings(*args, **kwargs)

    now = [10.0]
    recording = Slow(hold=.2)
    link = esp32.NodeLink("scout", None, recording, clock=lambda: now[0])
    hand = delivery.Delivery(esp32._hand_on)
    record = {"bssid": "a", "heard": 9.5}
    assert hand.put(link, [record], [], 1) and taken.wait(2)
    assert hand.put(link, [{"bssid": "b", "heard": 9.5}], [], 1)
    now[0] = 13.0
    hand.settle()
    hand.end()
    assert recording.lags == [.5, 3.5]


def test_a_full_queue_refuses_the_newest_batch_and_ending_never_waits():
    started, release, seen = threading.Event(), threading.Event(), []

    def slow(source, wifi, ble, generation):
        started.set()
        release.wait(5)
        seen.append(wifi)

    hand = delivery.Delivery(slow, limit=3)
    assert hand.put(None, [1], [], 1) and started.wait(2)
    assert hand.put(None, [2], [3], 1)
    assert not hand.put(None, [4], [], 1)
    began = time.monotonic()
    hand.end()
    assert time.monotonic() - began < 1
    hand.settle()
    release.set()
    hand._thread.join(2)
    assert not hand._thread.is_alive() and seen == [[1]]


def test_one_failed_batch_does_not_stop_the_next():
    seen = []

    def once(source, wifi, ble, generation):
        seen.append(wifi)
        if len(seen) == 1:
            raise ValueError("bad batch")

    hand = delivery.Delivery(once)
    assert hand.put(None, [1], [], 1) and hand.put(None, [2], [], 1)
    hand.settle()
    hand.end()
    assert seen == [[1], [2]]


def test_records_accepted_before_a_failure_reach_the_recording_before_the_link_closes():
    order = []

    class Ordered(Recording):
        def sightings(self, *args, **kwargs):
            super().sightings(*args, **kwargs)
            order.append("seen")

        def closed(self, link):
            super().closed(link)
            order.append("closed")

    recording = Ordered(hold=.5)
    link = scout(recording)
    link.start()
    time.sleep(.8)
    link.port.process.terminate()
    link._thread.join(4)
    assert recording.ended == [esp32.SCOUT_INTERRUPTED]
    assert order[-1] == "closed" and "seen" in order
