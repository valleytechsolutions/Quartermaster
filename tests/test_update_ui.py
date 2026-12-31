from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from quartermaster.system import update_client as client
from quartermaster.ui import screens
from tests.test_ui import make_app, press


def offer(platform='cardputer'):
    return dict(platform=platform, version='1.5.18', sha256='a' * 64)


def test_update_confirmation_and_actual_handoff_preserve_saved_settings_and_gps(tmp_path, monkeypatch):
    from quartermaster.__main__ import handoff_update_request
    from quartermaster.system import selfupdate
    app = make_app(tmp_path)
    app.update_offer = offer()
    before, gps = deepcopy(app.cfg), app.gps.snapshot()
    monkeypatch.setattr(client, 'installed_platform', lambda: 'cardputer')
    app.push(screens.Updates())
    press(app, 'ENTER')
    assert isinstance(app.screen, screens.Confirm) and app.running and app._update_target is None
    press(app, 'Y')
    assert app._update_target == ('cardputer', '1.5.18') and not app.running
    assert app.cfg == before and app.gps.snapshot() == gps
    calls = []
    monkeypatch.setattr(client, 'handoff', lambda *args: calls.append(args))
    monkeypatch.setattr(selfupdate, 'restart', lambda **kwargs: None)
    app.shutdown()
    handoff_update_request(app, SimpleNamespace(is_alive=lambda: False))
    assert calls == [('cardputer', '1.5.18', 'cardputer', None)]
    assert app.cfg == before


@pytest.mark.parametrize('busy', ['recording', 'node', 'flashing', 'finisher', 'radio', 'hub', 'cap'])
def test_confirmation_rechecks_new_owners_without_saving_or_closing(tmp_path, monkeypatch, busy):
    app = make_app(tmp_path)
    app.update_offer = offer()
    monkeypatch.setattr(client, 'installed_platform', lambda: 'cardputer')
    assert app.confirm_update()
    before = deepcopy(app.cfg)
    if busy == 'recording':
        app._drive_waits = True
    elif busy == 'node':
        monkeypatch.setattr(app, 'node_mode', lambda: True)
    elif busy == 'flashing':
        monkeypatch.setattr(app, 'flashing', lambda: True)
    elif busy == 'finisher':
        app._finisher = SimpleNamespace(is_alive=lambda: True)
    elif busy == 'radio':
        app.sticks = SimpleNamespace(holder='fm')
    elif busy == 'hub':
        monkeypatch.setattr(app.nodes, 'known', lambda: [{'connected': True, 'hub': True}])
    else:
        app._cap_profile_target = 'lora'
    press(app, 'Y')
    assert app.running and app._update_target is None and app.cfg == before
    assert app.toast_text


@pytest.mark.parametrize('failure', ['gps', 'shutdown', 'status_worker', 'scout_worker'])
def test_incomplete_shutdown_never_invokes_package_installer(tmp_path, monkeypatch, caplog, failure):
    from quartermaster.__main__ import handoff_update_request
    from quartermaster.ui import scout_gpio
    app = make_app(tmp_path)
    app._update_target = ('cardputer', '1.5.18')
    monkeypatch.setattr(client, 'handoff', lambda *a: pytest.fail('Cleanup failure must not start installer'))
    if failure == 'shutdown':
        def refuse():
            raise OSError('cleanup incomplete')
        monkeypatch.setattr(app, '_shutdown', refuse)
        with pytest.raises(OSError):
            app.shutdown()
    elif failure == 'status_worker':
        app._cap_profile_watch = SimpleNamespace(close=lambda: False)
        app.shutdown()
        assert 'Update cancelled' in caplog.text
    elif failure == 'scout_worker':
        app.cardputer = True
        app._scout_gpio_workers = [object()]
        monkeypatch.setattr(scout_gpio, 'cancel_and_wait', lambda app: False)
        app.shutdown()
        assert 'Update cancelled' in caplog.text
    assert handoff_update_request(app, SimpleNamespace(is_alive=lambda: failure == 'gps')) is False
    if failure == 'gps':
        assert 'GPS cleanup' in caplog.text


@pytest.mark.parametrize('platform,display', [('cardputer', 'cardputer'), ('pi', 'st7735-128'), ('pi', 'st7789-240')])
def test_confirmed_update_uses_installed_platform_and_preserves_display(tmp_path, monkeypatch, platform, display):
    app = make_app(tmp_path)
    app.update_offer = offer(platform)
    app._update_restart = (display, '/etc/quartermaster/aio.json' if platform == 'pi' else None)
    monkeypatch.setattr(client, 'installed_platform', lambda: platform)
    assert app.update_request(app.update_offer)
    assert app._update_target == (platform, '1.5.18')


def test_handheld_or_stale_offer_cannot_authorize_installation(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    app.update_offer = offer('pi')
    monkeypatch.setattr(client, 'installed_platform', lambda: 'pi')
    assert not app.update_request(dict(app.update_offer))
    app._update_restart = ('r36max', None)
    assert not app.update_request(app.update_offer)
    assert app.running and app._update_target is None


def test_result_notice_remains_visible_until_explicit_check(tmp_path, monkeypatch):
    from tests.test_update_client import result
    monkeypatch.setenv(client.NOTICE, json.dumps(result(False, reason='Package dependencies need installation first.')))
    app = make_app(tmp_path)
    assert isinstance(app.screen, screens.Updates)
    assert app.screen.words(app) == 'Package dependencies need installation first.'
    app.update = ('latest', 'You have the latest release.')
    assert app.screen.words(app) == 'Package dependencies need installation first.'
    assert client.NOTICE not in client.os.environ


def test_cardputer_confirmation_fits_four_lines_with_packaged_font(tmp_path):
    from quartermaster.ui.gfx import Canvas, font
    app = make_app(tmp_path)
    app.update_offer = offer()
    assert app.confirm_update()
    canvas = Canvas()
    assert len(canvas.wrap(app.screen.words, 224, font('ui', 9))) <= 4


@pytest.mark.parametrize('size,display', [(128, 'st7735-128'), (240, 'st7789-240')])
def test_updates_render_on_both_diy_displays(tmp_path, monkeypatch, size, display):
    from tests.fakes import Display
    from tests.test_square_ui import on_hat, words
    monkeypatch.setattr(Display, 'profile', display, raising=False)
    monkeypatch.setattr(Display, 'width', size, raising=False)
    monkeypatch.setattr(Display, 'height', size, raising=False)
    app = make_app(tmp_path)
    app.update_offer = offer('pi')
    app.update = ('github', 'A new release is available.')
    app.push(screens.Updates())
    text = words(on_hat(app, monkeypatch))
    assert '1.5.18' in text and 'install' in text and app.compose().size == (size, size)
    app.compose().save(tmp_path / ('update-ready-%d.png' % size))
    assert app.confirm_update()
    text = words(on_hat(app, monkeypatch))
    assert 'Settings and logs stay.' in text and 'Keep power connected.' in text
    app.compose().save(tmp_path / ('update-confirm-%d.png' % size))


@pytest.mark.parametrize('alive', [False, True])
def test_actual_linked_diy_handoff_keeps_hat_after_cleanup_and_checks_gps(monkeypatch, alive):
    from contextlib import ExitStack
    import os
    import socket
    from quartermaster.__main__ import restart_linked_app
    from quartermaster.system import selfupdate
    calls = []
    app = SimpleNamespace(_update_target=('pi', '1.5.18'), _update_restart=('st7789-240', None))
    first, peer = socket.socketpair()
    with first as original, peer:
        display = SimpleNamespace(link=original)
        cleanup = ExitStack()
        cleanup.callback(lambda: calls.append('cleanup'))
        cleanup.callback(original.close)
        def handoff(*args):
            assert calls == ['cleanup'] and original.fileno() == -1
            descriptor = int(os.environ['QUARTERMASTER_HAT_FD'])
            assert os.get_inheritable(descriptor)
            calls.append(('handoff', args))
        monkeypatch.setattr(client, 'handoff', handoff)
        monkeypatch.setattr(selfupdate, 'restart', lambda **kwargs: calls.append('reopen'))
        restart_linked_app(app, SimpleNamespace(is_alive=lambda: alive), display, cleanup)
    assert calls == (['cleanup'] if alive else ['cleanup', ('handoff', ('pi', '1.5.18', 'st7789-240', None)), 'reopen'])
    assert 'QUARTERMASTER_HAT_FD' not in os.environ


@pytest.mark.parametrize('profile,size', [('st7735-128', (128, 128)), ('st7789-240', (240, 240)), ('cardputer', (320, 170))])
def test_the_display_can_keep_a_clear_update_message_while_the_app_is_closed(tmp_path, monkeypatch, profile, size):
    from tests.fakes import Display
    monkeypatch.setattr(Display, 'profile', profile, raising=False)
    monkeypatch.setattr(Display, 'width', size[0], raising=False)
    monkeypatch.setattr(Display, 'height', size[1], raising=False)
    from tests.test_ui import make_app
    frame = make_app(tmp_path).update_handoff_frame('1.5.18')
    assert frame.size == size and len(frame.convert('RGB').getcolors(1 << 16)) > 2
