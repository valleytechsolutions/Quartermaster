"""Run the real scan worker with local fakes in a fresh, isolated interpreter."""

import json
from pathlib import Path
import signal
import socket
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from quartermaster.radio import managed_scan as ms
from quartermaster.radio.helper_client import Client
from tests.test_managed_scan import setup


def main(fd, trace_fd, signal_target):
    with socket.socket(fileno=trace_fd) as trace:
        trace.settimeout(3)

        def emit(value):
            trace.sendall(json.dumps(value).encode() + b"\n")

        class Trace:
            def append(self, value):
                emit(value)

        lease, system, journal, _, _ = setup()
        system.order = Trace()
        local, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        client = Client(connect=lambda _: local).open()
        client.features = frozenset({ms.FEATURE})
        lease.connect = lambda: (client, "", "")
        failures = []

        def helper():
            try:
                while data := peer.recv(8192):
                    request = json.loads(data)
                    command = request["cmd"]
                    if command == "exclusive_scan":
                        assert journal.rows[0]["scan_sent"] is True
                        emit({"state": "scan-entered", "scan_sent": True})
                        if signal_target == "reader":
                            assert trace.recv(1) == b"T"
                            # Confirm the main thread is in the real client's
                            # reply wait before directing TERM to its reader.
                            deadline = time.monotonic() + 1
                            while True:
                                box = client._waiting[request["id"]]
                                with box.not_empty:
                                    waiting = bool(box.not_empty._waiters)
                                if waiting:
                                    break
                                assert time.monotonic() < deadline
                                time.sleep(.001)
                            signal.pthread_kill(client.reader.ident, signal.SIGTERM)
                        continue  # Leave the scan in flight; release still answers.
                    emit(command)
                    peer.send(b"J" + json.dumps({"id": request["id"], "ok": True,
                                                "settled": True}).encode())
            except BaseException as exc:
                failures.append(exc)
            finally:
                peer.close()

        server = threading.Thread(target=helper, name="fake-radio-helper", daemon=True)
        server.start()
        close = client.close
        def close_helper():
            emit("helper-close")
            close()
        client.close = close_helper
        journal.close = lambda: None
        system.close = lambda: None
        ms.ac.Journal = lambda _: journal
        ms.ac.System = lambda **_: system
        ms.Lease = lambda *_: lease
        try:
            ms.worker(fd)
        finally:
            close()
            server.join(3)
            assert not server.is_alive() and not failures, failures
            emit({"managed": system.props["Managed"], "journal": journal.rows})


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3])
