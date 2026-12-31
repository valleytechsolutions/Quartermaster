from contextlib import contextmanager
import json
import stat
import subprocess
from types import SimpleNamespace

import pytest

from quartermaster.system import update_client as client


@pytest.mark.parametrize('value,expected', [
    ('1.5.17', True), ('0.0.0', True), ('999999.999999.999999', True),
    ('01.5.17', False), ('1.5', False), ('1.5.17~rc1', False),
    ('v1.5.17', False), ('1.5.17\n', False), ('1.5.1000000', False),
    ('1.5.17 --force', False), ('', False), (None, False), (1517, False),
])
def test_helper_argument_and_release_metadata_use_same_version_contract(value, expected):
    from quartermaster.online import update_release
    assert client.version(value) is expected
    assert update_release.version(value) is expected


def result(success=False, **fields):
    value = dict(schema=1, success=success, outcome_uncertain=False, restart_safe=True,
                 reason='Installed and configured.' if success else 'Update refused before installation.')
    if success:
        value['version'] = '1.5.18'
    return dict(value, **fields)


@pytest.mark.parametrize('reply', [{}, result(True, reason=''), result(True, restart_safe=False),
    result(True, outcome_uncertain=True), result(True, version='1.5.18~rc1'), result(False, restart_safe='yes')])
def test_unusable_results_never_claim_success_or_authorize_relaunch(reply):
    cleaned = client.clean(reply)
    assert not cleaned['success'] and cleaned['outcome_uncertain'] and not cleaned['restart_safe']


@pytest.mark.parametrize('platform', ['cardputer', 'pi'])
def test_invocation_uses_only_fixed_root_helper_and_validated_platform(monkeypatch, platform):
    calls = []
    monkeypatch.setattr(client, 'installed_platform', lambda: platform)
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout=json.dumps(result(True)).encode(), stderr=b'')
    monkeypatch.setattr(client.subprocess, 'run', run)
    assert client.invoke(platform, '1.5.18')['success']
    args, kwargs = calls[0]
    assert args == ['/usr/bin/sudo', '-n', client.PYTHON, '-I', '-B', str(client.HELPER),
                    '--platform', platform, '--version', '1.5.18']
    assert kwargs['close_fds'] and kwargs['stdin'] == subprocess.DEVNULL and 'shell' not in kwargs
    assert not client.invoke('wrong', '1.5.18')['success']
    assert len(calls) == 1


@pytest.mark.parametrize('mode', ['timeout', 'empty', 'invalid', 'wrong_version', 'nonzero_success'])
def test_uncertain_install_never_relaunches_or_retries(monkeypatch, mode):
    calls = []
    monkeypatch.setattr(client, 'installed_platform', lambda: 'cardputer')
    def run(args, **kwargs):
        calls.append(args)
        if mode == 'timeout':
            raise subprocess.TimeoutExpired(args, 480)
        reply = result(True, version='1.5.19') if mode == 'wrong_version' else result(True)
        raw = b'' if mode == 'empty' else b'{' if mode == 'invalid' else json.dumps(reply).encode()
        return SimpleNamespace(returncode=1 if mode in ('empty', 'nonzero_success') else 0, stdout=raw, stderr=b'')
    monkeypatch.setattr(client.subprocess, 'run', run)
    value = client.invoke('cardputer', '1.5.18')
    assert not value['success'] and value['outcome_uncertain'] and not value['restart_safe']
    assert len(calls) == 1


def test_missing_sudo_permission_reopens_existing_app_with_clear_reason(monkeypatch):
    monkeypatch.setattr(client, 'installed_platform', lambda: 'pi')
    monkeypatch.setattr(client.subprocess, 'run', lambda *a, **k:
                        SimpleNamespace(returncode=1, stdout=b'', stderr=b'sudo: a password is required\n'))
    value = client.invoke('pi', '1.5.18')
    assert value['restart_safe'] and not value['outcome_uncertain'] and 'permission' in value['reason']


@pytest.mark.parametrize('platform,display', [('cardputer', 'cardputer'), ('pi', 'st7735-128'), ('pi', 'st7789-240')])
@pytest.mark.parametrize('outcome', ['success', 'refusal', 'uncertain'])
def test_actual_wrapper_preserves_result_display_and_safe_restart_boundary(monkeypatch, platform, display, outcome):
    from tools import update_client as entry
    monkeypatch.setenv(client.NOTICE, '')  # The wrapper sets it for the app it starts; restore it afterwards.
    root = client.ROOTS[platform].absolute()
    monkeypatch.setattr(entry, 'ROOTS', tuple(p.absolute() for p in entry.ROOTS))
    monkeypatch.setattr(client, 'ROOTS', {key: path.absolute() for key, path in client.ROOTS.items()})
    value = result(outcome == 'success') if outcome != 'uncertain' else client.failure()
    calls = []
    monkeypatch.setattr(entry, '__file__', str(root / 'tools/update_client.py'))
    monkeypatch.setattr(entry.sys, 'path', list(entry.sys.path))
    monkeypatch.setattr(client, 'installed_platform', lambda: platform)
    monkeypatch.setattr(client, 'invoke', lambda *args: calls.append(('invoke', args)) or value)
    @contextmanager
    def inherit():
        calls.append(('inherit',))
        yield
    monkeypatch.setattr(client, 'across_exec', inherit)
    monkeypatch.setattr(entry.os, 'chdir', lambda path: calls.append(('chdir', path)))
    monkeypatch.setattr(entry.os, 'execv', lambda executable, args:
                        calls.append(('exec', executable, args, json.loads(entry.os.environ[client.NOTICE]))))
    args = ['--version', '1.5.18', '--display', display]
    if platform == 'pi':
        args += ['--pi-aio-config', '/etc/quartermaster/aio.json']
    assert entry.main(args) == (0 if outcome == 'uncertain' else 2)
    assert calls[0] == ('invoke', (platform, '1.5.18'))
    if outcome == 'uncertain':
        assert len(calls) == 1
    else:
        restart = ['--display', display, '--no-splash']
        if platform == 'pi':
            restart += ['--pi-aio-config', '/etc/quartermaster/aio.json']
        assert calls[-1] == ('exec', client.PYTHON, [client.PYTHON, '-B', '-m', 'quartermaster', *restart], value)


def test_handoff_preserves_launcher_and_linked_hat_descriptor_only_during_exec(monkeypatch):
    from quartermaster.system import launcher
    calls, states = [], {71: False}
    monkeypatch.setenv('QUARTERMASTER_HAT_FD', '71')
    fstat, get_inheritable, set_inheritable = client.os.fstat, client.os.get_inheritable, client.os.set_inheritable
    monkeypatch.setattr(client.os, 'fstat', lambda fd: SimpleNamespace(st_mode=stat.S_IFSOCK | 0o600)
                        if fd == 71 else fstat(fd))
    monkeypatch.setattr(client.os, 'get_inheritable', lambda fd: states[fd] if fd == 71 else get_inheritable(fd))
    monkeypatch.setattr(client.os, 'set_inheritable', lambda fd, value: states.update({fd: value})
                        if fd == 71 else set_inheritable(fd, value))
    @contextmanager
    def inherit():
        calls.append('launcher')
        yield
    monkeypatch.setattr(launcher, 'across_exec', inherit)
    monkeypatch.setattr(client, 'installed_platform', lambda: 'pi')
    def execute(executable, args):
        assert states[71]
        calls.append(args)
        raise OSError('exec refused')
    monkeypatch.setattr(client.os, 'execv', execute)
    with pytest.raises(OSError):
        client.handoff('pi', '1.5.18', 'st7789-240')
    assert not states[71] and calls[0] == 'launcher'
    assert calls[1][-4:] == ['--version', '1.5.18', '--display', 'st7789-240']


def test_damaged_notice_is_consumed_once_without_success(monkeypatch):
    monkeypatch.setenv(client.NOTICE, '{}')
    assert client.notice()['outcome_uncertain']
    assert client.notice() is None


@pytest.mark.parametrize('platform,display', [('pi', 'cardputer'), ('cardputer', 'st7789-240'), ('pi', 'r36max')])
def test_wrong_package_display_cannot_reach_install_handoff(monkeypatch, platform, display):
    monkeypatch.setattr(client, 'installed_platform', lambda: platform)
    monkeypatch.setattr(client.os, 'execv', lambda *a: pytest.fail('Wrong display must not execute a client'))
    with pytest.raises(ValueError):
        client.handoff(platform, '1.5.18', display)
