"""A board that stands still for a few seconds loses what was heard then, not its Scout connection."""

import base64
import io
import json
import time

from quartermaster.nodes import scout_companion_transport as transport
from tests.test_scout_companion_transport import native, port_without_reader
from tests.test_scout_delivery import Recording, scout


def message(line, at):
    return json.dumps({"kind": "record", "at": at, "line": base64.b64encode(line).decode()}).encode() + b"\n"


def test_records_too_old_to_place_are_dropped_and_the_next_fresh_one_is_read(monkeypatch):
    port = port_without_reader(monkeypatch)
    now = port.monotonic()
    old, fresh = native(b"H,1,2,idle"), native(b"H,2,2,idle")
    port._records.extend([(old, now - 2.5), (old, now - 2.1), (fresh, now - 1.0)])
    port._available.set()
    line, metadata = port.read_node_record()
    assert line == fresh and metadata["transport_record_started_at"] == now - 1.0
    assert not port.closed and port.received == 1 and port.status_snapshot()["expired"] == 2


def test_nothing_fresh_reads_as_nothing_and_keeps_the_connection(monkeypatch):
    port = port_without_reader(monkeypatch)
    port._records.append((native(b"H,1,2,idle"), port.monotonic() - 9.0))
    port._available.set()
    assert port.read_node_record() == (b"", None)
    assert not port.closed and not port._available.is_set() and port.failure_reason == ""


def test_a_full_queue_makes_room_only_from_records_already_too_old(monkeypatch):
    port = port_without_reader(monkeypatch)
    now, line = port.monotonic(), native(b"H,1,2,idle")
    port._records.extend([(line, now - 3.0)] * 10 + [(line, now - 1.0)] * (transport.MAX_RECORDS - 10))
    port.process.stdout = io.BytesIO(b"".join(message(line, now - .5) for _ in range(10)))
    seen = []
    monkeypatch.setattr(port.process, "terminate", lambda: seen.append(len(port._records)))
    port._receive()      # ends at the end of the stream, after all ten were taken
    assert port.status_snapshot()["expired"] == 10 and seen == [transport.MAX_RECORDS]
    assert all(at >= now - 1.0 for _, at in port._records)


def test_a_link_outlives_a_reader_that_stood_still_for_three_seconds(monkeypatch):
    recording = Recording()
    link = scout(recording)
    port = link.port
    real, stalls = port.read_node_record, [3.0]

    def read():
        if stalls and port.received >= 5:
            time.sleep(stalls.pop())
        return real()
    monkeypatch.setattr(port, "read_node_record", read)
    link.start()
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline and (stalls or port.received < 60):
        time.sleep(.05)
    received, closed, expired = port.received, link.closed, port.status_snapshot()["expired"]
    ended = list(recording.ended)       # before this test closes the link itself
    link.stop()
    assert not closed and ended == [] and received >= 60 and expired
    assert recording.seen == sorted(set(recording.seen)) and len(recording.seen) <= port.process.sent - expired
