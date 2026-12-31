"""App handoff never changes a live radio or supplies arbitrary root commands."""
from copy import deepcopy
from contextlib import contextmanager
import json
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest

from quartermaster.system import cap_profile_client as client
from tests.test_ui import make_app


def ready(**extra):
    return dict(client.failure(), blocked=False, can_prepare=True, ready=True,
                active_profile='scout', prepared_profile='scout', runtime_profile='scout',
                runtime_supported=True, can_activate=True, **extra)


@pytest.mark.parametrize('target', [None, 'lora', 'scout'])
def test_fixed_helper_arguments_environment_and_timeout(monkeypatch, target):
    calls = []
    monkeypatch.setattr(client, 'trusted_file', lambda path: path == client.HELPER)
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout=json.dumps(ready()).encode())
    monkeypatch.setattr(client, '_run', run)
    assert client.invoke(target)['can_prepare']
    args, kwargs = calls[0]
    assert args == ['/usr/bin/sudo', '-n', '/usr/bin/python3', '-I', '-B', str(client.HELPER)] + (
        ['--status'] if target is None else ['--activate', target])
    assert kwargs['timeout'] == (10 if target is None else 30)
    assert kwargs['stdin'] == client.subprocess.DEVNULL
    assert kwargs['close_fds'] and kwargs.get('shell', False) is False
    assert kwargs['env'] == {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'}


@pytest.mark.parametrize('target', ['--reboot', '../scout', '', 'lora; reboot', object()])
def test_invalid_action_cannot_run_a_command(monkeypatch, target):
    monkeypatch.setattr(client, '_run', lambda *a, **k: pytest.fail('No process expected'))
    assert client.invoke(target)['blocked']


@pytest.mark.parametrize('kind', ['timeout', 'permission', 'invalid', 'oversize', 'failure'])
def test_helper_failure_is_bounded_and_never_reports_ready(monkeypatch, kind):
    monkeypatch.setattr(client, 'trusted_file', lambda _: True)
    def run(*args, **kwargs):
        if kind == 'timeout':
            raise client.subprocess.TimeoutExpired(args[0], 10)
        if kind == 'permission':
            raise PermissionError('private process details')
        return SimpleNamespace(returncode=1 if kind == 'failure' else 0,
            stdout=b'private process details' if kind == 'invalid' else b'x' * 16385 if kind == 'oversize'
            else json.dumps(ready()).encode())
    monkeypatch.setattr(client, '_run', run)
    value = client.invoke()
    assert value['blocked'] and not value['ready'] and not value['can_prepare']
    assert 'private process details' not in value['reason']


def test_status_validation_rejects_shape_and_cleans_text():
    for value in ([], None, {'schema': True}, dict(ready(), ready='true'), dict(ready(), reboot_requested=True)):
        assert client.clean(value)['blocked']
    value = client.clean(dict(ready(), reason='Safe\x00\n\u202etext' + 'x' * 1000, secret='not for UI'))
    assert value['reason'].startswith('Safetext') and len(value['reason']) == 240
    assert 'secret' not in value and value['settings_changed'] is False


def test_watch_is_lazy_single_worker_throttled_and_closeable():
    entered, release = threading.Event(), threading.Event()
    now, calls = [0.0], []
    def read():
        calls.append(1)
        entered.set()
        assert release.wait(2)
        return ready()
    watch = client.Watch(reader=read, clock=lambda: now[0])
    assert not calls
    assert watch.read()['blocked']
    assert entered.wait(1)
    for _ in range(20):
        watch.read(refresh=True)
    assert len(calls) == 1
    release.set()
    watch.worker.join(2)
    assert watch.read()['can_prepare']
    now[0] = 1.9
    watch.read(refresh=True)
    assert len(calls) == 1
    assert watch.close()
    now[0] = 99
    watch.read(refresh=True)
    assert len(calls) == 1


def test_client_context_refuses_source_checkout_or_alternate_settings(monkeypatch):
    monkeypatch.setattr(client, 'trusted_file', lambda _: True)
    assert not client.context_ready(client.CONFIG)
    monkeypatch.setattr(client, '__file__', str(client.APP / 'quartermaster/system/cap_profile_client.py'))
    assert client.context_ready(client.CONFIG)
    assert not client.context_ready(Path('/tmp/alternate.json'))


def test_trust_rejects_symlink_and_writable_parent(tmp_path, monkeypatch):
    path = tmp_path / 'helper.py'
    path.write_text('')
    # A non-root checkout or world-writable /tmp ancestor cannot be trusted.
    assert not client.trusted_file(path)
    link = tmp_path / 'linked.py'
    link.symlink_to(path)
    assert not client.trusted_file(link)


def test_app_request_leaves_settings_and_devices_to_normal_shutdown(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    app.cardputer = True
    cfg = deepcopy(app.cfg)
    monkeypatch.setattr(client, 'context_ready', lambda *_: True)
    monkeypatch.setattr(app, 'cap_profile_status', lambda **_: ready())
    monkeypatch.setattr(app.nodes, 'stop', lambda: pytest.fail('Request must not touch devices'))
    monkeypatch.setattr(app, 'save', lambda: pytest.fail('No setting writes'))
    assert app.cap_profile_request('lora')
    assert not app.running and app._cap_profile_target == 'lora'
    assert app.cfg == cfg


@pytest.mark.parametrize('kind', ['waiting', 'shutdown', 'flashing', 'profile', 'context', 'updating'])
def test_request_rechecks_busy_state_and_profile(tmp_path, monkeypatch, kind):
    app = make_app(tmp_path)
    app.cardputer = True
    cfg = deepcopy(app.cfg)
    monkeypatch.setattr(client, 'context_ready', lambda *_: kind != 'context')
    monkeypatch.setattr(app, 'cap_profile_status', lambda **_: client.failure() if kind == 'profile' else ready())
    if kind == 'waiting':
        app._drive_waits = True
    elif kind == 'shutdown':
        app.drive = SimpleNamespace(state='stopping')
    elif kind == 'flashing':
        monkeypatch.setattr(app, 'flashing', lambda: True)
    elif kind == 'updating':
        app.restart_for = 'other'
    assert not app.cap_profile_request('lora')
    assert app.running and app._cap_profile_target is None and app.cfg == cfg


def test_failed_cleanup_cancels_handoff(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    app._cap_profile_target = 'lora'
    def fail():
        raise OSError('close failed')
    monkeypatch.setattr(app, '_shutdown', fail)
    with pytest.raises(OSError):
        app.shutdown()
    assert app._cap_profile_target is None


def test_handoff_has_no_root_arguments_or_shell(monkeypatch):
    calls = []
    monkeypatch.setattr(client, 'context_ready', lambda: True)
    monkeypatch.setattr(client.os, 'execv', lambda exe, args: calls.append((exe, args)))
    assert client.handoff('lora') is False
    assert calls == [('/usr/bin/python3', ['/usr/bin/python3', '-I', '-B', str(client.CLIENT), '--activate', 'lora'])]
    assert not client.handoff('bad') and len(calls) == 1


def test_notice_is_consumed_once_without_saving_preferences(monkeypatch):
    monkeypatch.setenv(client.NOTICE, json.dumps(ready()))
    assert client.notice()['can_prepare']
    assert client.notice() is None


@pytest.mark.parametrize('kind', ['timeout', 'invalid', 'shape', 'oversize', 'failure'])
def test_lora_request_survives_an_uncertain_helper_outcome(monkeypatch, kind):
    monkeypatch.setattr(client, 'trusted_file', lambda _: True)

    def run(*args, **kwargs):
        if kind == 'timeout':
            raise client.subprocess.TimeoutExpired(args[0], 30)
        return SimpleNamespace(returncode=1 if kind == 'failure' else 0,
            stdout=b'not JSON' if kind == 'invalid' else b'{}' if kind == 'shape' else
            b'x' * 16385 if kind == 'oversize' else json.dumps(ready()).encode())

    monkeypatch.setattr(client, '_run', run)
    result = client.invoke('lora')
    assert result['requested_profile'] == 'lora'
    assert result['outcome_uncertain'] and result['blocked'] and not result['ready']
    assert 'outcome unknown' in result['reason']
    assert 'No changes made' not in result['reason']
    monkeypatch.setenv(client.NOTICE, json.dumps(result))
    assert client.notice() == result


def test_refused_selection_preserves_target_and_owner_reason(monkeypatch):
    monkeypatch.setattr(client, 'trusted_file', lambda _: True)
    refused = dict(client.failure('GPS device is in use (PID 321)', 'selection_blocked'),
                   requested_profile='scout')
    monkeypatch.setattr(client, '_run', lambda *a, **k:
                        SimpleNamespace(returncode=1, stdout=json.dumps(refused).encode()))
    result = client.invoke('lora')
    assert result['requested_profile'] == 'lora', 'The actual fixed command owns the request target'
    assert result['reason'] == refused['reason'] and result['blocked']
    assert not result.get('outcome_uncertain')


def test_selection_target_survives_failure_before_helper_start(monkeypatch):
    monkeypatch.setattr(client, 'trusted_file', lambda _: False)
    monkeypatch.setattr(client, '_run', lambda *a, **k: pytest.fail('Untrusted helper must not run'))
    result = client.invoke('lora')
    assert result['requested_profile'] == 'lora'
    assert 'No changes made' in result['reason'] and not result.get('outcome_uncertain')


def test_optional_profile_fields_and_busy_reason_are_validated():
    for name in ('requested_profile', 'intended_profile'):
        for value in ('lora', 'scout', None):
            assert client.clean(dict(ready(), **{name: value}))[name] == value
        assert client.clean(dict(ready(), **{name: '../other'}))['code'] == 'invalid_reply'
    result = client.clean(dict(ready(), busy_reason='GPS\x00\n\u202e owner' + 'x' * 300))
    assert result['busy_reason'].startswith('GPS owner') and len(result['busy_reason']) == 240


def test_damaged_operation_notice_does_not_claim_no_changes(monkeypatch):
    monkeypatch.setenv(client.NOTICE, '{}')
    result = client.notice()
    assert result['outcome_uncertain'] and result['blocked']
    assert 'No changes made' not in result['reason']
    assert client.notice() is None


@pytest.mark.parametrize('reason', [None, '', '   ', 37, 'missing'])
@pytest.mark.parametrize('blocked', [False, True])
@pytest.mark.parametrize('action', ['activate', 'select'])
def test_mutation_without_usable_reason_has_uncertain_outcome(monkeypatch, reason, blocked, action):
    monkeypatch.setattr(client, 'trusted_file', lambda _: True)
    reply = dict(client.failure(code='selection_blocked' if blocked else 'runtime_active'),
                 active_profile='lora', prepared_profile='lora', blocked=blocked)
    if reason == 'missing':
        reply.pop('reason')
    else:
        reply['reason'] = reason
    monkeypatch.setattr(client, '_run', lambda *a, **k:
                        SimpleNamespace(returncode=1 if blocked else 0, stdout=json.dumps(reply).encode()))
    result = client.invoke('lora', action=action)
    assert result['requested_profile'] == 'lora' and result['outcome_uncertain']
    assert result['reason'] == (client.ACTIVATION_UNCERTAIN if action == 'activate' else client.UNCERTAIN)
    assert result['blocked'] and not result['ready'] and result['requested_action'] == action
    assert 'No changes made' not in result['reason']


@pytest.mark.parametrize('refused', [False, True])
@pytest.mark.parametrize('action', ['activate', 'select'])
def test_installed_wrapper_keeps_target_and_result_across_app_restart(monkeypatch, refused, action):
    from quartermaster.system import launcher
    from tools import cap_profile_client as entry

    result = (client.failure('GPS device is in use (PID 321)', 'selection_blocked') if refused else
              dict(ready(), prepared_profile='lora', ready=False, pending=True, code='boot_pending',
                   reason='Prepared for the next normal boot.') if action == 'select' else
              dict(ready(), active_profile='lora', runtime_profile='lora', ready=False, pending=True,
                   code='runtime_active', reason='Runtime host profile active. Check the fitted cap separately.'))
    # Even a helper response without a target must retain the wrapper's explicit choice.
    expected = dict(result, requested_profile='lora', requested_action=action)
    calls, inherited = [], [False]
    monkeypatch.setattr(entry, '__file__', str(entry.APP / 'tools/cap_profile_client.py'))
    monkeypatch.setattr(entry.sys, 'path', list(entry.sys.path))
    monkeypatch.setenv(client.NOTICE, '')

    def context_ready():
        calls.append(('context',))
        return True

    def invoke(target, *, action):
        calls.append(('invoke', action, target))
        return result

    @contextmanager
    def across_exec():
        inherited[0] = True
        calls.append(('inherit',))
        try:
            yield
        finally:
            inherited[0] = False
            calls.append(('restore',))

    def restart(executable, argv):
        assert inherited[0]
        calls.append(('exec', executable, argv, json.loads(entry.os.environ[client.NOTICE])))

    monkeypatch.setattr(client, 'context_ready', context_ready)
    monkeypatch.setattr(client, 'invoke', invoke)
    monkeypatch.setattr(launcher, 'across_exec', across_exec)
    monkeypatch.setattr(entry.os, 'chdir', lambda path: calls.append(('chdir', path)))
    monkeypatch.setattr(entry.os, 'execv', restart)
    assert entry.main(['--' + action, 'lora']) == 2, 'Only the exec stub returns to the wrapper'
    assert calls == [('context',), ('invoke', action, 'lora'), ('chdir', entry.APP), ('inherit',),
                     ('exec', client.PYTHON,
                      [client.PYTHON, '-B', '-m', 'quartermaster', '--no-splash'], expected),
                     ('restore',)]
    assert not inherited[0]


def test_runtime_refusal_never_falls_back_to_boot_preparation(monkeypatch):
    calls = []
    monkeypatch.setattr(client, 'trusted_file', lambda _: True)
    refused = client.failure('Runtime switching is unavailable on this host.', 'runtime_blocked')

    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=1, stdout=json.dumps(refused).encode())

    monkeypatch.setattr(client, '_run', run)
    result = client.invoke('lora')
    assert result['blocked'] and result['requested_action'] == 'activate'
    assert len(calls) == 1 and calls[0][-2:] == ['--activate', 'lora']
    assert all('--select' not in args for args in calls)


def test_legacy_boot_preparation_requires_its_explicit_action(monkeypatch):
    calls = []
    monkeypatch.setattr(client, 'trusted_file', lambda _: True)
    monkeypatch.setattr(client, '_run', lambda args, **kwargs:
                        calls.append(args) or SimpleNamespace(returncode=0, stdout=json.dumps(ready()).encode()))
    assert client.invoke('lora', action='select')['requested_action'] == 'select'
    assert calls[0][-2:] == ['--select', 'lora']
    assert client.invoke('lora', action='reboot')['blocked'] and len(calls) == 1


@pytest.mark.parametrize('probe', [False, True])
def test_restore_has_fixed_targetless_handoff_and_preserves_probe(monkeypatch, probe):
    calls = []
    monkeypatch.setattr(client, 'context_ready', lambda: True)
    monkeypatch.setattr(client.os, 'execv', lambda exe, args: calls.append((exe, args)))
    assert client.handoff(action='restore', probe=probe) is False
    assert calls == [(client.PYTHON, [client.PYTHON, '-I', '-B', str(client.CLIENT),
                                    '--restore', *(['--probe'] if probe else [])])]
    assert not client.handoff('scout', action='restore') and len(calls) == 1


def test_remember_and_restore_use_only_fixed_helper_commands(monkeypatch):
    calls = []
    monkeypatch.setattr(client, 'trusted_file', lambda _: True)
    monkeypatch.setattr(client, '_run', lambda args, **kwargs:
                        calls.append((args, kwargs['timeout'])) or
                        SimpleNamespace(returncode=0, stdout=json.dumps(ready()).encode()))
    assert client.invoke('lora', action='remember')['requested_profile'] == 'lora'
    assert client.invoke(action='restore')['requested_action'] == 'restore'
    assert calls[0][0][-2:] == ['--remember', 'lora'] and calls[0][1] == 30
    assert calls[1][0][-1:] == ['--restore'] and calls[1][1] == 30
    assert client.invoke('lora', action='restore')['blocked'] and len(calls) == 2


def test_runtime_fields_are_validated_without_claiming_cap_response():
    value = client.clean(dict(ready(), runtime_reason='Host ready\x00\u202e', runtime_pending=False))
    assert value['runtime_supported'] and value['can_activate'] and value['runtime_profile'] == 'scout'
    assert value['runtime_reason'] == 'Host ready' and value['hardware_verified'] is False
    for field in ('runtime_supported', 'can_activate', 'runtime_pending'):
        assert client.clean(dict(ready(), **{field: 'true'}))['blocked']
    assert client.clean(dict(ready(), runtime_profile='other'))['blocked']


def test_actual_confirmation_request_and_handoff_use_runtime_only(tmp_path, monkeypatch):
    from quartermaster.__main__ import handoff_cap_request
    from quartermaster.ui.cap_switch import CapSwitch
    from tests.test_ui import press

    app = make_app(tmp_path)
    before, fix = deepcopy(app.cfg), app.gps.snapshot()
    monkeypatch.setattr(client, 'context_ready', lambda *_: True)
    monkeypatch.setattr(app, 'cap_profile_status', lambda **_: ready())
    app.push(CapSwitch('lora'))
    press(app, 'ENTER', 'Y')
    assert not app.running and app._cap_profile_target == 'lora'
    assert app.cfg == before and app.gps.snapshot() == fix
    calls = []
    monkeypatch.setattr(client, 'handoff', lambda target, **kwargs: calls.append((target, kwargs)))
    app.shutdown()
    handoff_cap_request(app, SimpleNamespace(is_alive=lambda: False))
    assert calls == [('lora', {'action': 'remember'})]
    assert app.cfg == before


def test_boot_preparation_support_does_not_authorize_runtime_request(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    before = deepcopy(app.cfg)
    monkeypatch.setattr(client, 'context_ready', lambda *_: True)
    status = dict(ready(), can_activate=False, runtime_supported=False, runtime_reason='Runtime unavailable')
    monkeypatch.setattr(app, 'cap_profile_status', lambda **_: status)
    assert not app.cap_profile_request('lora')
    assert app.running and app._cap_profile_target is None and app.cfg == before
    assert app.toast_text == 'Runtime unavailable'


@pytest.mark.parametrize('failure', ['gps', 'cleanup', 'watch'])
def test_incomplete_cleanup_never_starts_runtime_helper(tmp_path, monkeypatch, caplog, failure):
    from quartermaster.__main__ import handoff_cap_request

    app = make_app(tmp_path)
    app._cap_profile_target = 'lora'
    monkeypatch.setattr(client, 'handoff', lambda *a, **k: pytest.fail('Cleanup failure must not call the helper'))
    if failure == 'cleanup':
        def refused():
            raise OSError('cleanup incomplete')
        monkeypatch.setattr(app, '_shutdown', refused)
        with pytest.raises(OSError):
            app.shutdown()
    elif failure == 'watch':
        app._cap_profile_watch = SimpleNamespace(close=lambda: False)
        app.shutdown()
        assert 'profile status worker has not stopped' in caplog.text
    assert handoff_cap_request(app, SimpleNamespace(is_alive=lambda: failure == 'gps')) is False
    if failure == 'gps':
        assert 'GPS cleanup has not finished' in caplog.text
