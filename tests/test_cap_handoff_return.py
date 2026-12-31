"""A cap handoff remains visible, bounded and distinct from system reboot."""
from copy import deepcopy
from contextlib import contextmanager
import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quartermaster import __main__ as main
from quartermaster.system import cap_profile_client as client
from tools import cap_profile_client as wrapper


@pytest.mark.skipif(os.name != 'posix', reason='Installed owner lifecycle is POSIX')
def test_timed_out_owner_finishes_without_losing_its_output_or_being_killed(tmp_path, monkeypatch):
    import fcntl
    completed = tmp_path / 'completed'
    started, lock, release = tmp_path / 'started', tmp_path / 'owner.lock', tmp_path / 'release'
    processes = []
    popen = subprocess.Popen

    def start(*args, **kwargs):
        assert kwargs['start_new_session'] is True
        process = popen(*args, **kwargs)
        processes.append(process)
        deadline = time.monotonic() + 3
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert started.exists()
        return process

    monkeypatch.setattr(client.subprocess, 'Popen', start)
    code = ('import fcntl,pathlib,sys,time; lock=open(sys.argv[3],"w"); '
            'fcntl.flock(lock,fcntl.LOCK_EX); pathlib.Path(sys.argv[2]).touch(); '
            'deadline=time.monotonic()+5\n'
            'while not pathlib.Path(sys.argv[4]).exists() and time.monotonic()<deadline: time.sleep(.01)\n'
            'sys.stdout.write("owner completed"); sys.stdout.flush(); '
            'pathlib.Path(sys.argv[1]).write_text("finished")')
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            client._run([sys.executable, '-c', code, str(completed), str(started), str(lock), str(release)], mutation=True,
                        timeout=.05, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL, close_fds=True, check=False)
        assert processes[0].poll() is None, 'The timeout must not terminate an unfinished owner'
        assert os.getsid(processes[0].pid) == processes[0].pid
        with lock.open('rb') as held:
            with pytest.raises(BlockingIOError):
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        release.touch()
        assert processes[0].wait(timeout=3) == 0
        assert completed.read_text() == 'finished'
        with lock.open('rb') as released:
            fcntl.flock(released, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()  # Only this test's synthetic child after a failed assertion.
                process.wait(timeout=3)


def test_owner_reply_is_bounded_without_pipe_eof_dependency(monkeypatch):
    def start(args, *, stdout, **kwargs):
        stdout.write(b'x' * 20000)
        return SimpleNamespace(returncode=0, wait=lambda timeout: 0)
    monkeypatch.setattr(client.subprocess, 'Popen', start)
    result = client._run(['fixed-helper'], mutation=True, timeout=30,
                         stdout=subprocess.PIPE, check=False)
    assert len(result.stdout) == 16385


def test_error_after_owner_start_is_uncertain_not_a_claim_that_nothing_changed(monkeypatch):
    monkeypatch.setattr(client, 'trusted_file', lambda _: True)
    def start(*args, **kwargs):
        def wait(timeout):
            raise OSError('private wait failure')
        return SimpleNamespace(wait=wait)
    monkeypatch.setattr(client.subprocess, 'Popen', start)
    result = client.invoke('scout', action='remember')
    assert result['blocked'] and result['outcome_uncertain']
    assert result['requested_profile'] == 'scout'
    assert 'private' not in result['reason'] and 'No changes made' not in result['reason']


@pytest.mark.parametrize('outcome', ['ready', 'refused', 'timeout'])
def test_scout_selection_returns_to_app_with_exact_outcome_once(monkeypatch, outcome):
    from quartermaster.system import launcher
    calls = []
    monkeypatch.setattr(wrapper, '__file__', str(wrapper.APP / 'tools/cap_profile_client.py'))
    monkeypatch.setattr(wrapper.sys, 'path', list(wrapper.sys.path))
    monkeypatch.setattr(client, 'context_ready', lambda: True)
    monkeypatch.setattr(client, 'trusted_file', lambda _: True)
    monkeypatch.setenv(client.NOTICE, '')
    def run(args, **kwargs):
        calls.append(args)
        if outcome == 'timeout':
            raise subprocess.TimeoutExpired(args, 30)
        reply = dict(client.failure('Owner refused' if outcome == 'refused' else 'Scout host ready'),
                     blocked=outcome == 'refused', ready=outcome == 'ready',
                     active_profile='scout', runtime_profile='scout', remembered_profile='scout')
        return SimpleNamespace(returncode=int(outcome == 'refused'), stdout=json.dumps(reply).encode())
    monkeypatch.setattr(client, '_run', run)
    monkeypatch.setattr(wrapper.os, 'chdir', lambda _: None)
    restarts = []
    monkeypatch.setattr(wrapper.os, 'execv', lambda exe, args: restarts.append((exe, args)))
    @contextmanager
    def inherited():
        yield
    monkeypatch.setattr(launcher, 'across_exec', inherited)
    assert wrapper.main(['--remember', 'scout']) == 2
    assert len(calls) == 1 and calls[0][-2:] == ['--remember', 'scout']
    assert restarts == [(client.PYTHON, [client.PYTHON, '-B', '-m', 'quartermaster', '--no-splash'])]
    result = client.notice()
    assert result['requested_profile'] == 'scout' and result['requested_action'] == 'remember'
    assert result['blocked'] is (outcome != 'ready')
    assert bool(result.get('outcome_uncertain')) is (outcome == 'timeout')
    assert client.notice() is None


@pytest.mark.parametrize('stage', ['context', 'chdir', 'exec'])
def test_failed_app_return_reports_to_launcher_without_repeating_owner(monkeypatch, stage):
    from quartermaster.system import launcher
    calls = []
    monkeypatch.setattr(wrapper, '__file__', str(wrapper.APP / 'tools/cap_profile_client.py'))
    monkeypatch.setattr(wrapper.sys, 'path', list(wrapper.sys.path))
    monkeypatch.setenv(client.NOTICE, '')
    monkeypatch.setattr(client, 'context_ready', lambda: stage != 'context')
    monkeypatch.setattr(client, 'invoke', lambda *a, **k: calls.append('owner') or client.failure())
    monkeypatch.setattr(wrapper, 'return_failure', lambda: calls.append('visible failure') or 2)
    def fail():
        raise OSError('cannot reopen')
    monkeypatch.setattr(wrapper.os, 'chdir', lambda _: fail() if stage == 'chdir' else None)
    monkeypatch.setattr(wrapper.os, 'execv', lambda *_: fail())
    @contextmanager
    def inherited():
        yield
    monkeypatch.setattr(launcher, 'across_exec', inherited)
    assert wrapper.main(['--remember', 'scout']) == 2
    assert calls == ([] if stage == 'context' else ['owner']) + ['visible failure']


def test_failure_frame_is_retained_with_no_display_owner_left(monkeypatch, capsys):
    from quartermaster.ui import display
    panel = Mock(width=320, height=170)
    monkeypatch.setattr(display, 'FramebufferDisplay', lambda: panel)
    assert wrapper.return_failure() == 2
    assert panel.show.call_count == 1
    panel.close.assert_called_once_with(clear=False)
    assert 'Open it from the launcher' in capsys.readouterr().err


@pytest.mark.parametrize('target,power_failure,gps_alive', [
    (None, False, False), ('scout', False, False), (None, True, False), ('scout', False, True)])
def test_entry_claims_scout_before_gps_and_releases_resources_before_handoff(
        tmp_path, monkeypatch, target, power_failure, gps_alive):
    from quartermaster.logbook import gnss
    from quartermaster.modes import engine
    from quartermaster.nodes import scout_companion, scout_route
    from quartermaster.system import cap_startup, config, power, topboard
    from quartermaster.ui import app as ui, display, keys
    settings = dict(top_board='standard', top_usb=False, gps_source='/dev/ttyUSB0', deep_scan=True)
    before, calls, token = deepcopy(settings), [], object()
    monkeypatch.setattr(main.os, 'umask', lambda _: None)
    monkeypatch.setattr(main.signal, 'signal', lambda *_: None)
    monkeypatch.setattr(config, 'load', lambda: settings)
    monkeypatch.setattr(cap_startup, 'begin', lambda **_: '')
    monkeypatch.setattr(scout_route, 'effective', lambda _: 'auto')
    monkeypatch.setattr(scout_route, 'reserved', lambda *a, **k: True)
    monkeypatch.setattr(engine, 'DEFAULT_ROOT', tmp_path)
    board = SimpleNamespace(active=False, gps_enabled=False, prepare=lambda: calls.append('board prepared'),
                            close=lambda: calls.append('board closed'))
    monkeypatch.setattr(topboard, 'TopBoard', lambda *a, **k: board)
    class Rails:
        def __init__(self, paths=power.RAILS):
            self.paths = list(paths)
        def restore(self, owner):
            assert owner is token
            calls.append('power released')
        def restore_all(self):
            calls.append('rails closed')
    monkeypatch.setattr(power, 'Rails', Rails)
    def claim(rails, profile, **kwargs):
        assert calls == ['board prepared'] and kwargs == dict(cardputer=True)
        calls.append('power claimed')
        if power_failure:
            raise OSError('Scout power is unavailable; no GPIO connection opened')
        return token
    monkeypatch.setattr(scout_companion, 'runtime_power_claim', claim)
    class GPS:
        allow_uart = True
        def __init__(self, selected, *, candidates, rails, power):
            assert calls[-1] == 'power claimed' and selected == '/dev/ttyUSB0'
            self.rails = rails
            calls.append('gps created')
        def run(self, stopped):
            assert stopped.wait(5)
            calls.append('gps stopped')
    monkeypatch.setattr(gnss, 'GPS', GPS)
    if gps_alive:
        # Model a GPS owner that survived its bounded shutdown join.
        monkeypatch.setattr(main.threading, 'Thread', lambda **_: Mock(is_alive=lambda: True))
    panel = Mock()
    panel.show.side_effect = lambda _: calls.append('progress shown')
    panel.close.side_effect = lambda **kw: calls.append(('display closed', kw))
    monkeypatch.setattr(display, 'FramebufferDisplay', lambda: panel)
    monkeypatch.setattr(keys, 'EvdevInput', Mock)
    def app(panel, keyboard, gps, cfg, **options):
        assert cfg == before and options['cap'].reserved
        if power_failure:
            assert gps.allow_uart is False and power.RAILS[0] not in gps.rails.paths
            assert power.RAILS[1] in gps.rails.paths
            assert options['top_connector_fault'] and options['cap_startup_reason']
        return Mock(logs_dir=tmp_path, _update_target=None, _cap_profile_target=target, restart_for=None)
    monkeypatch.setattr(ui, 'App', app)
    def handoff(chosen, **kwargs):
        assert chosen == 'scout' and kwargs == dict(action='remember')
        assert calls[-1][0] == 'display closed'
        calls.append('owner requested')
    monkeypatch.setattr(client, 'handoff', handoff)
    assert main.main(['--no-splash'], scout_profile=object()) == 0
    if not gps_alive:
        assert calls.index('gps stopped') < calls.index('rails closed')
    assert ('progress shown' in calls) is bool(target)
    assert ('display closed', dict(clear=False) if target and not gps_alive else {}) in calls
    assert ('owner requested' in calls) is bool(target and not gps_alive)
    assert ('power released' in calls) is not power_failure
    assert settings == before
