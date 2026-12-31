"""Quiet Bluetooth reception permits bounded session renewal without declaring a fault."""

from types import SimpleNamespace

import pytest

from quartermaster.system.bluetooth_health import DiscoveryHealth, HEALTH_STATES, RESTART_LIMIT


@pytest.fixture
def health():
    now, active = [0.0], [True]
    policy = DiscoveryHealth(clock=lambda: now[0], active=lambda: active[0])
    return SimpleNamespace(policy=policy, now=now, active=active)


def test_quiet_reception_permits_one_renewal_and_never_a_loop(health):
    policy = health.policy
    assert policy.begin("selected-controller")
    health.now[0] = 59.9
    assert not policy.quiet_due()
    health.now[0] = 60
    assert policy.quiet_due()
    assert policy.status() == {"state": "restarting", "quiet_seconds": 60,
                               "restarts": 1, "failed_restarts": 0}
    assert not policy.quiet_due()
    policy.restarted(True)
    for at in (61, 360, 3600, 86400):
        health.now[0] = at
        assert policy.status()["state"] == "quiet"
        assert not policy.quiet_due()
    assert policy.status()["restarts"] == 1


def test_fresh_observation_rearms_a_stretch_but_preserves_cooldown(health):
    policy = health.policy
    policy.begin("controller")
    health.now[0] = 60
    assert policy.quiet_due()
    policy.restarted(True)
    health.now[0] = 61
    policy.observed()
    assert policy.status()["state"] == "listening"
    health.now[0] = 359.9
    assert not policy.quiet_due()
    health.now[0] = 360
    assert policy.quiet_due()
    assert policy.status()["restarts"] == 2


def test_fresh_reception_postpones_renewal_without_a_device_cache(health):
    policy = health.policy
    policy.begin("controller")
    for at in (50, 100, 150):
        health.now[0] = at
        policy.observed()
        assert not policy.quiet_due()
    health.now[0] = 209.9
    assert not policy.quiet_due()
    health.now[0] = 210
    assert policy.quiet_due()


def test_session_budget_survives_fresh_reception_and_reopening(health):
    policy = health.policy
    policy.begin("controller")
    for attempt in range(RESTART_LIMIT):
        health.now[0] = 60 + 300 * attempt
        assert policy.begin("controller")
        assert policy.quiet_due()
        policy.restarted(True)
        health.now[0] += 1
        policy.observed()
    health.now[0] = 10000
    assert policy.begin("controller")
    assert not policy.quiet_due()
    assert policy.status()["state"] == "limited"
    assert policy.status()["restarts"] == RESTART_LIMIT


def test_identity_change_preserves_cooldown_and_total_attempts(health):
    policy = health.policy
    policy.begin("first")
    health.now[0] = 60
    assert policy.quiet_due()
    policy.restarted(True)
    health.now[0] = 70
    policy.begin("second")
    assert policy.status()["quiet_seconds"] == 0
    assert policy.status()["restarts"] == 1
    health.now[0] = 130
    assert not policy.quiet_due()
    health.now[0] = 360
    assert policy.quiet_due()
    assert policy.status()["restarts"] == 2


def test_failed_renewal_is_counted_once_and_does_not_retry_quiet(health):
    policy = health.policy
    policy.begin("controller")
    health.now[0] = 60
    assert policy.quiet_due()
    policy.restarted(False)
    policy.restarted(False)
    assert policy.status() == {"state": "restart_failed", "quiet_seconds": 60,
                               "restarts": 1, "failed_restarts": 1}
    health.now[0] = 1000
    assert not policy.quiet_due()
    policy.begin("controller")
    assert not policy.quiet_due()
    policy.observed()
    assert policy.status()["state"] == "listening"
    assert policy.status()["failed_restarts"] == 1


def test_only_close_then_begin_replenishes_the_session_budget(health):
    policy = health.policy
    policy.begin("controller")
    health.now[0] = 60
    assert policy.quiet_due()
    policy.restarted(False)
    policy.close()
    assert policy.status() == {"state": "stopped", "quiet_seconds": 0,
                               "restarts": 1, "failed_restarts": 1}
    health.now[0] = 70
    policy.begin("controller")
    assert policy.status() == {"state": "listening", "quiet_seconds": 0,
                               "restarts": 0, "failed_restarts": 0}
    health.now[0] = 130
    assert policy.quiet_due()


def test_stopped_session_cannot_consume_a_renewal_or_receive_late_observations(health):
    policy = health.policy
    policy.begin("controller")
    health.now[0] = 60
    health.active[0] = False
    assert not policy.quiet_due()
    assert not policy.begin("other")
    policy.observed()
    assert policy.status() == {"state": "stopped", "quiet_seconds": 60,
                               "restarts": 0, "failed_restarts": 0}
    policy.close()
    health.active[0] = True
    policy.observed()
    assert not policy.quiet_due()
    assert policy.status()["state"] == "stopped"


def test_observation_during_pending_renewal_does_not_rearm_a_stretch(health):
    policy = health.policy
    policy.begin("controller")
    health.now[0] = 60
    assert policy.quiet_due()
    policy.observed()
    policy.restarted(True)
    health.now[0] = 1000
    assert not policy.quiet_due()


def test_status_has_only_fixed_state_and_numeric_fields(health):
    policy = health.policy
    assert policy.status() == {"state": "idle", "quiet_seconds": 0,
                               "restarts": 0, "failed_restarts": 0}
    for action in (lambda: policy.begin("private-controller-identity"), policy.observed, policy.close):
        action()
        status = policy.status()
        assert status["state"] in HEALTH_STATES
        assert set(status) == {"state", "quiet_seconds", "restarts", "failed_restarts"}
        assert all(isinstance(value, (int, float)) for key, value in status.items() if key != "state")
