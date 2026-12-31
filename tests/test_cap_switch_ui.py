"""Cap activation is explicit, quiescent and separate from boot preparation."""
from copy import deepcopy
import json

import pytest

from quartermaster.ui import cap_switch, lora_cap, scout_link
from quartermaster.system import cap_profile_client as client
from quartermaster.ui.keys import Key
from quartermaster.ui.screens.dialogs import Confirm
from tests.test_ui import make_app, press, screen_text


def setup(tmp_path, *, active="scout", prepared="scout", **extra):
    app = make_app(tmp_path)
    state = dict(schema=1, active_profile=active, prepared_profile=prepared,
                 pending=active != prepared, ready=active == prepared,
                 blocked=False, can_prepare=True, busy=True, reason="", runtime_supported=True,
                 can_activate=True, runtime_profile=active, runtime_pending=False, **extra)
    reads, requests = [], []
    def read(*, refresh=False):
        reads.append(refresh)
        return dict(state)
    app.cap_profile_status = read
    app.cap_profile_request = requests.append
    page = cap_switch.CapSwitch("lora")
    app.push(page)
    return app, page, state, reads, requests


def test_check_has_no_mutation_or_connection_action(tmp_path, drawn):
    app, page, state, reads, requests = setup(tmp_path)
    before, fix = deepcopy(app.cfg), app.gps.snapshot()
    app.toast_until = 0
    text = screen_text(app, drawn)
    assert "Host now" in text and "Next boot" in text
    assert "Scout Cap" in text and "LoRa Cap" in text
    press(app, "R")
    assert True in reads and not requests
    assert app.cfg == before and app.gps.snapshot() == fix


def test_activation_requires_confirmation_and_preserves_preferences(tmp_path):
    app, page, state, reads, requests = setup(tmp_path)
    before, fix = deepcopy(app.cfg), app.gps.snapshot()
    press(app, "ENTER")
    assert isinstance(app.screen, Confirm)
    assert "no system reboot" in app.screen.detail
    assert "App restarts" in app.screen.detail and "already be fitted" in app.screen.detail
    assert "Power off" in app.screen.detail
    assert requests == []
    press(app, "ESC")
    assert not requests
    press(app, "ENTER", "Y")
    assert requests == ["lora"]
    assert app.cfg == before and app.gps.snapshot() == fix


@pytest.mark.parametrize("waiting", [False, True])
def test_recording_and_waiting_for_gps_block_preparation(tmp_path, monkeypatch, waiting):
    app, page, state, reads, requests = setup(tmp_path)
    monkeypatch.setattr(type(app), "wardriving", property(lambda self: not waiting))
    if waiting:
        app._drive_waits = True
    page.handle(Key("ENTER"), app)
    assert app.screen is page and not requests
    assert "Stop" in app.toast_text
    page.handle(Key("R"), app)
    assert reads[-1] is True


def test_activity_starting_during_confirmation_is_rechecked(tmp_path, monkeypatch):
    app, page, state, reads, requests = setup(tmp_path)
    press(app, "ENTER")
    assert isinstance(app.screen, Confirm)
    monkeypatch.setattr(type(app), "wardriving", property(lambda self: True))
    app.screen.handle(Key("Y"), app)
    assert not requests and "Stop" in app.toast_text


def test_helper_refusal_after_confirmation_does_not_close_app(tmp_path):
    app, page, state, reads, requests = setup(tmp_path)
    press(app, "ENTER")
    state.update(can_prepare=False, blocked=True, reason="Host profile changed. Check again.")
    press(app, "Y")
    assert requests == [] and "Host profile changed" in app.toast_text


def test_prepared_boot_profile_does_not_substitute_for_runtime_activation(tmp_path, drawn):
    app, page, state, reads, requests = setup(tmp_path, prepared="lora")
    text = ' '.join(screen_text(app, drawn).split())
    assert "Host now Scout Cap" in text and "Next boot LoRa Cap" in text
    press(app, "ENTER")
    assert isinstance(app.screen, Confirm) and requests == []
    press(app, "Y")
    assert requests == ["lora"]


def test_profile_check_failure_is_unavailable_without_raw_error(tmp_path, drawn):
    app, page, state, reads, requests = setup(tmp_path)
    def fail(**kwargs):
        raise OSError("private device path and raw system error")
    app.cap_profile_status = fail
    text = screen_text(app, drawn)
    assert "No changes made" in text
    assert "private" not in text
    press(app, "ENTER")
    assert not requests and app.screen is page


@pytest.mark.parametrize("blocked", [False, True])
def test_interrupted_same_target_can_resume_only_when_safe(tmp_path, drawn, blocked):
    app, page, state, reads, requests = setup(tmp_path, prepared="lora")
    state.update(runtime_pending=True, runtime_profile="lora", blocked=blocked, can_activate=not blocked,
                 runtime_reason="Activation was interrupted. Check the host status before retrying.")
    text = screen_text(app, drawn)
    assert "Activation was interrupted" in text
    assert "Prepared for next boot" not in text
    assert "Unfinished" in text and "Prepared" not in text.splitlines()
    press(app, "ENTER")
    if blocked:
        assert app.screen is page and not requests
    else:
        assert isinstance(app.screen, Confirm), "Boot preparation is separate from interrupted runtime activation"
        assert not requests
        press(app, "Y")
        assert requests == ["lora"]


def test_both_entry_points_share_one_screen_without_usb_controls(tmp_path, monkeypatch):
    app, page, state, reads, requests = setup(tmp_path)
    app.push(lora_cap.LoraCapCheck())
    press(app, "ENTER")
    assert isinstance(app.screen, cap_switch.CapSwitch) and app.screen.index == 1
    monkeypatch.setattr(scout_link.scout_gpio, "supported", lambda app: True)
    app.push(scout_link.ScoutLinkStatus())
    press(app, "S")
    assert isinstance(app.screen, cap_switch.CapSwitch) and app.screen.index == 0
    assert set(app.screen.CHOICES) == {"scout", "lora"}
    assert not requests


def test_non_cardputer_never_calls_profile_helper(tmp_path, drawn):
    app, page, state, reads, requests = setup(tmp_path)
    app.cardputer = False
    reads.clear()
    text = screen_text(app, drawn)
    assert "CardputerZero only" in text
    assert page.handle(Key("R"), app) is False
    assert page.handle(Key("ENTER"), app) is False
    assert not reads and not requests


@pytest.mark.parametrize("state", ["active", "pending", "blocked", "confirm", "interrupted"])
def test_profile_screen_keeps_explanation_and_actions_visible(tmp_path, drawn, state):
    from quartermaster.ui import gfx
    app, page, status, reads, requests = setup(tmp_path)
    if state == "pending":
        status.update(prepared_profile="lora", pending=True, ready=False)
    elif state == "blocked":
        status.update(can_prepare=False, blocked=True,
                      reason="Host profile changed. No files were replaced. Review host setup.")
    elif state == "interrupted":
        status.update(runtime_profile="lora", runtime_pending=True, ready=False,
                      runtime_reason="Activation was interrupted. Check the host status before retrying.")
    elif state == "confirm":
        press(app, "ENTER")
        lines = gfx.Canvas().wrap(app.screen.detail, gfx.W - 96, gfx.font("ui", 9))
        assert len(lines) <= 4, "Every consequence must fit the confirmation dialog"
    text = screen_text(app, drawn)
    assert "Esc" in text
    if state != "confirm":
        assert "Host now" in text and "Next boot" in text and "Use this cap" in text
    else:
        assert "no system reboot" in ' '.join(text.split()) and "Power off before" in ' '.join(text.split())
    app.toast_until = 0
    app.compose().save(tmp_path / ("cap-switch-" + state + ".png"))


@pytest.mark.parametrize('uncertain', [False, True])
def test_restarted_lora_request_keeps_outcome_after_background_check(tmp_path, monkeypatch, drawn, uncertain):
    result = dict(client.failure(client.ACTIVATION_UNCERTAIN if uncertain else 'GPS device is in use (PID 321)',
                                 'helper_timeout' if uncertain else 'selection_blocked'),
                  requested_profile='lora', requested_action='activate', outcome_uncertain=uncertain)
    current = dict(client.failure(), active_profile='scout', prepared_profile='scout', ready=True,
                   blocked=False, can_prepare=True, code='host_ready', runtime_supported=True, can_activate=True)
    watch = client.Watch(reader=lambda: current)
    monkeypatch.setattr(client, 'Watch', lambda: watch)
    monkeypatch.setattr(client, 'context_ready', lambda *_: True)
    monkeypatch.setenv(client.NOTICE, json.dumps(result))
    app = make_app(tmp_path)
    page = app.screen
    before, fix = deepcopy(app.cfg), app.gps.snapshot()
    assert isinstance(page, cap_switch.CapSwitch) and page.index == 1
    assert page.result['requested_profile'] == 'lora'
    screen_text(app, drawn)  # Starts the real Watch thread with an injected reader.
    watch.worker.join(2)
    assert not watch.worker.is_alive() and watch.value['prepared_profile'] == 'scout'
    text = ' '.join(screen_text(app, drawn).split())
    assert 'Last LoRa Cap request:' in text
    assert ('outcome unknown' if uncertain else 'GPS device is in use') in text
    assert 'Host profile ready' not in text
    assert page.index == 1 and app.cfg == before and app.gps.snapshot() == fix
    press(app, 'R')
    assert page.result['reason'] == result['reason'], 'Explicit inspection also preserves the last operation result'
    app.shutdown()


def test_successful_return_selects_lora_and_does_not_repeat_activation(tmp_path, monkeypatch, drawn):
    result = dict(client.failure(), requested_profile='lora', requested_action='activate', active_profile='lora',
                  prepared_profile='scout', runtime_profile='lora', runtime_supported=True, can_activate=True,
                  preference_enabled=True, remembered_profile='lora',
                  blocked=False, can_prepare=True, pending=True, code='runtime_active',
                  reason='LoRa host ready. Check the fitted cap separately.')
    watch = client.Watch(reader=lambda: result)
    monkeypatch.setattr(client, 'Watch', lambda: watch)
    monkeypatch.setattr(client, 'context_ready', lambda *_: True)
    monkeypatch.setenv(client.NOTICE, json.dumps(result))
    app = make_app(tmp_path, auto_start=True)
    requests = []
    monkeypatch.setattr(app, 'cap_profile_request', requests.append)
    monkeypatch.setattr(app, 'start_wardrive', lambda **_: pytest.fail('Do not hide an explicit handoff result'))
    page = app.screen
    assert isinstance(page, cap_switch.CapSwitch) and page.index == 1
    text = ' '.join(screen_text(app, drawn).split())
    assert 'Host now LoRa Cap' in text and 'Remembered cap LoRa Cap' in text
    assert 'Check the fitted cap separately' in text
    press(app, 'ENTER')
    assert not requests and 'active and remembered' in app.toast_text
    app.shutdown()


def test_interrupted_intent_is_distinct_from_unchanged_boot_profile(tmp_path, drawn):
    app, page, status, reads, requests = setup(tmp_path, prepared='scout')
    status.update(runtime_pending=True, runtime_profile='scout', intended_profile='lora', ready=False,
                  runtime_reason='Activation was interrupted. Check the host status before retrying.')
    text = ' '.join(screen_text(app, drawn).split())
    assert 'Next boot Scout Cap' in text
    assert 'Scout Cap Active' in text and 'LoRa Cap Unfinished' in text
    assert 'Prepared for next boot' not in text
    press(app, 'ENTER', 'Y')
    assert requests == ['lora']


def test_explicit_recheck_can_clear_uncertain_startup_after_owner_finishes(tmp_path):
    app, page, state, reads, requests = setup(tmp_path, active='lora', prepared='scout',
                                             preference_enabled=True, remembered_profile='lora')
    app._cap_startup_reason = 'Previous cap startup outcome was uncertain'
    press(app, 'ENTER')
    assert isinstance(app.screen, Confirm), 'Explicit confirmation must allow a clean app handoff after uncertainty'
    press(app, 'Y')
    assert requests == ['lora']


def test_continue_without_cap_is_navigation_only_for_inactive_header(tmp_path, drawn):
    from quartermaster.system import cap_startup
    from quartermaster.ui.screens import Home
    app, page, state, reads, requests = setup(tmp_path)
    app._cap_startup_reason = cap_startup.CONFIRM_FITTED
    state.update(runtime_profile=None, preference_enabled=True, remembered_profile='lora',
                 startup_restore_needed=True, preference_pending=False)
    before, fix = deepcopy(app.cfg), app.gps.snapshot()
    text = ' '.join(screen_text(app, drawn).split())
    assert 'Host now Paused' in text and 'Remembered cap LoRa Cap' in text
    assert 'Continue without cap' in text and 'USB GPS remain available' in text
    press(app, 'DOWN')
    assert page.hints(app)[0] == ('OK', 'Continue')
    press(app, 'ENTER')
    assert isinstance(app.screen, Home) and not requests
    assert app._cap_startup_reason == cap_startup.CONFIRM_FITTED
    assert app.cfg == before and app.gps.snapshot() == fix
    app.shutdown()


@pytest.mark.parametrize('extra', [dict(runtime_profile='scout'), dict(runtime_pending=True),
                                  dict(preference_pending=True), dict(startup_restore_needed=False)])
def test_continue_without_cap_is_absent_for_active_or_uncertain_owner(tmp_path, drawn, extra):
    from quartermaster.system import cap_startup
    app, page, state, reads, requests = setup(tmp_path)
    app._cap_startup_reason = cap_startup.CONFIRM_FITTED
    state.update(runtime_profile=None, preference_enabled=True, remembered_profile='lora',
                 startup_restore_needed=True, preference_pending=False)
    state.update(extra)
    assert 'Continue without cap' not in screen_text(app, drawn)
    assert page.choices(app, state) == page.CHOICES and not requests
    app.shutdown()


def test_continue_rechecks_owner_before_returning_home(tmp_path):
    from quartermaster.system import cap_startup
    app, page, state, reads, requests = setup(tmp_path)
    app._cap_startup_reason = cap_startup.CONFIRM_FITTED
    state.update(runtime_profile=None, preference_enabled=True, startup_restore_needed=True)
    page.index = 2
    state['runtime_profile'] = 'lora'
    page.handle(Key('ENTER'), app)
    assert app.screen is page and 'Header state changed' in app.toast_text
    assert not requests
    app.shutdown()


@pytest.mark.parametrize('target', ['scout', 'lora'])
def test_handoff_frame_is_visible_without_hardware_or_screen_calls(tmp_path, monkeypatch, drawn, target):
    from quartermaster.ui import gfx
    app = make_app(tmp_path)
    before = deepcopy(app.cfg)
    monkeypatch.setattr(app, 'compose', lambda: pytest.fail('Closed screen state must not be sampled'))
    monkeypatch.setattr(app.display, 'show', lambda *_: pytest.fail('The caller owns the framebuffer'))
    drawn.clear()
    image = app.cap_handoff_frame(target)
    image.save(tmp_path / ('cap-handoff-' + target + '.png'))
    assert image.size == (gfx.W, gfx.H)
    text = ' '.join(drawn)
    assert 'Switching to ' + cap_switch.NAMES[target] in text
    assert 'No system reboot is needed' in text and 'Please wait' in text
    assert app.cfg == before
    with pytest.raises(ValueError):
        app.cap_handoff_frame('usb')
    app.shutdown()
