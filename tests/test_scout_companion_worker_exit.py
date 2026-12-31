"""An unexpected worker exit remains eligible for bounded Scout recovery."""

from copy import deepcopy
import threading

import pytest

from quartermaster.nodes import esp32, scout_companion, scout_companion_transport as transport
from quartermaster.nodes import scout_recovery
from quartermaster.system import hardware
from tests import test_scout_companion_integration as integration
from tests.test_nodes import TWO, node_cfg
from tests.test_scout_auto_recovery import settle
from tests.test_scout_companion_close import ExitProcess
from tests.test_scout_companion_transport import port_without_reader


companion = integration.companion


@pytest.mark.parametrize("code", [0, 1, 125, -15])
@pytest.mark.parametrize("close_first", [False, True])
def test_unexpected_exit_is_classified_before_the_delayed_reader(monkeypatch, code, close_first):
    port = port_without_reader(monkeypatch)
    port.process = process = ExitProcess(code)
    process.dead = True
    if close_first:
        port.close()
    with pytest.raises(OSError) as error:
        port.read_node_record()
    assert not isinstance(error.value, transport.ClosedByHost)
    assert port.failure_reason == "reply-interrupted"
    port.close()
    assert not port.closed_by_host and process.terminated == 0
    assert port.status_snapshot()["failure_reason"] in scout_recovery.FAILURES


@pytest.mark.parametrize("reason", ["write-interrupted", "close-interrupted"])
def test_worker_exit_preserves_an_existing_more_specific_failure(monkeypatch, reason):
    port = port_without_reader(monkeypatch)
    port.process.dead = True
    port.failure_reason = reason
    with pytest.raises(OSError):
        port.read_node_record()
    assert port.failure_reason == reason
    port.close()


def test_deliberate_clean_close_is_not_promoted_to_recoverable_failure(monkeypatch):
    port = port_without_reader(monkeypatch)
    port.close()
    with pytest.raises(transport.ClosedByHost):
        port.read_node_record()
    assert port.closed_by_host and not port.failure_reason


@pytest.mark.parametrize("hub", [False, True], ids=["scanner", "hub"])
@pytest.mark.parametrize("trigger", ["worker-exit", "node-silence"])
def test_companion_recovers_scout_role_without_replacing_activity_or_gps(companion, monkeypatch, hub, trigger):
    clock, device, leaf, first_port, connector = companion
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=clock)
    owner, received = object(), []
    recovered = []
    gps_owner, usb_owner = object(), object()
    gps_path, usb_path = "/synthetic-lc29h", "/synthetic-usb-radio"
    assert hardware.hold_port(gps_path, gps_owner)
    assert hardware.hold_port(usb_path, usb_owner)

    def factory(_connector, node_id):
        assert node_id == TWO

        def create(cancelled):
            fresh = scout_companion.CompanionConnector(cardputer=True, enabled=True,
                profile=scout_companion.CompanionProfile(accepted=True, expected_factory_id=TWO),
                monotonic=clock, scan_band="all", recovery=True, cancelled=cancelled)

            def open_verified():
                # Substitute only the already-verified hardware handshake.
                # The actual manager still has to restore role and plans.
                device.receive(esp32.command("STOP"))
                device.receive(esp32.command("USB"))
                device.out.clear()
                device._hello()
                port = integration.VerifiedPort(device)
                recovered.append(port)
                return port

            monkeypatch.setattr(fresh, "open", open_verified)
            return fresh

        return create

    monkeypatch.setattr(scout_recovery, "connector_factory", factory)
    monkeypatch.setattr(esp32.faults, "note", lambda *_: None)
    try:
        manager.connect_scout(connector)
        if hub:
            manager.set_hub(TWO, True)
            integration.pump(manager, clock)
            assert manager.pair()
            integration.pump(manager, clock)
            assert manager.admit(integration.AIR, "Recovery leaf")
        integration.pump(manager, clock)
        manager.attach(owner, lambda rows, adapter: received.extend(rows))
        integration.pump(manager, clock)
        before = deepcopy(manager.configured)
        generation, gps_source = manager.recording_generation, manager.gps_source
        old = manager.links[TWO]
        old._outbox.clear()
        if trigger == "worker-exit":
            first_port.close()
            # No reader thread runs: process.poll observes exit before EOF.
            with monkeypatch.context() as setup:
                dead_port = port_without_reader(setup, now=clock())
            dead_port.process.dead = True
            old.port = dead_port
        else:
            monkeypatch.setattr(first_port, "read_node_record", lambda: (b"", None))
            clock.advance(esp32.SILENT_SECONDS + 1)
        assert not old.pump()
        settle(manager)
        assert len(recovered) == 1 and manager.links[TWO] is not old
        assert manager.scout_recovery_status(TWO)["attempts"] == 1
        assert manager.scout_recovery_status(TWO)["state"] == "connected"
        integration.pump(manager, clock, 200)
        assert manager.owner is owner and manager.recording_generation == generation
        assert manager.configured == before and manager.gps_source == gps_source
        assert hardware.port_holder(gps_path) is gps_owner
        assert hardware.port_holder(usb_path) is usb_owner
        if hub:
            assert manager.hub()["ready"] and device.role == "hub"
            assert TWO not in manager.plans and integration.AIR in manager.plans
            assert leaf.running
        else:
            assert device.running and TWO in manager.plans
    finally:
        manager.detach(owner)
        settle(manager)
        manager.disconnect_scout()
        hardware.let_go_port(gps_path, gps_owner)
        hardware.let_go_port(usb_path, usb_owner)


@pytest.mark.parametrize("mode", ["empty-recent", "valid-status", "malformed", "identity", "protocol", "usb", "flow2"])
def test_only_verified_companion_empty_read_liveness_expiry_is_retryable(companion, monkeypatch, mode):
    clock, device, _, port, connector = companion
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=clock)
    calls = []
    try:
        manager.connect_scout(connector)
        manager.attach(object(), lambda *_: None)
        integration.pump(manager, clock)
        link = manager.links[TWO]
        link._outbox.clear()
        monkeypatch.setattr(manager._scout_recovery, "failed_link", lambda *args: calls.append(args))
        monkeypatch.setattr(port, "read_node_record", lambda: (b"", None))
        if mode == "empty-recent":
            link.heard = clock()
        elif mode == "valid-status":
            device.out.clear()
            device._emit("S", "1000", "1", "1800", "0", "0", "0",
                         str(device.plan["version"]), "180224", "run")
            line = bytes(device.out).splitlines(keepends=True)[0]
            monkeypatch.setattr(port, "read_node_record", lambda: (line, None))
            clock.advance(esp32.SILENT_SECONDS + 1)
        elif mode == "malformed":
            monkeypatch.setattr(port, "read_node_record", lambda: (b"not-a-whole-record", {"transport": transport.TRANSPORT}))
            clock.advance(esp32.SILENT_SECONDS + 1)
        elif mode == "identity":
            link._close(esp32.IDENTITY_REVIEW)
        else:
            if mode == "protocol":
                link.hello["protocol"] = "unsupported"
            else:
                link.transport = "scout-gpio-poll-v2" if mode == "flow2" else "usb"
            clock.advance(esp32.SILENT_SECONDS + 1)
        alive = link.pump()
        assert alive is (mode in ("empty-recent", "valid-status"))
        assert not calls and not getattr(link, "_scout_liveness_expired", False)
    finally:
        manager.stop()


@pytest.mark.parametrize("action", ["stop-save", "stop-manager", "role-change"])
def test_pending_silence_recovery_is_fenced_by_activity_or_role_change(companion, monkeypatch, action):
    clock, _, _, port, connector = companion
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=clock)
    entered, proceed = threading.Event(), threading.Event()
    original = manager._connect_scout

    def blocked(fresh, recovery_token=None):
        entered.set()
        assert proceed.wait(3)
        return original(fresh, recovery_token)

    owner = object()
    try:
        manager.connect_scout(connector)
        manager.attach(owner, lambda *_: None)
        integration.pump(manager, clock)
        link = manager.links[TWO]
        link._outbox.clear()
        monkeypatch.setattr(port, "read_node_record", lambda: (b"", None))
        monkeypatch.setattr(manager, "_connect_scout", blocked)
        clock.advance(esp32.SILENT_SECONDS + 1)
        assert not link.pump()
        assert entered.wait(2)
        if action == "stop-save":
            manager.detach(owner)
        elif action == "stop-manager":
            manager.stop()
        else:
            manager.set_hub(TWO, True)
        proceed.set()
        settle(manager)
        assert TWO not in manager.links
        assert not manager._scout_recovery.active()
    finally:
        proceed.set()
        settle(manager)
        manager.stop()
