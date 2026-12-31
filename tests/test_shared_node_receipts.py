"""A duplicate ACK cannot erase or extend an existing committed status receipt."""

import pytest

from tests import test_shared_scan as helpers
from tests.test_shared_scan import Nodes, radio
from tests.test_shared_node_integration import Integration

make = helpers.make


def settled(make):
    nodes = Nodes()
    owner = object()
    nodes.owner = owner
    test = make([radio(1)], nodes=nodes, owner=owner)
    nodes.clock = lambda: test.now
    test.settle()
    return test, nodes


def ack_gap(nodes):
    nodes.rows["node-1"].update(acknowledged=False, operational_claim=False, committed_ack_gap=True)


def test_duplicate_ack_gap_uses_original_committed_receipt_until_exact_ttl(make):
    test, nodes = settled(make)
    generation = test.subject.generation
    original = dict(test.subject.node_receipts["node-1"])
    ack_gap(nodes)
    for offset in (1., 5., 9.99):
        test.now = original["status_at"] + offset
        nodes.rows["node-1"]["status_at"] = test.now
        test.subject._tick()
        assert test.subject.state == "active" and test.subject.generation == generation
        assert test.subject.node_rows["node-1"] == original
        assert test.subject.node_receipts["node-1"] == original
    test.now = original["status_at"] + original["max_age_seconds"]
    nodes.rows["node-1"]["status_at"] = test.now
    test.subject._tick()
    assert test.subject.generation > generation
    assert not test.subject.node_receipts
    assert test.subject.state != "active"


def test_matching_complete_status_after_duplicate_ack_renews_receipt_normally(make):
    test, nodes = settled(make)
    original = test.subject.node_receipts["node-1"]["status_at"]
    ack_gap(nodes)
    test.now += 1
    test.subject._tick()
    assert test.subject.node_receipts["node-1"]["status_at"] == original
    test.now += 1
    nodes.rows["node-1"].update(acknowledged=True, operational_claim=True, status_at=test.now)
    test.subject._tick()
    assert test.subject.node_receipts["node-1"]["status_at"] == test.now


@pytest.mark.parametrize("change", ["idle", "refused", "invalid", "plan", "frequencies", "scope",
                                  "generation", "phase", "source", "missing", "lease", "owner", "quarantined",
                                  "unknown-gap", "false-gap"])
def test_changed_or_failed_node_bypasses_committed_receipt_grace(make, change):
    test, nodes = settled(make)
    generation = test.subject.generation
    ack_gap(nodes)
    row = nodes.rows["node-1"]
    test.now += 1
    if change == "idle":
        row["reported_state"] = "idle"
    elif change == "refused":
        row["plan_refused"] = True
    elif change == "invalid":
        row["status_valid"] = False
    elif change == "plan":
        row["plan_version"] += 1
    elif change == "frequencies":
        row["frequencies"] = row["frequencies"][:-1]
    elif change == "scope":
        row["legal_frequencies"] = row["legal_frequencies"][:-1]
    elif change == "generation":
        row["recording_generation"] += 1
    elif change == "phase":
        row["share_phase"] = "expanded"
    elif change == "source":
        row["source_id"] = "replacement"
    elif change == "missing":
        nodes.rows.clear()
    elif change == "lease":
        nodes.valid_lease = False
    elif change == "owner":
        nodes.owner = object()
    elif change == "unknown-gap":
        row.pop("committed_ack_gap")
    elif change == "false-gap":
        row["committed_ack_gap"] = False
    else:
        test.subject.suspended_nodes.add("node-1")
    test.subject._tick()
    assert test.subject.state != "active" or test.subject.retired
    assert test.subject.generation != generation or test.subject.retired
    assert not test.subject._node_fresh(test.subject.node_rows.get("node-1", {}),
                                      phase="committed", frequencies=test.subject.node_targets.get("node-1", ()))


def test_closed_controller_keeps_internal_independent_of_cached_node_receipt(make):
    test, nodes = settled(make)
    ack_gap(nodes)
    test.subject.close()
    test.subject._tick()
    assert test.subject.status["state"] == "stopped"
    assert test.subject.status["internal_scan_independent_count"] == 0
    assert nodes.released


def native_reply(system, command, ok=True, detail=""):
    link = system.scout
    device = system.wire.devices[link]
    device["seq"] += 1
    system.wire.emit(link, ["A", device["seq"], command, "ok" if ok else "error", detail])


def native_gap(system):
    system.settle()
    system.clock.now += .5
    system.host.now = system.clock()
    plan = system.manager.plans[system.scout.node_id]
    native_reply(system, "PLAN", detail=str(plan.version))
    row, = system.manager.channel_participants(system.owner)
    assert row["committed_ack_gap"] and not row["acknowledged"] and not row["operational_claim"]
    return row


def test_real_native_duplicate_plan_ack_does_not_trigger_channel_reassignment():
    system = Integration()
    try:
        row = native_gap(system)
        subject = system.host.subject
        generation = subject.generation
        original = dict(subject.node_receipts[row["participant_id"]])
        subject._tick()
        assert subject.state == "active" and subject.generation == generation
        assert subject.node_rows[row["participant_id"]] == original
        system.clock.now += .5
        system.host.now = system.clock()
        system.wire.service()
        subject._tick()
        updated, = system.manager.channel_participants(system.owner)
        assert not updated["committed_ack_gap"] and updated["operational_claim"]
        assert subject.node_receipts[row["participant_id"]]["status_at"] > original["status_at"]
    finally:
        system.close()


@pytest.mark.parametrize("fault", ["stop", "manager-error", "reported-plan", "negative-start",
                                 "negative-plan", "start-generation", "plan-generation", "expired-status",
                                 "expired-lease", "owner", "wireless", "new-plan-request", "missing-plan",
                                 "new-start-ack"])
def test_native_source_never_authorizes_grace_over_stop_error_or_wrong_evidence(monkeypatch, fault):
    system = Integration()
    try:
        row = native_gap(system)
        link, subject = system.scout, system.host.subject
        generation = subject.generation
        if fault == "stop":
            native_reply(system, "STOP")
        elif fault == "manager-error":
            monkeypatch.setattr(system.manager, "_error", lambda _: "synthetic error")
        elif fault == "reported-plan":
            link.status["plan"] += 1
        elif fault == "negative-start":
            native_reply(system, "START", ok=False)
        elif fault == "negative-plan":
            native_reply(system, "PLAN", ok=False, detail="synthetic")
        elif fault == "missing-plan":
            link._control_evidence.pop("PLAN")
        elif fault == "new-start-ack":
            native_reply(system, "START")
        elif fault == "new-plan-request":
            system.clock.now += .1
            plan = system.manager.plans[link.node_id]
            link._shared_requests["PLAN"] = (plan.version, system.manager.recording_generation, system.clock())
            system.clock.now += .1
            system.host.now = system.clock()
            native_reply(system, "PLAN", detail=str(plan.version))
        elif fault in ("start-generation", "plan-generation"):
            command = "START" if fault == "start-generation" else "PLAN"
            ack = link._control_evidence[command]
            link._control_evidence[command] = ack[:-1] + (ack[-1] + 1,)
        elif fault == "expired-status":
            system.clock.now += row["max_age_seconds"]
            system.host.now = system.clock()
        elif fault == "expired-lease":
            system.manager._shared_channels.ticket.deadline = system.clock() - .1
        elif fault == "owner":
            system.manager.owner = object()
        else:
            link.AIR = True
        latest = system.manager.channel_participants(system.owner)
        assert not any(r["committed_ack_gap"] for r in latest)
        subject._tick()
        assert subject.state != "active" or subject.retired
        assert subject.generation != generation or subject.retired
    finally:
        system.close()
