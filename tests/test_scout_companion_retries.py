"""Companion reconnects are spread out, so a board that stays slow for a minute or two gets Scout back."""

import pytest

from quartermaster.nodes import esp32, scout_companion, scout_recovery
from tests import test_scout_companion_integration as integration
from tests.test_nodes import TWO, node_cfg
from tests.test_scout_auto_recovery import settle

companion = integration.companion


@pytest.fixture
def drive(companion, monkeypatch):
    """A recording with a connected Scout. `outcomes` says how each reconnect ends: an error, or None to succeed."""
    clock, device, _, first_port, connector = companion
    outcomes, opened, noted, waits = [], [], [], []

    def factory(_connector, _node_id):
        def create(cancelled):
            fresh = scout_companion.CompanionConnector(
                cardputer=True, enabled=True, monotonic=clock, scan_band="all", recovery=True, cancelled=cancelled,
                profile=scout_companion.CompanionProfile(accepted=True, expected_factory_id=TWO))

            def open_port():
                outcome = outcomes[len(opened)]
                opened.append(fresh)
                if outcome is not None:
                    raise outcome
                device.receive(esp32.command("STOP"))
                device.receive(esp32.command("USB"))
                device.out.clear()
                device._hello()
                return integration.VerifiedPort(device)

            monkeypatch.setattr(fresh, "open", open_port)
            return fresh

        return create

    monkeypatch.setattr(scout_recovery, "connector_factory", factory)
    monkeypatch.setattr(scout_recovery.faults, "note", noted.append)
    real_wait = scout_recovery.threading.Event.wait

    def quick(event, timeout=None):
        if threading_name() == "scout-recovery" and timeout is not None:
            waits.append(timeout)
            return event.is_set()
        return real_wait(event, timeout)

    def threading_name():
        return scout_recovery.threading.current_thread().name

    monkeypatch.setattr(scout_recovery.threading.Event, "wait", quick)
    manager = esp32.NodeManager(node_cfg(TWO), allow_scout=True, threads=False, clock=clock)
    manager.connect_scout(connector)
    owner = object()
    manager.attach(owner, lambda *_: None)
    integration.pump(manager, clock)

    def drop():
        link = manager.links[TWO]
        link._outbox.clear()
        link.port.failed = True
        assert not link.pump()
        settle(manager)

    yield manager, outcomes, opened, noted, waits, drop
    manager.detach(owner)
    settle(manager)
    manager.disconnect_scout()


def test_scout_returns_after_more_failures_than_the_old_limit_allowed(drive):
    manager, outcomes, opened, noted, waits, drop = drive
    outcomes += [OSError("busy"), OSError("busy"), OSError("busy"), None]
    drop()
    status = manager.scout_recovery_status(TWO)
    assert status["state"] == "connected" and status["attempts"] == 4 and status["max_attempts"] == 5
    assert TWO in manager.links and noted.count("Scout reconnect") == 3
    assert waits == [0.0, 5.0, 30.0, 60.0]


def test_attempts_stay_bounded_when_scout_never_answers(drive):
    manager, outcomes, opened, noted, waits, drop = drive
    outcomes += [OSError("gone")] * 9
    drop()
    assert manager.scout_recovery_status(TWO)["state"] == "failed"
    assert len(opened) == 5 and TWO not in manager.links


def test_a_wrong_device_is_not_tried_again(drive):
    manager, outcomes, opened, noted, waits, drop = drive
    outcomes += [ValueError("identity"), None]
    drop()
    status = manager.scout_recovery_status(TWO)
    assert status["state"] == "failed" and status["failure_category"] == "verification"
    assert len(opened) == 1 and noted.count("Scout reconnect") == 1
