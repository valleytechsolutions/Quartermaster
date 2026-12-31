"""Bluetooth health reports are bounded and local reception alone refreshes health."""

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from quartermaster.modes import engine, recon_engine
from quartermaster.system.bluetooth_health import DiscoveryHealth, HEALTH_STATES, RESTART_LIMIT, snapshot
from quartermaster.system import performance


VALID = {"state": "quiet", "quiet_seconds": 75.123456, "restarts": 2, "failed_restarts": 1,
         "discovery_active": True}
PLAIN = {"address": "02:11:22:33:44:55", "address_type": 1, "name": "", "rssi": -62,
         "manufacturer": {65534: b"first"}, "service_data": {}, "uuids": []}
LATER = dict(PLAIN, service_data={"180f": b"later"})


@pytest.mark.parametrize("state", sorted(HEALTH_STATES))
def test_health_snapshot_accepts_only_fixed_states_and_drops_identifying_fields(state):
    raw = dict(VALID, state=state, adapter="/org/bluez/hci0", address="private-controller-address",
               identity=("private-path", "private-address"), devices=[PLAIN], error="private-error")
    before = deepcopy(raw)
    assert snapshot(raw) == dict(VALID, state=state, quiet_seconds=75.123)
    assert raw == before
    assert "private" not in json.dumps(snapshot(raw))


@pytest.mark.parametrize("state", [None, True, 1, "", "private-error", [], {}, {"quiet"}])
def test_health_snapshot_rejects_malformed_and_unhashable_states(state):
    assert snapshot(dict(VALID, state=state)) is None


@pytest.mark.parametrize("raw", [None, [], (), "quiet", True, 1, {}])
def test_health_snapshot_rejects_malformed_root_values(raw):
    assert snapshot(raw) is None


@pytest.mark.parametrize("key", ["restarts", "failed_restarts"])
@pytest.mark.parametrize("value", [None, True, False, -1, RESTART_LIMIT + 1, 1.0, "1", [], {}, float("inf")])
def test_health_snapshot_rejects_invalid_or_out_of_budget_counts(key, value):
    assert snapshot(dict(VALID, **{key: value})) is None


def test_health_snapshot_rejects_more_failures_than_attempts():
    assert snapshot(dict(VALID, restarts=1, failed_restarts=2)) is None
    assert snapshot(dict(VALID, restarts=0, failed_restarts=0)) is not None
    assert snapshot(dict(VALID, restarts=RESTART_LIMIT, failed_restarts=RESTART_LIMIT)) is not None


@pytest.mark.parametrize("value", [None, True, False, -1, float("nan"), float("inf"), -float("inf"),
                                   "60", [], {}, pytest.param(10 ** 1000, id="oversized-integer")])
def test_health_snapshot_rejects_invalid_or_nonfinite_quiet_time_without_raising(value):
    assert snapshot(dict(VALID, quiet_seconds=value)) is None


@pytest.mark.parametrize("value", [None, 0, 1, "true", [], {}])
def test_health_snapshot_omits_non_boolean_discovery_flags(value):
    found = snapshot(dict(VALID, discovery_active=value))
    assert found == {key: item for key, item in snapshot(VALID).items() if key != "discovery_active"}


@pytest.fixture
def diagnostics_module(monkeypatch):
    from quartermaster.system import diagnostics
    monkeypatch.setattr(diagnostics.resource, "getrusage", lambda _: SimpleNamespace(ru_maxrss=2048))
    monkeypatch.setattr(diagnostics.faults, "counts", lambda: {})
    return diagnostics


def report_source(status, state):
    return SimpleNamespace(state=state, ble=SimpleNamespace(recovery_status=lambda: status),
                           performance=SimpleNamespace(snapshot=lambda: {"schema": 1}), deep=None)


@pytest.mark.parametrize("kind", ["drive", "recon"])
def test_diagnostics_collects_only_sanitized_bluetooth_health(diagnostics_module, kind):
    raw = dict(VALID, address="private-address", identity=["private-path"], error="private-error")
    source = report_source(raw, "running")
    found = diagnostics_module.collect({}, [], **{kind: source})
    assert found["bluetooth_recovery"] == snapshot(VALID)
    assert "private" not in json.dumps(found)


def test_diagnostics_prefers_the_active_mode_health(diagnostics_module):
    stopped = report_source(dict(VALID, state="stopped", discovery_active=False), "stopped")
    running = report_source(dict(VALID, state="listening", quiet_seconds=2), "running")
    found = diagnostics_module.collect({}, [], drive=stopped, recon=running)
    assert found["bluetooth_recovery"] == snapshot(running.ble.recovery_status())
    running.state = "stopped"
    stopped.state = "running"
    found = diagnostics_module.collect({}, [], drive=stopped, recon=running)
    assert found["bluetooth_recovery"] == snapshot(stopped.ble.recovery_status())


@pytest.mark.parametrize("raw", [None, {}, dict(VALID, state=[]), dict(VALID, restarts=-1),
                                 dict(VALID, quiet_seconds=float("nan"))])
def test_invalid_optional_health_is_omitted_from_diagnostics(diagnostics_module, raw):
    found = diagnostics_module.collect({}, [], recon=report_source(raw, "running"))
    assert "bluetooth_recovery" not in found
    assert found["schema"] == 1


def test_performance_report_keeps_sanitized_health_through_disk_read(tmp_path):
    log = tmp_path / "quartermaster_20261227-000000.wigle.csv"
    raw = {"schema": 1, "seconds": 80, "rows": 4,
           "bluetooth_recovery": dict(VALID, identity="private-controller", address="private-address")}
    performance.path_for(log).write_text(json.dumps(raw), encoding="utf-8")
    found = performance.read(log)
    assert found == {"schema": 1, "seconds": 80, "rows": 4, "bluetooth_recovery": snapshot(VALID)}
    assert "private" not in json.dumps(found)


@pytest.mark.parametrize("raw", [dict(VALID, state={}), dict(VALID, restarts=100),
                                 dict(VALID, quiet_seconds=float("inf"))])
def test_invalid_health_does_not_discard_other_performance_measurements(raw):
    assert performance._report({"schema": 1, "rows": 7, "bluetooth_recovery": raw}) == {"schema": 1, "rows": 7}


class BatchScanner:
    """Deliver snapshots and measure actual loop calls into the real health policy."""

    def __init__(self, batches):
        self.batches = batches
        self.index = 0
        self.now = 0.0
        self.observations = []
        self.health = DiscoveryHealth(clock=lambda: self.now)
        self.health.begin("synthetic-local-controller")

    def scan(self):
        self.now, batch = self.batches[self.index]
        self.index += 1
        return deepcopy(batch)

    def observed(self):
        self.observations.append(self.index)
        self.health.observed()

    def recovery_status(self):
        return dict(self.health.status(), discovery_active=True)


class PollSession:
    def __init__(self, scanner):
        self.scanner = scanner
        self.finished = False
        self.statuses = []

    def is_set(self):
        return self.finished

    def wait(self, _seconds):
        self.statuses.append(self.scanner.health.status())
        self.finished = self.scanner.index == len(self.scanner.batches)
        return self.finished


def mode_for(kind, root, scanner, cfg=None):
    settings = {"ble_interval": 1, "drive_alerts": False, "recon_sound": False}
    settings.update(cfg or {})
    gps = SimpleNamespace(snapshot=lambda: {"valid": False})
    if kind == "wardrive":
        return engine.Wardrive(settings, gps, root=root, adapters=[], ble=scanner, clock=lambda: 1_800_000_000,
                               alerts=None, deep=None, guard=None)
    return recon_engine.Recon(settings, gps, root=root, adapters=[], ble=scanner, clock=lambda: 1_800_000_000,
                              sound=SimpleNamespace(), deep=None)


@pytest.mark.parametrize("kind", ["wardrive", "recon"])
def test_real_mode_loop_refreshes_health_only_for_fresh_local_observations(tmp_path, kind):
    scanner = BatchScanner([(10, [PLAIN]), (20, [PLAIN]), (30, [LATER]), (40, [LATER])])
    mode = mode_for(kind, tmp_path, scanner)
    mode._stop = session = PollSession(scanner)
    mode._ble_loop()
    assert scanner.observations == [1, 3]
    assert [status["quiet_seconds"] for status in session.statuses] == [0, 10, 0, 10]
    assert not getattr(mode, "ble_error", "") and not getattr(mode, "errors", {})
    if kind == "recon":
        assert mode.counters["observations"] == 2
        assert mode.devices[("ble", PLAIN["address"])]["count"] == 2
    else:
        assert mode.tracker.devices[("BLE", PLAIN["address"])].sightings == 2


@pytest.mark.parametrize("cfg", [{"min_rssi": -40}, {"ble_random": False},
                                 {"min_rssi": -40, "ble_random": False}])
def test_wardrive_recording_filters_do_not_hide_fresh_local_radio_health(tmp_path, cfg):
    scanner = BatchScanner([(10, [PLAIN]), (20, [PLAIN]), (30, [LATER])])
    mode = mode_for("wardrive", tmp_path, scanner, cfg)
    mode._stop = PollSession(scanner)
    mode._ble_loop()
    assert scanner.observations == [1, 3]
    assert not mode.tracker.devices
    assert mode.rows == 0


def test_waiting_for_gps_still_refreshes_local_bluetooth_health(tmp_path):
    scanner = BatchScanner([(10, [PLAIN]), (20, [PLAIN]), (30, [LATER])])
    mode = mode_for("wardrive", tmp_path, scanner)
    mode.waiting = True
    mode._stop = PollSession(scanner)
    mode._ble_loop()
    assert scanner.observations == [1, 3]
    assert not mode.tracker.devices and mode.waiting


def test_recon_display_and_category_filters_do_not_hide_radio_health(tmp_path):
    scanner = BatchScanner([(10, [PLAIN]), (20, [PLAIN]), (30, [LATER])])
    mode = mode_for("recon", tmp_path, scanner, {"recon_categories": [], "recon_display_min": "high"})
    mode._stop = PollSession(scanner)
    mode._ble_loop()
    assert scanner.observations == [1, 3]
    assert mode.counters["observations"] == 2
    assert not mode.alerts and mode.counters["logged"] == 0


@pytest.mark.parametrize("kind", ["wardrive", "recon"])
def test_node_bluetooth_never_refreshes_host_controller_health(tmp_path, kind):
    scanner = BatchScanner([])
    mode = mode_for(kind, tmp_path, scanner)
    scanner.now = 70
    mode._node_ble([PLAIN])
    scanner.now = 80
    mode._node_ble([LATER])
    assert scanner.observations == []
    assert scanner.recovery_status()["quiet_seconds"] == 80
    assert scanner.recovery_status()["state"] == "quiet"
    if kind == "recon":
        assert mode.counters["observations"] == 2
    else:
        assert mode.tracker.devices[("BLE", PLAIN["address"])].sightings == 2


def test_wardrive_live_performance_includes_sanitized_health_without_identity(tmp_path):
    scanner = BatchScanner([])
    scanner.recovery_status = lambda: dict(VALID, identity="private-controller", address="private-address")
    mode = mode_for("wardrive", tmp_path, scanner)
    found = mode.performance_status()
    assert found["bluetooth_recovery"] == snapshot(VALID)
    assert "private" not in json.dumps(found)
