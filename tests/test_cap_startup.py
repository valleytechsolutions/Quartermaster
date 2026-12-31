"""Fresh boots leave optional caps passive while independent resources work."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quartermaster import __main__ as entry
from quartermaster.system import cap_startup, cap_preference_state, cap_profile_client as client


@pytest.fixture(autouse=True)
def isolated_startup(monkeypatch):
    monkeypatch.setattr(cap_startup, '_startup_failure', '')
    monkeypatch.delenv(client.NOTICE, raising=False)
    monkeypatch.setattr(entry.os, 'umask', lambda _: None)


def preference(*, ready=False, pending=False, target='lora'):
    return dict(preference_enabled=True, remembered_profile=target,
                startup_restore_needed=not ready and not pending, preference_pending=pending,
                blocked=not ready, preference_reason='Saved LoRa selection needs restoration' if not ready else '')


def test_no_preference_never_launches_helper(monkeypatch):
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: None)
    monkeypatch.setattr(client, 'handoff', lambda **_: pytest.fail('No opt-in'))
    assert cap_startup.begin() == '' and cap_startup.header_reason() == ''


@pytest.mark.parametrize('probe', [False, True])
@pytest.mark.parametrize('target', ['scout', 'lora'])
def test_fresh_boot_waits_for_fitted_cap_without_helper(monkeypatch, probe, target):
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference(target=target))
    monkeypatch.setattr(client, 'handoff', lambda **_: pytest.fail('Startup must not change header ownership'))
    assert cap_startup.begin(probe=probe) == cap_startup.CONFIRM_FITTED
    assert cap_startup.header_reason() == cap_startup.CONFIRM_FITTED


def test_verified_current_boot_is_not_restored_again(monkeypatch):
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference(ready=True))
    monkeypatch.setattr(client, 'handoff', lambda **_: pytest.fail('Already applied'))
    assert cap_startup.begin() == ''


@pytest.mark.parametrize('notice', ['{}', 'invalid', '{"requested_action":"restore"}'])
def test_any_previous_result_prevents_retry_loop(monkeypatch, notice):
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference())
    monkeypatch.setenv(client.NOTICE, notice)
    monkeypatch.setattr(client, 'handoff', lambda **_: pytest.fail('Must not retry an uncertain result'))
    assert cap_startup.begin()
    assert client.NOTICE in client.os.environ, 'The UI must still show the last outcome'


def test_interrupted_preference_needs_explicit_choice(monkeypatch):
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference(pending=True))
    monkeypatch.setattr(client, 'handoff', lambda **_: pytest.fail('Pending intent cannot auto retry'))
    assert cap_startup.begin()


def test_success_notice_cannot_override_unrestored_durable_choice(monkeypatch):
    import json
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference())
    result = dict(client.failure(), ready=True, blocked=False, requested_action='restore')
    monkeypatch.setenv(client.NOTICE, json.dumps(result))
    monkeypatch.setattr(client, 'handoff', lambda **_: pytest.fail('A preceding result suppresses another attempt'))
    assert cap_startup.begin() and cap_startup.header_reason()


def test_fresh_boot_does_not_need_a_handoff_to_present_the_choice(monkeypatch):
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference())
    def unavailable(**_):
        raise OSError('private command error')
    monkeypatch.setattr(client, 'handoff', unavailable)
    assert cap_startup.begin() == cap_startup.CONFIRM_FITTED


@pytest.mark.parametrize('target,index,chosen', [('scout', 0, 'scout'), ('lora', 1, 'lora'),
                                                ('scout', 0, 'lora'), ('lora', 1, 'scout')])
def test_new_boot_opens_home_and_explicit_switch_keeps_remembered_choice(tmp_path, monkeypatch, drawn,
                                                                      target, index, chosen):
    from tests.test_ui import make_app, screen_text, press
    from quartermaster.ui.cap_switch import CapSwitch
    from quartermaster.ui.screens import Home
    from quartermaster.ui.screens.dialogs import Confirm
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference(target=target))
    monkeypatch.setattr(client, 'handoff', lambda **_: pytest.fail('No automatic header action'))
    assert cap_startup.begin() == cap_startup.CONFIRM_FITTED
    app = make_app(tmp_path, auto_start=True, deep_scan=True, gps_source='/dev/ttyUSB0')
    before = deepcopy(app.cfg)
    requests, starts = [], []
    app.start_wardrive = lambda **kwargs: starts.append(kwargs)
    app.cap_profile_request = requests.append
    app.cap_profile_status = lambda **_: dict(runtime_supported=True, can_remember=True,
        blocked=False, active_profile='scout', prepared_profile='scout', remembered_profile=target,
        preference_enabled=True, startup_restore_needed=True, runtime_pending=False, preference_pending=False)
    assert isinstance(app.screen, Home), 'An inactive optional cap must not force a startup dialog'
    app.booted()
    assert starts == [dict(ask=False)]
    assert app.companion_top_reserved and not app.gps.allow_uart
    app.push(CapSwitch(app._cap_remembered_profile))
    assert app.screen.index == index
    text = ' '.join(screen_text(app, drawn).split())
    assert 'Host now Paused' in text and 'Continue without cap' in text and 'Last ' not in text
    if target == chosen == 'lora':
        app.compose().save(tmp_path / 'cap-switch-paused.png')
    press(app, 'R')
    assert requests == []
    if chosen != target:
        press(app, 'DOWN' if chosen == 'lora' else 'UP')
    press(app, 'ENTER')
    assert isinstance(app.screen, Confirm) and requests == []
    press(app, 'Y')
    assert requests == [chosen] and app.cfg == before and app.cfg['auto_start']
    app.shutdown()


def test_same_boot_verified_owner_keeps_auto_start_behavior(tmp_path, monkeypatch):
    from tests.test_ui import make_app
    from quartermaster.system import cap_runtime_state
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference(ready=True))
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: dict(
        runtime_profile='lora', runtime_pending=False, blocked=False))
    assert cap_startup.begin() == ''
    app = make_app(tmp_path, auto_start=True)
    calls = []
    app.start_wardrive = lambda **kwargs: calls.append(kwargs)
    app.booted()
    assert calls == [dict(ask=False)] and app.cfg['auto_start']
    app.shutdown()


def test_normal_home_startup_cannot_probe_paused_header_or_connect_scout(tmp_path, monkeypatch):
    from tests.test_ui import make_app
    from quartermaster.nodes import scout_companion
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference())
    assert cap_startup.begin() == cap_startup.CONFIRM_FITTED
    app = make_app(tmp_path, auto_start=True, lora=True, scout_companion_enabled=True)
    cap = app.cap.cap
    assert cap.reserved and not app.gps.allow_uart and app._scout_profile is None
    cap.radio_class = lambda *a, **k: pytest.fail('Header radio must not be opened')
    app.top_usb.switch = lambda *_: pytest.fail('Header mux must not change')
    monkeypatch.setattr(scout_companion, 'CompanionConnector', lambda *a, **k:
                        pytest.fail('Scout handshake must not start'))
    monkeypatch.setattr(app.hw, 'start', lambda: None)
    monkeypatch.setattr(app.nodes, 'start', lambda: None)
    monkeypatch.setattr(app.wifi_names, 'start', lambda: None)
    monkeypatch.setattr(app, 'finish_last', lambda: None)
    app.running = False
    app.run()
    assert cap._thread is None and app._scout_auto_worker is None
    assert app.cfg['auto_start'] and app.cfg['lora'] and app.cfg['scout_companion_enabled']


def test_expected_pause_home_notice_and_hardware_action_preserve_preferences(tmp_path, monkeypatch, drawn):
    from tests.test_ui import make_app, press
    from quartermaster.ui.screens import Home, Hardware
    from quartermaster.ui.cap_switch import CapSwitch
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference())
    app = make_app(tmp_path, fix=dict(valid=False, source='none'), auto_start=False, deep_scan=True)
    app.hw.gps_ports = []
    before = deepcopy(app.cfg)
    assert isinstance(app.screen, Home)
    app.booted()
    assert 'Header paused' in app.toast_text
    app.toast_until = 0
    app.compose().save(tmp_path / 'cap-home-paused.png')
    page = Hardware()
    app.push(page)
    cards = page.cards(app)
    page.top = next(index for index, card in enumerate(cards) if card.get('switch_cap'))
    assert 'Remembered cap: LoRa Cap' == cards[page.top]['title']
    assert ('OK', 'Switch cap') in page.hints(app)
    app.compose().save(tmp_path / 'cap-hardware-paused.png')
    press(app, 'ENTER')
    assert isinstance(app.screen, CapSwitch) and app.screen.index == 1
    assert app.cfg == before
    app.shutdown()


@pytest.mark.parametrize('source,plugged,paused,expected', [
    ('none', False, True, 'Header GPS is paused'),
    ('/dev/ttyUSB0', False, True, 'searching for satellites'),
    ('none', True, True, 'USB GPS found'),
    ('none', False, False, 'No GPS found'),
])
def test_gps_pause_explanation_never_hides_usb_receiver(tmp_path, monkeypatch, source, plugged, paused, expected):
    from tests.test_ui import make_app
    from quartermaster.ui.screens.wardrive import gps_wait, gps_help, header_gps_paused
    from quartermaster.ui.screens import Hardware, Home
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference() if paused else None)
    app = make_app(tmp_path, fix=dict(valid=False, source=source), gps_source='auto')
    app.hw.gps_ports = [dict(kind='usb', likely=True, label='USB GPS')] if plugged else []
    fix = app.gps.snapshot()
    title, detail = gps_wait(app, dict(gps=fix, gps_weak=False))
    assert expected in title
    gps_card = next(card for card in Hardware().cards(app) if card['tag'] == 'GPS')
    assert ('Header GPS is paused' in gps_card['title']) == (paused and not plugged and source == 'none')
    assert header_gps_paused(app) == (paused and not plugged and source == 'none')
    if paused and not plugged and source == 'none':
        assert 'Switch cap' in detail and 'USB GPS' in gps_help(app)
        assert Home().subtitle('Hardware', app)[0] == 'Header paused'
    app.shutdown()


def test_paused_header_does_not_hide_live_usb_fix_or_disabled_gps(tmp_path, monkeypatch):
    from tests.test_ui import make_app
    from quartermaster.ui.screens.wardrive import header_gps_paused, gps_wait
    from quartermaster.ui.screens import Hardware, Home
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference())
    app = make_app(tmp_path, gps_source='/dev/ttyUSB0')
    assert not header_gps_paused(app) and Home().subtitle('Hardware', app)[0] == 'GPS fix'
    assert 'Header' not in next(card for card in Hardware().cards(app) if card['tag'] == 'GPS')['title']
    app.cfg['gps_source'] = 'off'
    assert gps_wait(app, dict(gps=app.gps.snapshot(), gps_weak=False))[0] == 'GPS is off in Settings'
    app.shutdown()


def test_scout_status_explains_inactive_header_without_claiming_another_cap(tmp_path, monkeypatch):
    from tests.test_ui import make_app
    from quartermaster.ui import scout_gpio
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference())
    app = make_app(tmp_path)
    ready, reason = scout_gpio.companion_host_status(app)
    assert not ready and reason == cap_startup.CONFIRM_FITTED and 'another cap' not in reason
    app.shutdown()


@pytest.mark.parametrize('selected', ['/dev/ttyUSB0', '/dev/ttyACM0', 'gpsd'])
def test_missing_selected_independent_gps_is_not_blamed_on_header(tmp_path, monkeypatch, selected):
    from tests.test_ui import make_app
    from quartermaster.ui.screens.wardrive import header_gps_paused, gps_wait
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference())
    app = make_app(tmp_path, fix=dict(valid=False, source='none'), gps_source=selected)
    app.hw.gps_ports = []
    assert not header_gps_paused(app)
    assert gps_wait(app, dict(gps=app.gps.snapshot(), gps_weak=False))[0] == 'No GPS found'
    app.shutdown()


def test_probe_excludes_header_and_reports_blocker_but_keeps_usb_gps(monkeypatch, capsys):
    from quartermaster.system import hardware, topboard
    from quartermaster.nodes import scout_route
    from quartermaster.lora import sx1262, usbstick
    order = []
    def begin(**kwargs):
        order.append(('gate', kwargs))
        return 'Remembered cap needs inspection'
    monkeypatch.setattr(cap_startup, 'begin', begin)
    monkeypatch.setattr(scout_route, 'effective', lambda cfg: 'auto')
    monkeypatch.setattr(scout_route, 'reserved', lambda *a, **k: pytest.fail('Blocked startup must short circuit'))
    monkeypatch.setattr(topboard, 'TopBoard', lambda *a, **k:
                        order.append(('board', k['cardputer'])) or SimpleNamespace(active=False, gps_enabled=False))
    monkeypatch.setattr(hardware, 'wifi_adapters', lambda: [])
    monkeypatch.setattr(hardware, 'stalled_usb_adapters', lambda: [])
    def candidates(**kwargs):
        order.append(('gps', kwargs['cardputer']))
        return [dict(path='/dev/ttyUSB1', label='USB GPS')]
    monkeypatch.setattr(hardware, 'gps_candidates', candidates)
    monkeypatch.setattr(sx1262, 'Cap', lambda *a, **k: pytest.fail('Blocked header must not be probed'))
    monkeypatch.setattr(usbstick, 'find', lambda: [])
    assert entry.main(['--probe']) == 0
    assert order[0][0] == 'gate' and order[0][1]['probe'] is True
    assert isinstance(order[0][1]['cfg'], dict)
    assert order[1:] == [('board', False), ('gps', False)]
    output = capsys.readouterr().out
    assert 'USB GPS' in output and 'Remembered cap needs inspection' in output


def test_version_and_diy_probe_do_not_restore_cardputer_caps(monkeypatch, capsys):
    from quartermaster.system import hardware
    from quartermaster.lora import usbstick
    monkeypatch.setattr(cap_startup, 'begin', lambda **_: pytest.fail('Cardputer only'))
    assert entry.main(['--version']) == 0
    monkeypatch.setattr(hardware, 'wifi_adapters', lambda: [])
    monkeypatch.setattr(hardware, 'stalled_usb_adapters', lambda: [])
    monkeypatch.setattr(hardware, 'gps_candidates', lambda **_: [])
    monkeypatch.setattr(usbstick, 'find', lambda: [])
    assert entry.main(['--display', 'st7735-128', '--probe']) == 0


def test_app_exposes_startup_failure_and_preserves_user_choices(tmp_path, monkeypatch):
    from tests.test_ui import make_app
    from quartermaster.ui.cap_switch import CapSwitch
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference(pending=True))
    app = make_app(tmp_path, deep_scan=True, top_usb=True, gps_source='/dev/ttyUSB0')
    before = deepcopy(app.cfg)
    assert app._scout_profile is None and app.companion_top_reserved
    assert app._top_connector_fault and not app.gps.allow_uart
    assert isinstance(app.screen, CapSwitch) and app.screen.result['blocked']
    assert not app.top_board.active
    assert app.cfg == before and app.cfg['deep_scan'] and app.cfg['top_usb']
    app.cfg['auto_start'] = True
    monkeypatch.setattr(app, 'start_wardrive', lambda **_: pytest.fail('An uncertain owner must remain visible'))
    app.booted()
    assert app.cfg['auto_start']
    app.shutdown()


def test_blocked_normal_startup_owns_only_independent_resources(tmp_path, monkeypatch):
    from quartermaster.logbook.gnss import GPS
    from quartermaster.modes import engine
    from quartermaster.system import config, hardware
    from quartermaster.ui import app as app_module, display, keys
    settings = dict(top_board='standard', top_usb=True, gps_source='auto', deep_scan=True)
    before = deepcopy(settings)
    monkeypatch.setattr(config, 'load', lambda: settings)
    monkeypatch.setattr(cap_startup, 'begin', lambda **_: 'Remembered cap needs inspection')
    monkeypatch.setattr(entry.signal, 'signal', lambda *_: None)
    monkeypatch.setattr(display, 'FramebufferDisplay', Mock)
    monkeypatch.setattr(keys, 'EvdevInput', Mock)
    monkeypatch.setattr(engine, 'DEFAULT_ROOT', tmp_path)
    monkeypatch.setattr(GPS, 'run', lambda self, stopped: stopped.wait(5))
    def candidates(*, cardputer):
        assert cardputer is False
        return [dict(path='/dev/ttyUSB0', kind='usb', label='USB GPS')]
    monkeypatch.setattr(hardware, 'gps_candidates', candidates)
    def create(panel, keyboard, gps, cfg, **options):
        assert options['top_connector_fault'] and options['cap'].reserved
        assert options['cap_startup_reason'] == 'Remembered cap needs inspection'
        assert not gps.rails.paths and gps.allow_uart is False
        assert gps._ports() == candidates(cardputer=False)
        assert cfg == before
        return Mock(logs_dir=tmp_path, _update_target=None, _cap_profile_target=None, restart_for=None)
    monkeypatch.setattr(app_module, 'App', create)
    assert entry.main(['--no-splash']) == 0
    assert settings == before


def test_verified_explicit_restore_result_returns_to_home(tmp_path, monkeypatch):
    import json
    from quartermaster.ui.cap_switch import CapSwitch
    from tests.test_ui import make_app
    result = dict(client.failure(), ready=True, blocked=False, requested_action='restore',
                  active_profile='lora', prepared_profile='scout', preference_enabled=True,
                  remembered_profile='lora', reason='Remembered cap restored')
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference(ready=True))
    monkeypatch.setenv(client.NOTICE, json.dumps(result))
    app = make_app(tmp_path)
    assert not isinstance(app.screen, CapSwitch)
    app.shutdown()


def test_startup_failure_does_not_leak_into_synthetic_root(monkeypatch, tmp_path):
    monkeypatch.setattr(cap_startup, '_startup_failure', 'Live host failure')
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: None)
    assert cap_startup.header_reason(root=tmp_path) == ''
    assert cap_startup.header_reason(root=Path('/')) == 'Live host failure'


@pytest.mark.parametrize('key,value', [('top_board', 'palpack'), ('top_module', 'c5-node'),
                                      ('top_usb', True), ('top_port', 'node'),
                                      ('top_connector_mode', 'usb'), ('top_connector_mode', 'scout')])
def test_external_incompatible_settings_pause_header_without_rewriting(monkeypatch, key, value):
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference(ready=True))
    cfg = {key: value, 'deep_scan': True, 'gps_source': '/dev/ttyUSB0'}
    before = deepcopy(cfg)
    assert 'conflict' in cap_startup.configuration_reason(cfg)
    assert cfg == before
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: None)
    assert cap_startup.configuration_reason(cfg) == ''


@pytest.mark.parametrize('key,value', [('top_board', 'palpack'), ('top_module', 'c5-node'),
                                      ('top_usb', True), ('top_port', 'node')])
def test_remembered_lora_refuses_conflicting_settings_before_save_or_mux(tmp_path, monkeypatch, key, value):
    from quartermaster.system import cap_runtime_state
    from tests.test_ui import make_app
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference(ready=True))
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: dict(
        runtime_profile='lora', runtime_pending=False, blocked=False))
    app = make_app(tmp_path, deep_scan=True)
    before = deepcopy(app.cfg)
    monkeypatch.setattr(app, 'save', lambda: pytest.fail('Rejected setting must not save'))
    app.top_usb.switch = lambda _: pytest.fail('Remembered owner must never enable header USB')
    app.change(key, value)
    app.top_usb.sync()
    assert app.cfg == before and 'selected cap owns' in app.toast_text
    assert app.top_usb.reserved and not app.top_usb.on
    assert app.cap.cap.usb_selected is False
    app.shutdown()


@pytest.mark.parametrize('mode', ['usb', 'gpio', 'scout', 'serial'])
def test_connector_modes_do_not_save_over_remembered_owner(tmp_path, monkeypatch, mode):
    from quartermaster.ui import top_connector
    from tests.test_ui import make_app
    app = make_app(tmp_path)
    before = deepcopy(app.cfg)
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference(ready=True))
    monkeypatch.setattr(app, 'save', lambda: pytest.fail('Rejected route must not save'))
    result = top_connector.save_serial_request(app, True) if mode == 'serial' else top_connector.save_request(app, mode)
    assert result is False and app.cfg == before and 'selected cap owns' in app.toast_text
    app.shutdown()


def test_current_boot_owner_also_blocks_mux_before_persistent_opt_in(monkeypatch):
    from quartermaster.system import cap_runtime_state
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: None)
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: dict(runtime_profile='lora', blocked=False))
    assert cap_startup.owns_header()
    assert cap_startup.setting_reason('top_usb', True)


def test_configuration_failure_is_retained_by_transport_guard(monkeypatch):
    from quartermaster.nodes import scout_route
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference(ready=True))
    monkeypatch.setattr(client, 'handoff', lambda **_: pytest.fail('Conflicting configuration must not restore'))
    reason = cap_startup.begin(cfg={'top_usb': True})
    assert reason and cap_startup.header_reason() == reason
    assert not scout_route.gpio_allowed(SimpleNamespace(cardputer=True, _top_connector_effective='auto'))


@pytest.mark.parametrize('field', ['_top_connector_fault', '_cap_startup_reason'])
def test_scout_ui_cannot_ignore_its_startup_blocker(monkeypatch, field):
    from quartermaster.nodes import scout_route
    monkeypatch.setattr(cap_startup, 'header_reason', lambda **_: '')
    app = SimpleNamespace(cardputer=True, _top_connector_effective='auto', **{field: True})
    assert not scout_route.gpio_allowed(app)


@pytest.mark.parametrize('current,pending,blocked', [
    ('11111111-1111-1111-1111-111111111111', '11111111-1111-1111-1111-111111111111', True),
    ('11111111-1111-1111-1111-111111111111', '22222222-2222-2222-2222-222222222222', False),
    ('', '22222222-2222-2222-2222-222222222222', True),
    ('11111111-1111-1111-1111-111111111111', 'invalid', True),
])
def test_connector_boot_marker_check_is_passive_and_fail_closed(monkeypatch, current, pending, blocked):
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: preference(ready=True))
    monkeypatch.setattr(cap_startup, '_boot_id', lambda: current)
    cfg = {'top_connector_after_boot': pending, 'deep_scan': True}
    before = deepcopy(cfg)
    assert bool(cap_startup.configuration_reason(cfg)) is blocked
    assert cfg == before
