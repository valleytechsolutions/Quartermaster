"""Blocked header status and bounded detection retries."""
from copy import deepcopy
from functools import partial
import pytest
from quartermaster.lora import radios, sx1262
from quartermaster.ui import lora_cap, lora_screens
from quartermaster.ui.keys import Key
from tests import test_ui
from tests.test_lora import Chip
from tests.test_lora_header_usb import cap_for, controls

@pytest.mark.parametrize('state', sorted(sx1262.RETRYABLE))
def test_auto_retry(monkeypatch, tmp_path, state):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    cap.state = state
    wrapper = radios.Lora(cap, find=lambda: [])
    assert not wrapper.look_again(), "All failure kinds retain the existing retry interval"
    cap._looked = 0
    assert wrapper.wants_look() and wrapper.look_again()
    cap.wait(5)
    assert cap.found and chip.released == 1
    assert not wrapper.look_again()

@pytest.mark.parametrize('owner', ['reserved', 'usb_selected', 'spi'])
def test_never_probe_blocked_header(monkeypatch, tmp_path, owner):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    if owner == 'spi':
        chip.spi_path.unlink()
    else:
        setattr(cap, owner, True)
    cap.state, cap._looked = sx1262.ABSENT, 0
    writes, modules = controls(monkeypatch, chip)
    assert not cap.check_again() and not cap.look_again()
    assert writes == [] and modules == [] and not chip.sent

def app_for(monkeypatch, tmp_path, cap):
    monkeypatch.setattr(test_ui, 'App', partial(test_ui.App, cap=cap))
    return test_ui.make_app(tmp_path, lora='auto')

def test_scout_block_is_not_absence(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    app = app_for(monkeypatch, tmp_path, cap)
    app.reserve_companion_top()
    before, fix = deepcopy(app.cfg), app.gps.snapshot()
    writes, modules = controls(monkeypatch, chip)
    assert lora_cap.blocked(app)[0] == 'scout'
    assert 'Scout GPIO owns' in lora_screens.why_quiet(app)[1]
    app.push(lora_cap.LoraCapCheck())
    app.screen.handle(Key('R'), app)
    assert cap._thread is None and writes == [] and modules == []
    assert app.cfg == before and app.gps.snapshot() == fix


@pytest.mark.parametrize('blocked,pending,prepared,unfinished,visible', [
    (False, True, 'lora', False, True),
    (False, False, 'lora', False, False),
    (False, True, 'scout', False, False),
    (True, True, 'lora', False, False),
    (False, True, 'lora', True, False),
])
def test_pending_lora_preparation_is_visible_without_probing(monkeypatch, tmp_path, blocked, pending, prepared, unfinished, visible):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    app = app_for(monkeypatch, tmp_path, cap)
    app.reserve_companion_top()
    before, fix = deepcopy(app.cfg), app.gps.snapshot()
    writes, modules = controls(monkeypatch, chip)
    monkeypatch.setattr(app, 'cap_profile_status', lambda **kwargs: dict(
        active_profile='scout', prepared_profile=prepared, pending=pending, blocked=blocked, transaction_pending=unfinished))
    rows = lora_cap.LoraCapCheck().rows(app)
    assert any(row[0] == 'LoRa profile' and row[1] == 'Prepared for next boot' for row in rows) is visible
    assert 'Scout GPIO owns' in rows[0][1]
    assert cap._thread is None and writes == [] and modules == [] and not chip.sent
    assert app.cfg == before and app.gps.snapshot() == fix

def test_missing_driver_is_not_missing_cap(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    app = app_for(monkeypatch, tmp_path, cap)
    chip.spi_path.unlink()
    assert lora_cap.blocked(app)[0] == 'spi'
    assert 'SPI driver unavailable' in lora_screens.why_quiet(app)[1]
    assert not cap.check_again()
    cap.state, cap._looked = sx1262.ABSENT, 0
    chip.spi_path.touch()
    assert cap.look_again()
    cap.wait(5)
    assert cap.found

def test_idle_check_preserves_settings_gps(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    app = app_for(monkeypatch, tmp_path, cap)
    before, fix = deepcopy(app.cfg), app.gps.snapshot()
    app.push(lora_cap.LoraCapCheck())
    app.screen.handle(Key('R'), app)
    cap.wait(5)
    assert cap.found
    assert app.cfg == before and app.gps.snapshot() == fix

def test_no_second_owner_during_recording(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    app = app_for(monkeypatch, tmp_path, cap)
    monkeypatch.setattr(type(app), 'wardriving', property(lambda self: True))
    app.push(lora_cap.LoraCapCheck())
    writes, modules = controls(monkeypatch, chip)
    app.screen.handle(Key('R'), app)
    assert cap._thread is None and writes == [] and modules == []

@pytest.mark.parametrize('value,reason', [('255', 'usb'), ('garbage', 'route')])
def test_status_reads_observed_mux_without_opening_cap(monkeypatch, tmp_path, value, reason):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    app = app_for(monkeypatch, tmp_path, cap)
    chip.mux.write_text(value)
    writes, modules = controls(monkeypatch, chip)
    assert lora_cap.blocked(app)[0] == reason
    assert writes == [] and modules == [] and not chip.sent

def test_probe_thread_failure_restores_last_status(monkeypatch, tmp_path):
    import threading
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    cap.state = sx1262.DENIED
    def fail(_):
        raise RuntimeError('thread budget')
    monkeypatch.setattr(threading.Thread, 'start', fail)
    assert not cap.check_again()
    assert cap.state == sx1262.DENIED and cap._thread is None

def test_probe_in_progress_cannot_be_duplicated(monkeypatch, tmp_path):
    import threading
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    entered, release = threading.Event(), threading.Event()
    look = cap.look
    def slow():
        entered.set()
        assert release.wait(5)
        look()
    monkeypatch.setattr(cap, 'look', slow)
    assert cap.check_again()
    try:
        assert entered.wait(5)
        assert not cap.check_again() and not cap.look_again()
    finally:
        release.set()
        cap.wait(5)
    assert cap.found and chip.released == 1

def test_reserved_header_keeps_usb_lora_eligible(monkeypatch, tmp_path):
    from tests.fakes import FakeRadio
    from tests.test_lora_usb import MESHSTICK
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    receiver = FakeRadio()
    wrapped = radios.Lora(cap, find=lambda: [MESHSTICK], radio_class=lambda _: receiver)
    app = app_for(monkeypatch, tmp_path, wrapped)
    app.cfg['country_set'] = True
    app.reserve_companion_top()
    wrapped.start()
    wrapped.wait(5)
    assert wrapped.kind == 'stick' and wrapped.found
    assert lora_screens.why_quiet(app) is None

def test_non_cardputer_page_never_imports_scout_route(tmp_path, monkeypatch):
    import builtins
    app = test_ui.make_app(tmp_path)
    app.cardputer = False
    screen = lora_cap.LoraCapCheck()
    original = builtins.__import__
    def checked(name, *args, **kwargs):
        if name.endswith(('top_connector', 'scout_route')):
            raise AssertionError('Cardputer module reached')
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', checked)
    assert not screen.handle(Key('R'), app)
    assert screen.rows(app)[0][1] == 'CardputerZero only'
