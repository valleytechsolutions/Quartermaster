"""Connection-stage explanations are fixed labels, never backend or device text."""

from collections import deque

import pytest

from quartermaster.nodes import scout_companion as companion
from quartermaster.nodes.scout_managed import ConnectionCancelled
from quartermaster.system import hardware


CASES = (
    ("Scout SYNC-2W handshake failed", companion.HANDSHAKE_FAILED),
    ("Scout Companion identity timed out", companion.IDENTITY_INCOMPLETE),
    ("Scout Companion identity did not complete", companion.IDENTITY_INCOMPLETE),
    ("Scout Companion HELLO was refused", companion.HELLO_REFUSED),
    ("Scout Companion idle command was refused", companion.IDLE_FAILED),
    ("Scout Companion idle acknowledgement timed out", companion.IDLE_FAILED),
    ("Scout Companion did not enter an idle session", companion.IDLE_FAILED),
    ("Previous Scout session did not become idle", companion.IDLE_FAILED),
    ("Scout Companion identity and HELLO disagree", companion.IDENTITY_MISMATCH),
    ("Incomplete Scout Companion command", companion.COMMAND_INCOMPLETE),
)


@pytest.mark.parametrize("message,expected", CASES)
def test_only_exact_internal_stage_messages_have_specific_guidance(message, expected):
    assert companion._connection_error(OSError(message)) == expected
    assert expected in companion._PUBLIC_ERRORS
    for altered in (message + ": /dev/private aabbccddeeff", "backend: " + message, message + "\n"):
        assert companion._connection_error(OSError(altered)) == companion.CONNECTION_FAILED


@pytest.mark.parametrize("error", [
    PermissionError("private GPIO path"), OSError("untrusted identity aabbccddeeff"),
    ValueError("serial reply: HELLO was refused"), RuntimeError(""),
])
def test_unknown_exception_details_remain_private(error):
    assert companion._connection_error(error) == companion.CONNECTION_FAILED


@pytest.mark.parametrize("message", sorted(companion._PUBLIC_ERRORS))
def test_existing_public_reasons_are_preserved(message):
    assert companion._connection_error(ValueError(message)) == message


def test_cancellation_takes_precedence_over_stage_text():
    assert companion._connection_error(ConnectionCancelled("Scout SYNC-2W handshake failed")) == \
        "Scout connection was cancelled"


def record(body):
    raw = body.encode("ascii")
    checksum = 0
    for byte in raw:
        checksum ^= byte
    return b"@" + raw + b"*%02X\n" % checksum


class StagePort:
    """A bounded native protocol peer, with one explicit failing stage."""

    def __init__(self, scenario, tick=.05):
        self.scenario, self.tick = scenario, tick
        self.now, self.closed, self.closes = 0., False, 0
        self.pending, self.sent = deque(), []

    def write(self, line):
        name = line[1:].split(b"*", 1)[0].decode("ascii")
        self.sent.append(name)
        if self.scenario == "partial" and name == "HELLO":
            return len(line) - 1
        if self.scenario == "idle-timeout" and name == "STOP":
            return len(line)
        if name == "HELLO":
            if self.scenario == "identity-timeout":
                return len(line)
            identity = "aabbccddeeff" if self.scenario == "mismatched" else "102030405060"
            self.pending.append(record("I,1,%s,%s,efuse6" % (identity, identity)))
            self.pending.append(record(
                "H,1,102030405060,0.4.1,1.2,4,0,scout-c5,"
                "wifi24+wifi5+compat+noled+ble+espnow+hub,US,0,idle"))
        status = "err" if self.scenario == "refuse-" + name else "ok"
        self.pending.append(record("A,1,%s,%s," % (name, status)))
        return len(line)

    def read_node_record(self):
        self.now += self.tick
        return (self.pending.popleft(), None) if self.pending else (b"", None)

    def close(self):
        self.closes += 1
        self.closed = True


@pytest.fixture
def isolated_leases(monkeypatch):
    monkeypatch.setattr(hardware, "_held", {})
    monkeypatch.setattr(hardware, "_marks", {})
    yield
    assert not hardware._held


@pytest.mark.parametrize("scenario,tick,exception,expected,sent", [
    ("refuse-STOP", .05, ValueError, companion.IDLE_FAILED, ["STOP"]),
    ("refuse-USB", .05, ValueError, companion.IDLE_FAILED, ["STOP", "USB"]),
    ("refuse-HELLO", .05, ValueError, companion.HELLO_REFUSED, ["STOP", "USB", "HELLO"]),
    ("idle-timeout", .05, OSError, companion.IDLE_FAILED, ["STOP"]),
    ("identity-timeout", .05, OSError, companion.IDENTITY_INCOMPLETE, ["STOP", "USB", "HELLO"]),
    ("identity-timeout", 0., OSError, companion.IDENTITY_INCOMPLETE, ["STOP", "USB", "HELLO"]),
    ("mismatched", .05, ValueError, companion.IDENTITY_MISMATCH, ["STOP", "USB", "HELLO"]),
    ("partial", .05, OSError, companion.COMMAND_INCOMPLETE, ["STOP", "USB", "HELLO"]),
])
def test_failed_protocol_stage_keeps_acceptance_cleanup_and_command_order(
        isolated_leases, scenario, tick, exception, expected, sent):
    raw = StagePort(scenario, tick)
    connector = companion.CompanionConnector(
        cardputer=True, enabled=True, profile=companion.CompanionProfile(accepted=True),
        monotonic=lambda: raw.now, port_factory=lambda **_: raw)
    with pytest.raises(exception):
        connector.open()
    assert connector.error == expected
    assert connector.progress_snapshot()["phase"] == "failed"
    assert raw.sent == sent and raw.closed and raw.closes == 1
    assert not hasattr(raw, "verified_hello")


def test_handshake_failure_before_port_creation_releases_only_its_leases(isolated_leases):
    opens = []
    sentinel = object()
    assert hardware.hold_port("/dev/gps-test", sentinel)

    def failed(**kwargs):
        opens.append(kwargs)
        raise OSError("Scout SYNC-2W handshake failed")

    connector = companion.CompanionConnector(
        cardputer=True, enabled=True, profile=companion.CompanionProfile(accepted=True), port_factory=failed)
    try:
        with pytest.raises(OSError, match="handshake failed"):
            connector.open()
        assert connector.error == companion.HANDSHAKE_FAILED
        assert connector.progress_snapshot()["phase"] == "failed"
        assert len(opens) == 1
        assert hardware.port_holder("/dev/gps-test") is sentinel
    finally:
        hardware.let_go_port("/dev/gps-test", sentinel)
