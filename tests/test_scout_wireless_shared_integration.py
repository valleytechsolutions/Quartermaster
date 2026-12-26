"""Real host ownership paths with a synthetic verified Scout port and native leaf replies.

These checks exercise host allocation and lifecycle, not GPIO timing or RF delivery.
"""

from copy import deepcopy

import pytest

from quartermaster.nodes import esp32, scout_companion, scout_recovery
from quartermaster.radio import planner
from quartermaster.system import hardware
from tests.fakes import Clock, FakeAir
from tests.test_nodes import TWO
from tests.test_scout_companion_integration import CAPS, CompanionNode, VerifiedPort
from tests.test_shared_node_integration import ALL_WIFI, adapter
from tests.test_shared_scan import Harness, INTERNAL, assert_partition


def coordination_reply(device, args, role):
    """Echo the applied synthetic native plan with a bounded current lease."""
    token, requested_boot, epoch, version, deadline = args
    boot = "12345678" if role == "air" else "87654321"
    plan = device.plan or {"version": 0, "ghz2": 1, "ghz5": 1, "ble": False}
    now_ms = int(device.clock() * 1000)
    allowed = role == "air" and requested_boot == boot and int(version) == plan["version"] and int(deadline) > now_ms
    remaining = min(10000, int(deadline) - now_ms) if allowed else 0
    device._emit("Q", "1", token, boot, epoch, str(plan["version"]), str(plan["ghz2"]), str(plan["ghz5"]),
                 str(int(plan["ble"])), device.country, role, str(int(device.running)), str(int(allowed)),
                 str(remaining), str(now_ms), seq=False)


class NativeLeaf(FakeAir):
    def _hello(self):
        self._emit("I", "1", self.node_id, self.node_id, "efuse6", seq=False)
        super()._hello()

    def _command(self, name, args):
        if name == "COORD":
            coordination_reply(self, args, "air")
        else:
            super()._command(name, args)


class NativeBridge(CompanionNode):
    def _command(self, name, args):
        if name == "COORD" and self.role == "hub":
            coordination_reply(self, args, "hub")
        elif name == "TO" and len(args) == 7 and args[1] == "COORD":
            self.hub_commands.append((name, *args))
            if args[0] not in self.admitted or len(self.queues.get(args[0], [])) >= 4:
                self._ack(name, False, "busy")
            else:
                self.queues.setdefault(args[0], []).append("#%s\n" % ",".join(args[1:]))
                self._ack(name, True, args[0])
        else:
            super()._command(name, args)


class Cluster:
    def __init__(self, monkeypatch, boards):
        self.clock, self.owner = Clock(), object()
        self.leaves = [NativeLeaf("b0b1c2d3%04x" % index, clock=self.clock, board=board,
            caps="wifi24+wifi5+wifi6+ble+espnow+coord1", firmware="1.3.3-rc1") for index, board in enumerate(boards)]
        self.device = NativeBridge(TWO, clock=self.clock, caps=CAPS, airs=self.leaves, board="scout-c5",
                                   flash_mb=4, psram_mb=0, firmware="0.4.1")
        self.port = VerifiedPort(self.device)
        connector = self.connector = scout_companion.CompanionConnector(cardputer=True, enabled=True,
            profile=scout_companion.CompanionProfile(accepted=True), monotonic=self.clock, scan_band="all")
        monkeypatch.setattr(connector, "open", lambda: self.port)
        monkeypatch.setattr(scout_recovery, "connector_factory", lambda *_: lambda cancelled: connector)
        cfg = {"country": "US", "nodes": [{"id": TWO, "name": "Scout bridge", "board": "scout-c5"}]}
        self.manager = esp32.NodeManager(cfg, allow_scout=True, threads=False, clock=self.clock)
        self.manager.connect_scout(connector)
        self.manager.set_hub(TWO, True)
        self.pump(20)
        self.manager.pair()
        self.pump(20)
        for leaf in self.leaves:
            assert self.manager.admit(leaf.node_id, leaf.board)
        self.pump(40)
        self.manager.attach(self.owner, lambda *_: None)
        internal = dict(INTERNAL, freqs=[f for f in ALL_WIFI if f < 2500])
        self.host = Harness([internal, adapter(1), adapter(2)], nodes=self.manager, owner=self.owner)

    def pump(self, count=1):
        for _ in range(count):
            self.manager.pump()

    def cycle(self):
        # The production reader drains consecutive complete records without
        # an added sleep. VerifiedPort already advances 50 ms per record.
        self.pump(10)
        self.host.now = self.clock()
        self.host.cycle()
        self.host.subject._tick()
        self.clock.advance(.1)

    def settle(self, count=None):
        expected = len(self.leaves) if count is None else count
        for _ in range(180):
            self.cycle()
            if self.host.subject.state == "active" and self.host.subject.phase == "shared" and \
                    self.host.subject.status["node_participant_count"] == expected:
                assert_partition(self.host.subject, ALL_WIFI)
                return
        raise AssertionError((self.host.subject.status, self.manager.channel_participants(self.owner)))

    def close(self):
        if hasattr(self, "host"):
            self.host.finish()
        self.manager.detach(self.owner)
        self.manager.disconnect_scout()


@pytest.fixture
def cluster(monkeypatch):
    instances = []
    def create(boards=("c5", "c3", "c6", "s3")):
        item = Cluster(monkeypatch, boards)
        instances.append(item)
        return item
    yield create
    for item in instances:
        item.close()
    hardware._held.clear()
    hardware._marks.clear()


def test_scout_bridge_and_mixed_leaf_families_share_with_usb_without_using_gps(cluster):
    gps_owner = object()
    assert hardware.hold_port("/dev/serial0", gps_owner)
    try:
        test = cluster()
        saved = deepcopy(test.manager.configured)
        test.settle()
        for _ in range(30):
            test.cycle()
            assert_partition(test.host.subject, ALL_WIFI)
            assert test.host.subject.status["node_participant_count"] == 4
        assert TWO not in test.manager.plans  # The bridge is not a local scanner.
        assert test.manager.hub()["ready"] and test.device.role == "hub"
        assert "coord1" in test.manager.hub_link.hello["capabilities"]
        assert test.manager._wireless_coord.proofs[test.manager.hub_link]["role"] == "hub"
        assert test.host.subject.status["internal_scan_independent_count"] == 1
        for leaf in test.leaves:
            link = test.manager.air[leaf.node_id]
            assert test.manager._wireless_coord.recognized(link)
            caps = test.manager.node(leaf.node_id)["capabilities"]
            assert "wifi6" not in caps and ("wifi5" in caps) == (leaf.board == "c5")
            plan = test.manager.plans[leaf.node_id]
            if leaf.board != "c5":
                assert not any(band == "5" for band, _ in planner.share_of(plan))
        assert all(f < 5925 for row in test.manager.channel_participants(test.owner) for f in row["frequencies"])
        assert test.manager.configured == saved
        assert hardware.hold_port("/dev/serial0", object()) is False
    finally:
        hardware.let_go_port("/dev/serial0", gps_owner)


def test_wireless_loss_replaces_expired_share_and_rejoin_requires_new_receipt(cluster):
    test = cluster(("c5",))
    test.settle()
    leaf, = test.leaves
    original, = test.manager.channel_participants(test.owner)
    old_receipt = test.manager._wireless_coord.proofs[test.manager.air[leaf.node_id]].copy()
    leaf.reach = False
    test.clock.advance(11)
    test.settle(count=0)
    assert original["participant_id"] not in test.host.subject.node_targets
    assert test.manager._wireless_coord.proofs[test.manager.air[leaf.node_id]]["at"] == old_receipt["at"]
    leaf.reach = True
    test.settle(count=1)
    current, = test.manager.channel_participants(test.owner)
    assert current["operational_claim"] and current["status_at"] > original["status_at"]
    assert test.host.subject.status["uncovered_channels"] == 0


def test_scout_bridge_reconnection_cannot_reuse_leaf_ownership_receipts(cluster):
    test = cluster(("c5",))
    test.settle()
    original, = test.manager.channel_participants(test.owner)
    ticket, generation = test.host.subject.ticket, test.host.subject.generation
    configured = deepcopy(test.manager.configured)
    test.manager.disconnect_scout()
    assert not test.manager.channel_participants(test.owner)
    test.device.out.clear()
    test.device._hello()
    test.port = VerifiedPort(test.device)
    test.manager.connect_scout(test.connector)
    assert not any(row["operational_claim"] for row in test.manager.channel_participants(test.owner))
    assert not test.manager.commit_channel_shares(ticket, generation, ALL_WIFI)
    test.settle()
    current, = test.manager.channel_participants(test.owner)
    assert current["participant_id"] != original["participant_id"]
    assert current["operational_claim"] and current["status_at"] > original["status_at"]
    assert test.manager.configured == configured
