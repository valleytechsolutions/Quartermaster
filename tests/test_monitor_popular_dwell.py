import time

import pytest

from quartermaster.radio import channel_priority, deepscan
from quartermaster.system import performance
from tests.test_all_listen import ALL_24, ALL_5, MultiClient, deep_for
from tests.test_deepscan import AC1200, ALFA, BUILTIN


def learned(scores):
    now = time.time()
    return channel_priority.Profile(tuple(scores), now, now)


class History:
    def __init__(self, logs, *, active):
        self.logs, self.active = logs, active
        self.profile = learned(((5180, 10), (5200, 5)))
        self.started = self.closed = False

    def start(self):
        self.started = True

    def snapshot(self):
        return self.profile

    def close(self):
        self.closed = True
        self.profile = None


def session(monkeypatch, tmp_path, mode="popular", adapters=None, **settings):
    monkeypatch.setattr(channel_priority, "History", History)
    adapters = [BUILTIN, ALFA] if adapters is None else adapters
    client = MultiClient(adapters)
    deep = deep_for(client, adapters, deep_scan_all="usb", wifi_channel_priority=mode, **settings)
    active = lambda path: path == tmp_path / "active.wigle.csv"
    deep.configure_channel_history(tmp_path, active=active)
    deep.plan_roles(adapters)
    deep.start(lambda networks, adapter: None)
    return deep, client, active


def weighted(client):
    return {freq for steps in client.plans.values() for freq, _, dwell in steps if dwell > deepscan.LOOK6}


def test_popular_monitor_uses_learned_history_without_adding_or_losing_channels(monkeypatch, tmp_path):
    deep, client, active = session(monkeypatch, tmp_path)
    try:
        assert weighted(client) == {5180, 5200}
        assert deep._channel_history.started and deep._channel_history.active is active
        assert deep._channel_history.active(tmp_path / "active.wigle.csv")
        assert all(dwell in (150, 250) for steps in client.plans.values() for _, _, dwell in steps)
        assert deep.status()["dwell_policy"] == "independent-popular"
        assert deep.status()["dwell_weighted_channels"] == 2
        for _ in range(4):
            deep._send_plan()
            frequencies = [freq for steps in client.plans.values() for freq, _, _ in steps]
            assert len(frequencies) == len(set(frequencies))
            assert set(ALL_24 + ALL_5) <= set(frequencies)
    finally:
        history = deep._channel_history
        deep.stop()
    assert history.closed
    assert deep._monitor_preferences() == ((), ())


def test_missing_or_stale_history_removes_prior_extra_dwell(monkeypatch, tmp_path):
    deep, client, _ = session(monkeypatch, tmp_path)
    try:
        assert weighted(client)
        deep._channel_history.profile = None
        deep._send_plan()
        assert not weighted(client)
        deep._channel_history.profile = channel_priority.Profile(((5180, 10),), 0, 0)
        deep._send_plan()
        assert not weighted(client)
    finally:
        deep.stop()


@pytest.mark.parametrize("mode", ("auto", "invalid", None))
def test_auto_and_other_modes_never_start_history_or_change_dwell(monkeypatch, tmp_path, mode):
    deep, client, _ = session(monkeypatch, tmp_path, mode)
    try:
        assert deep._channel_history is None
        assert not weighted(client)
        assert deep.status()["dwell_policy"] == "unchanged"
    finally:
        deep.stop()


@pytest.mark.parametrize("settings", ({"deep_scan": False}, {"deep_scan": "debug"},
                                     {"deep_scan_all": "auto"}, {"deep_scan_adapter": "wlan1"}))
def test_monitor_off_debug_and_legacy_plans_do_not_enable_history(tmp_path, settings):
    cfg = dict(deep_scan=True, deep_scan_all="usb", wifi_channel_priority="popular")
    cfg.update(settings)
    deep = deepscan.DeepScan(cfg)
    deep.configure_channel_history(tmp_path)
    assert deep._channel_history is None


def test_mixed_mode_requires_two_listeners_and_keeps_one_weighted_listener(monkeypatch, tmp_path):
    deep, client, _ = session(monkeypatch, tmp_path, "coordinated")
    try:
        assert not weighted(client)
    finally:
        deep.stop()
    deep, client, _ = session(monkeypatch, tmp_path, "coordinated", [BUILTIN, ALFA, AC1200])
    try:
        chosen = deep._dwell_listener
        assert chosen is not None
        for _ in range(4):
            deep._send_plan()
            assert deep._dwell_listener == chosen
            assert all(vif == chosen for vif, steps in client.plans.items() if
                       any(dwell > deepscan.LOOK6 for _, _, dwell in steps))
    finally:
        deep.stop()


def test_reported_slow_cycle_disables_weighting_for_that_listener(monkeypatch, tmp_path):
    deep, client, _ = session(monkeypatch, tmp_path)
    request = client.request

    def slow(cmd, **args):
        result = request(cmd, **args)
        return dict(result, cycle_ms=20000) if cmd == "hop_plan" else result

    try:
        client.request = slow
        deep._send_plan()
        deep._send_plan()
        assert not weighted(client)
    finally:
        deep.stop()


def test_history_does_not_start_without_an_eligible_monitor(monkeypatch, tmp_path):
    deep, client, _ = session(monkeypatch, tmp_path, adapters=[BUILTIN])
    try:
        assert not deep._channel_history.started
        assert not client.plans
    finally:
        deep.stop()


def test_full_plan_budget_keeps_overflow_fair_and_channels_owned_once():
    frequencies = tuple(range(5955, 7056, 5))
    radios = [("a", ("6",), frequencies), ("b", ("6",), frequencies)]
    baseline, popular = deepscan.FullBandPlan(radios=radios), deepscan.FullBandPlan(radios=radios)
    covered = set()
    for _ in range(8):
        ordinary = baseline.build_all()
        plans = popular.build_all(frequencies, ("a", "b"))
        found = []
        for vif, steps in plans.items():
            assert [freq for freq, _ in steps] == [freq for freq, _ in ordinary[vif]]
            assert len(steps) <= 64
            assert sum(dwell + deepscan.SWITCH_MS for _, dwell in steps) <= deepscan.MONITOR_CYCLE_MS
            assert sum(dwell - deepscan.LOOK6 for _, dwell in steps) <= deepscan.POPULAR_EXTRA_MS
            assert all(150 <= dwell <= 250 for _, dwell in steps)
            found.extend(freq for freq, _ in steps)
        assert len(found) == len(set(found))
        covered.update(found)
    assert covered == set(frequencies)


def test_extra_budget_rotates_without_creating_visits_or_using_live_packet_rates():
    frequencies = tuple(range(5180, 5260, 5))
    plan = deepscan.FullBandPlan(radios=[("a", ("5",), frequencies)])
    boosted = set()
    for _ in frequencies:
        plan.heard({5260: 100000})
        steps = plan.build_all(frequencies, ("a",))["a"]
        assert {freq for freq, _ in steps} == set(frequencies)
        assert sum(dwell - 150 for _, dwell in steps) == 600
        boosted.update(freq for freq, dwell in steps if dwell > 150)
    assert boosted == set(frequencies)


def test_diagnostic_independent_plan_stays_unweighted():
    frequencies = (5180, 5200, 5220)
    plan = deepscan.FullBandPlan(radios=[("a", ("5",), frequencies)], independent=True)
    assert plan.build_all(frequencies, ("a",))["a"] == [(freq, 150) for freq in frequencies]


def test_monitor_diagnostic_export_reports_only_bounded_dwell_metadata():
    status = dict(dwell_policy="independent-popular", dwell_weighted_channels=3,
                  dwell_cycle_budget_ms=12000, learned_frequencies=[5180], raw_identity="private")
    found = performance.monitor_snapshot(status)
    assert found["dwell_policy"] == "independent-popular"
    assert found["dwell_weighted_channels"] == 3
    assert found["dwell_cycle_budget_ms"] == 12000
    assert "learned_frequencies" not in found and "raw_identity" not in found
    assert "dwell_policy" not in performance.monitor_snapshot({})


@pytest.mark.parametrize("key,bad", (("dwell_policy", "shared"), ("dwell_policy", []),
                                  ("dwell_weighted_channels", True), ("dwell_weighted_channels", 385),
                                  ("dwell_weighted_channels", -1), ("dwell_cycle_budget_ms", 12001),
                                  ("dwell_cycle_budget_ms", 12000.0)))
def test_invalid_dwell_metadata_is_not_exported_and_saved_reports_reject_it(key, bad):
    assert key not in performance.monitor_snapshot({key: bad})
    with pytest.raises(ValueError):
        performance._report({"schema": 1, "monitor": {key: bad}})
