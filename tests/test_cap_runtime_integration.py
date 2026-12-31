"""Runtime ownership gates use injected state and fake radios, never host devices."""
from copy import deepcopy
from functools import partial
from types import SimpleNamespace

import pytest

from quartermaster.lora import sx1262
from quartermaster.nodes import scout_companion_profile, scout_companion_transport, scout_route
from quartermaster.nodes.scout_companion import CompanionProfile
from quartermaster.system import cap_runtime_state
from quartermaster.ui import lora_cap, scout_gpio
from tests import test_ui
from tests.test_lora import Chip
from tests.test_lora_header_usb import cap_for, controls


def runtime(profile, *, pending=False, blocked=False):
    return dict(runtime_profile=profile, runtime_pending=pending, blocked=blocked,
                reason='Runtime ownership must be checked' if blocked or pending else 'Runtime host verified')


@pytest.mark.parametrize('state', [runtime('scout'), runtime(None, pending=True, blocked=True),
                                 runtime('lora', blocked=True)])
def test_lora_open_refuses_other_or_unverified_runtime_owner(monkeypatch, tmp_path, state):
    chip = Chip(monkeypatch, tmp_path)
    radio = chip.radio()
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: dict(state))
    writes, modules = controls(monkeypatch, chip)
    with pytest.raises(sx1262.RadioError, match=sx1262.BUSY_ELSEWHERE):
        radio.open()
    assert writes == [] and modules == [] and not chip.sent


@pytest.mark.parametrize('state', [runtime('lora'), runtime(None, pending=True, blocked=True),
                                 runtime('scout', blocked=True)])
def test_scout_host_and_transport_refuse_lora_or_unverified_owner(monkeypatch, tmp_path, state):
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: dict(state))
    app = SimpleNamespace(cardputer=True, _top_connector_effective='auto', _top_serial_enabled=False)
    assert not scout_route.gpio_allowed(app)
    assert scout_companion_profile.approved(cardputer=True, root=tmp_path, cfg={'scout_companion_enabled': True}) is None
    assert not scout_companion_profile.host_ready(cardputer=True, root=tmp_path)[0]
    with pytest.raises(OSError, match='runtime ownership'):
        scout_companion_transport.preflight(cardputer=True, root=tmp_path)


def test_verified_lora_owner_suppresses_saved_scout_without_changing_settings(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: runtime('lora'))
    monkeypatch.setattr(test_ui, 'App', partial(test_ui.App, cap=cap, scout_profile=CompanionProfile(accepted=True)))
    app = test_ui.make_app(tmp_path, scout_companion_enabled=True, lora='auto', deep_scan=True,
                           gps_source='/dev/ttyUSB0')
    before, fix = deepcopy(app.cfg), app.gps.snapshot()
    assert app._scout_profile is None and not app.companion_top_reserved
    assert not cap.reserved and not scout_gpio.prepared(app)
    assert lora_cap.blocked(app) == ('', '')
    radio = chip.radio()
    radio.open()
    radio.close()
    assert chip.sent, 'The verified runtime LoRa path reaches the existing fake radio driver'
    assert app.cfg == before and app.gps.snapshot() == fix
    app.shutdown()


def test_verified_scout_owner_reserves_header_and_still_requires_normal_preflight(monkeypatch, tmp_path):
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: runtime('scout'))
    assert scout_route.reserved(None, {'scout_companion_enabled': False}, cardputer=True)
    assert scout_route.gpio_allowed(SimpleNamespace(cardputer=True, _top_connector_effective='auto'))
    # Runtime ownership does not substitute for the existing complete Scout host preflight.
    assert scout_companion_profile.approved(cardputer=True, root=tmp_path, cfg={}) is None


def test_unverified_runtime_reserves_header_and_reports_concrete_blocker(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: runtime(None, pending=True, blocked=True))
    monkeypatch.setattr(test_ui, 'App', partial(test_ui.App, cap=cap_for(chip)))
    app = test_ui.make_app(tmp_path)
    assert app.companion_top_reserved and app._scout_profile is None
    assert lora_cap.blocked(app) == ('runtime', 'Runtime ownership must be checked')
    assert not scout_gpio.prepared(app)
    app.shutdown()


def test_absent_runtime_marker_preserves_legacy_profile_rules(monkeypatch):
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: None)
    profile = CompanionProfile(accepted=True)
    assert scout_route.reserved(profile, {}, cardputer=True)
    assert not scout_route.reserved(None, {}, cardputer=True)
    assert not scout_route.reserved(profile, {}, cardputer=False)
