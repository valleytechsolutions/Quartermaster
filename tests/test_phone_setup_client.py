"""Fixed bootstrap and pipe protocol; never launch sudo or touch a network."""

import builtins
import io
import os
import stat
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from quartermaster.system import phone_setup_client as client
from tools import phone_setup_network as helper


def test_command_has_only_fixed_installed_targets():
    for root in client.ROOTS:
        args = client.command(root)
        assert args[:6] == ['/usr/bin/sudo', '-n', '/usr/bin/python3', '-I', '-B', '-c']
        assert str(root / 'tools/phone_setup_network.py') in args[6]
        assert args[6].startswith('"Quartermaster phone setup Wi-Fi";')
    with pytest.raises(client.Refused):
        client.command(client.Path('/tmp/untrusted'))
    assert client.installed_root() is None


@pytest.mark.parametrize('problem', [None, 'nonroot', 'mapped-root', 'writable-directory', 'foreign-owner',
    'writable-file', 'hardlink', 'fifo', 'oversize', 'short-read', 'changed', 'symlink'])
def test_bootstrap_executes_only_stable_trusted_buffer(problem):
    payload = b'import probe\nprobe.executed += 1\n'
    opened, closed, offsets, snapshots = [], [], {}, {}
    probe = SimpleNamespace(executed=0)
    fake_sys = SimpleNamespace(argv=[])

    def open_fd(name, flags, dir_fd=None):
        final = name == 'phone_setup_network.py'
        assert flags & os.O_NOFOLLOW
        if final:
            assert flags & os.O_NONBLOCK
            if problem == 'symlink':
                raise OSError('synthetic link refused')
        else:
            assert flags & os.O_DIRECTORY
        fd = len(opened) + 10
        opened.append((fd, final))
        offsets[fd] = 0
        return fd

    def fstat(fd):
        final = dict(opened)[fd]
        snapshots[fd] = snapshots.get(fd, 0) + 1
        mode = stat.S_IFREG | 0o644 if final else stat.S_IFDIR | 0o755
        if final and problem == 'fifo':
            mode = stat.S_IFIFO | 0o600
        if (final and problem == 'writable-file') or (not final and problem == 'writable-directory'):
            mode |= 0o020
        return SimpleNamespace(st_dev=1, st_ino=fd, st_mode=mode,
            st_uid=1000 if final and problem == 'foreign-owner' else 0, st_gid=0,
            st_nlink=2 if final and problem == 'hardlink' else 1,
            st_size=131073 if problem == 'oversize' else len(payload), st_mtime_ns=1,
            st_ctime_ns=snapshots[fd] if final and problem == 'changed' else 1)

    def read(fd, count):
        source = payload[:-1] if problem == 'short-read' else payload
        offset = offsets[fd]
        offsets[fd] += count
        return source[offset:offset + count]

    fake_os = SimpleNamespace(open=open_fd, close=closed.append, fstat=fstat, read=read,
        geteuid=lambda: 1000 if problem == 'nonroot' else 0,
        **{name: getattr(os, name) for name in ('O_RDONLY', 'O_DIRECTORY', 'O_NOFOLLOW', 'O_NONBLOCK')})
    modules = {'os': fake_os, 'stat': stat, 'sys': fake_sys, 'probe': probe}
    fake_builtins = dict(vars(builtins), __import__=lambda name, *args: modules[name],
        open=lambda *args: io.StringIO('0 1000 1' if problem == 'mapped-root' else '0 0 4294967295'))
    # The real bootstrap executes the already-read bytes in a new globals dict.
    # Supply the same isolated import fixture to that inner exec, never real files.
    real_exec = builtins.exec
    fake_builtins['exec'] = lambda code, scope: real_exec(code, dict(scope, __builtins__=fake_builtins))
    source = client.command(client.ROOTS[0])[6]
    if problem is None:
        real_exec(source, {'__builtins__': fake_builtins})
        assert probe.executed == 1 and len([item for item in opened if item[1]]) == 1
        assert fake_sys.argv == [str(client.ROOTS[0] / 'tools/phone_setup_network.py')]
    else:
        with pytest.raises(SystemExit) as exc:
            real_exec(source, {'__builtins__': fake_builtins})
        assert exc.value.code == 78 and probe.executed == 0
    assert closed == [fd for fd, _ in reversed(opened)]


SCRIPT = r'''
import json, sys, time
mode = sys.argv[1]
def emit(**frame):
    value = dict(protocol=2)
    value.update(frame)
    print(json.dumps(value), flush=True)
if mode.startswith('exit'):
    sys.exit(int(mode[4:]))
if mode == 'oldprotocol':
    print('{"protocol":1,"state":"trusted"}', flush=True)
    sys.exit(0)
if mode == 'late':
    time.sleep(.25)
emit(state='trusted')
if mode == 'duplicate':
    emit(state='trusted')
if mode == 'oversize':
    print('x' * 3000, flush=True)
for line in sys.stdin:
    command = line.strip()
    if command == 'start':
        if mode == 'late':
            sys.exit(99)
        frame = dict(state='ready', ssid='Quartermaster-ABCD', password='0123456789ab',
            address='10.42.0.1', expires=time.clock_gettime(time.CLOCK_BOOTTIME) + 899)
        if mode == 'badaddress': frame['address'] = 42
        if mode == 'loopback': frame['address'] = '127.0.0.1'
        if mode == 'boolean': frame['protocol'] = True
        emit(**frame)
    elif command == 'serve':
        emit(state='serving')
    elif command in ('close', 'finish'):
        if mode != 'missingclosing': emit(state='closing', error=42 if mode == 'badclosing' else '')
        if mode == 'truncated':
            sys.stdout.write('{"protocol":2,"state":"closed"')
        elif mode != 'noack':
            emit(state='closed', outcome='invalid' if mode == 'invalidclosed' else 'restored', error='')
            if mode == 'conflicting': emit(state='closed', outcome='unconfirmed', error='')
        break
'''


def synthetic(mode):
    observed = []

    def launch(args, **kwargs):
        assert args == client.command(client.ROOTS[0])
        assert kwargs['cwd'] == '/' and kwargs['close_fds'] is True
        assert kwargs['env'] == {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'}
        observed.append(args)
        # Deliberately replace the fixed production command with an unprivileged
        # synthetic child. This test does not execute the bootstrap or helper.
        return subprocess.Popen([sys.executable, '-u', '-c', SCRIPT, mode], **kwargs)
    return client.Network(launcher=launch, root=lambda: client.ROOTS[0]), observed


def test_protocol_waits_for_page_bind_and_acknowledged_cleanup():
    net, observed = synthetic('normal')
    try:
        net.start(threading.Event())
        assert observed and net.ready and not net.serving
        assert net.confirm_ready() and net.intact()
    finally:
        assert net.close()
    assert net.terminal and net.outcome == 'restored' and net.finished.is_set()
    assert net.proc.returncode == 0 and not client._launch_lock.locked()


@pytest.mark.parametrize('mode,match', [('exit1', 'authorization'), ('exit78', 'not trusted'),
    ('exit75', 'already active'), ('badaddress', 'invalid network'), ('loopback', 'invalid address'),
    ('boolean', 'invalid response'), ('duplicate', 'invalid response'), ('oversize', 'invalid response'),
    ('oldprotocol', 'invalid response')])
def test_protocol_refuses_denial_untrusted_and_malformed_frames(mode, match):
    net, _ = synthetic(mode)
    try:
        with pytest.raises(client.Refused, match=match):
            net.start(threading.Event())
    finally:
        net.close()
        assert net.finished.wait(3)
    assert not net.serving and not client._launch_lock.locked()


def test_canceled_before_late_consent_never_sends_start():
    net, _ = synthetic('late')
    cancelled = threading.Event()
    timer = threading.Timer(.05, cancelled.set)
    timer.start()
    try:
        net.start(cancelled)
        assert not net.start_sent
        assert net.close()
    finally:
        timer.join()
    assert net.finished.wait(3) and net.proc.returncode == 0
    assert net.outcome == 'unchanged' and not client._launch_lock.locked()


def test_missing_cleanup_ack_is_never_reported_as_restored():
    net, _ = synthetic('noack')
    net.start(threading.Event())
    assert net.confirm_ready()
    assert not net.close() and net.outcome == 'unconfirmed'
    assert net.finished.is_set() and not client._launch_lock.locked()


@pytest.mark.parametrize('mode,confirmed', [('normal', True), ('noack', False), ('invalidclosed', False),
    ('conflicting', False), ('truncated', False), ('missingclosing', False), ('badclosing', False)])
def test_exited_child_queued_completion_is_validated_before_reporting_result(mode, confirmed):
    net, _ = synthetic(mode)
    net.start(threading.Event())
    assert net.confirm_ready()
    net._send('finish')
    net.proc.wait(timeout=3)
    assert net.read_done.wait(3)
    assert net.close() is confirmed
    assert net.finished.wait(3) and not client._launch_lock.locked()
    assert net.outcome == ('restored' if confirmed else 'unconfirmed')


def test_broken_final_write_still_consumes_valid_completion():
    net, _ = synthetic('normal')
    net.start(threading.Event())
    assert net.confirm_ready()
    send = net._send

    def broken(word):
        assert word == 'close'
        send('finish')
        raise BrokenPipeError('synthetic final write failure')
    net._send = broken
    assert net.close() and net.terminal and net.outcome == 'restored'
    assert net.finished.is_set() and not client._launch_lock.locked()


def test_child_exit_does_not_skip_replies_still_being_read():
    net, _ = synthetic('normal')
    net.start(threading.Event())
    assert net.confirm_ready()
    net._send('finish')
    net.proc.wait(timeout=3)
    assert net.close() and net.terminal and net.outcome == 'restored'
    assert net.finished.is_set() and not client._launch_lock.locked()


def test_duplicate_launch_does_not_release_first_session():
    first, _ = synthetic('normal')
    second, calls = synthetic('normal')
    try:
        first.start(threading.Event())
        with pytest.raises(client.Refused, match='previous'):
            second.start(threading.Event())
        assert not calls and client._launch_lock.locked()
        assert second.close() and client._launch_lock.locked()
    finally:
        first.close()
    assert not client._launch_lock.locked()


@pytest.mark.parametrize('record', [b'close\n', b'unknown\n', b'serve\n', b'x' * 300])
def test_root_control_pipe_rejects_cancel_unknown_earlyserve_and_oversize(record):
    read, write = os.pipe()
    try:
        controls = helper.Controls(fd=read)
        os.write(write, record)
        for _ in range(3):
            controls.drain()
        assert controls.is_set() and not controls.started.is_set()
    finally:
        os.close(read)
        os.close(write)


def test_root_controls_start_keep_serve_expire_and_eof():
    read, write = os.pipe()
    now = [0]
    try:
        controls = helper.Controls(fd=read, now=lambda: now[0])
        os.write(write, b'start\nkeep\n')
        assert not controls.is_set() and controls.started.is_set()
        controls.can_serve = True
        os.write(write, b'serve\n')
        assert not controls.is_set() and controls.served.is_set()
        now[0] = 11
        assert controls.is_set()
        fresh = helper.Controls(fd=read)
        os.close(write)
        write = None
        assert fresh.is_set()
    finally:
        os.close(read)
        if write is not None:
            os.close(write)


@pytest.mark.parametrize('cancel', [False, True])
@pytest.mark.parametrize('notification_fails', [False, True])
def test_root_runner_requires_fresh_start_then_checks_network_before_serving(cancel, notification_fails):
    class Network:
        ssid, password, address, outcome = 'Quartermaster-ABCD', '0123456789ab', '10.42.0.1', 'unchanged'
        started = closed = False

        def start(self, controls):
            self.started = True

        def intact(self):
            return True

        def close(self):
            self.closed = True
    net = Network()
    read, write = os.pipe()
    try:
        controls = helper.Controls(fd=read)
        frames = []

        def send(frame):
            frames.append(frame['state'])
            if frame['state'] == 'trusted':
                if cancel:
                    controls.cancelled.set()
                else:
                    controls.started.set()
            elif frame['state'] == 'ready':
                controls.served.set()
            elif frame['state'] == 'serving':
                controls.cancelled.set()
            elif frame['state'] == 'closing' and notification_fails:
                raise BrokenPipeError('synthetic withdrawal notification failure')
        helper.run(net, controls, send=send)
        assert net.closed and net.started is not cancel
        assert frames == (['trusted', 'closing', 'closed'] if cancel else
                          ['trusted', 'ready', 'serving', 'closing', 'closed'])
    finally:
        os.close(read)
        os.close(write)


@pytest.mark.parametrize('mode', ['valid', 'failed', 'oversize'])
def test_configuration_probe_uses_only_fixed_read_only_command_with_bounded_output(mode):
    def launch(args, **kwargs):
        assert args == ['/usr/sbin/NetworkManager', '--print-config']
        assert kwargs['cwd'] == '/' and kwargs['close_fds']
        assert kwargs['stdin'] == subprocess.DEVNULL
        body = {'valid': "print('[main]\\nfirewall-backend=none')", 'failed': 'raise SystemExit(1)',
                'oversize': "print('x' * 300000)"}[mode]
        return subprocess.Popen([sys.executable, '-c', body], **kwargs)
    if mode == 'valid':
        assert 'firewall-backend=none' in helper.read_config(launcher=launch)
    else:
        with pytest.raises(helper.Refused):
            helper.read_config(launcher=launch)


@pytest.mark.parametrize('problem,code', [(None, 0), ('parent-owner', 2), ('parent-mode', 2),
    ('lock-owner', 2), ('lock-mode', 2), ('lock-link', 2), ('lock-fifo', 2), ('busy', 75)])
def test_root_session_lock_is_private_stable_and_nonblocking(monkeypatch, problem, code):
    opened, closed, ran = [], [], []

    def open_fd(path, flags, mode=None, dir_fd=None):
        assert flags & os.O_NOFOLLOW
        if path == '/run':
            assert flags & os.O_DIRECTORY
            fd = 10
        else:
            assert path == 'quartermaster-phone-setup.lock' and dir_fd == 10
            assert flags & os.O_NONBLOCK and mode == 0o600
            fd = 11
        opened.append(fd)
        return fd

    def fstat(fd):
        directory = fd == 10
        mode = stat.S_IFDIR | 0o755 if directory else stat.S_IFREG | 0o600
        if problem == ('parent-mode' if directory else 'lock-mode'):
            mode |= 0o020
        if not directory and problem == 'lock-fifo':
            mode = stat.S_IFIFO | 0o600
        return SimpleNamespace(st_uid=1000 if problem == ('parent-owner' if directory else 'lock-owner') else 0,
                               st_mode=mode, st_nlink=2 if problem == 'lock-link' else 1)

    def flock(fd, flags):
        assert fd == 11 and flags == helper.fcntl.LOCK_EX | helper.fcntl.LOCK_NB
        if problem == 'busy':
            raise BlockingIOError()

    fake_os = SimpleNamespace(open=open_fd, fstat=fstat, close=closed.append, geteuid=lambda: 0,
        **{name: getattr(os, name) for name in ('O_RDONLY', 'O_DIRECTORY', 'O_NOFOLLOW', 'O_NONBLOCK', 'O_CREAT', 'O_RDWR')})
    monkeypatch.setattr(helper, 'os', fake_os)
    monkeypatch.setattr(helper, 'sys', SimpleNamespace(argv=['fixed-helper']))
    monkeypatch.setattr(helper, 'Path', lambda path: SimpleNamespace(read_text=lambda: '0 0 4294967295'))
    monkeypatch.setattr(helper.fcntl, 'flock', flock)
    monkeypatch.setattr(helper, 'threading', SimpleNamespace(Thread=lambda **kwargs: SimpleNamespace(start=lambda: None)))
    monkeypatch.setattr(helper, 'Controls', lambda: SimpleNamespace(run=lambda: None))
    monkeypatch.setattr(helper, 'Network', lambda: 'synthetic-network')
    monkeypatch.setattr(helper, 'run', lambda net, controls: ran.append(net))
    assert helper.main() == code
    assert ran == (['synthetic-network'] if code == 0 else [])
    assert closed == list(reversed(opened))
