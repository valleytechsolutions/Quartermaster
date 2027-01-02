"""Real helper/client/session shutdown across local pipes, with synthetic NM only."""

import os
import subprocess
import threading
from types import SimpleNamespace

import pytest

from quartermaster.online import setup_network
from quartermaster.online.setup_server import SetupServer
from quartermaster.system import ownership, phone_setup_client as client
from quartermaster.ui.screens.uploads import PhoneSetup
from tests.test_phone_setup_network import Bus, network, eventually
from tests.test_phone_setup_network import dbus_types
from tools import phone_setup_network as helper

pytestmark = pytest.mark.usefixtures(dbus_types.__name__)


class PipeChild:
    """Popen-shaped thread; the fixed production command is never executed."""
    def __init__(self, net, invalid_closing=False, completion='normal', defer_reap=False):
        child_in, parent_in = os.pipe()
        parent_out, child_out = os.pipe()
        parent_err, child_err = os.pipe()
        self.stdin = os.fdopen(parent_in, 'wb', buffering=0)
        self.stdout = os.fdopen(parent_out, 'rb', buffering=0)
        self.stderr = os.fdopen(parent_err, 'rb', buffering=0)
        self.done = threading.Event()
        self.defer_reap = defer_reap
        self.reaping, self.release_reap = threading.Event(), threading.Event()
        self.returncode = None
        self.errors, self.frames = [], []

        def run():
            controls = helper.Controls(fd=child_in)
            reader = threading.Thread(target=controls.run, daemon=True)
            reader.start()

            def send(frame):
                self.frames.append(frame['state'])
                if invalid_closing and frame['state'] == 'closing':
                    frame = dict(frame, error=42)
                if frame['state'] == 'closed':
                    if completion == 'missing':
                        return
                    if completion == 'invalid':
                        frame = dict(frame, outcome='invalid')
                helper.emit(frame, fd=child_out)
            try:
                helper.run(net, controls, send=send)
            except Exception as exc:
                self.errors.append(exc)
            finally:
                controls.cancelled.set()
                reader.join(1)
                for fd in (child_in, child_out, child_err):
                    os.close(fd)
                self.returncode = 1 if self.errors else 0
                self.done.set()
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.defer_reap:
            if timeout is not None:
                raise subprocess.TimeoutExpired('synthetic delayed reap', timeout)
            self.reaping.set()
            assert self.release_reap.wait(3), 'test must release synthetic reaping'
        if not self.done.wait(timeout):
            raise subprocess.TimeoutExpired('synthetic pipe child', timeout)
        return self.returncode


class MutableAddressBus(Bus):
    address = '10.42.0.1'

    def call(self, path, method, args):
        result = super().call(path, method, args)
        if method == 'Get' and args[-1] == 'AddressData':
            return [dict(result[0], address=self.address)]
        return result


class SocketlessServer(SetupServer):
    def start(self):
        return self


@pytest.mark.parametrize('trigger,delay,invalid_closing', [(trigger, delay, False)
    for trigger in ('address', 'explicit', 'expiry') for delay in ('deactivate', 'restore')]
    + [('ownership', 'cleanup', False), ('address', 'restore', True)])
def test_withdrawal_revokes_both_qrs_and_saves_while_cleanup_retains_lease(
        tmp_path, monkeypatch, trigger, delay, invalid_closing):
    bus = MutableAddressBus()
    backend = network(bus)
    entered, release = threading.Event(), threading.Event()
    advance = [0]
    real_clock = helper.clock
    monkeypatch.setattr(helper, 'clock', lambda: real_clock() + advance[0])

    def hold():
        entered.set()
        assert release.wait(3), 'test must release synthetic cleanup'

    if delay == 'cleanup':
        close = backend.close
        backend.close = lambda: (hold(), close())[1]
    else:
        method = 'DeactivateConnection' if delay == 'deactivate' else 'ActivateConnection'
        bus.hook = lambda path, called, args: hold() if called == method else None
    children = []

    def launch(args, **kwargs):
        assert args == client.command(client.ROOTS[0])
        child = PipeChild(backend, invalid_closing=invalid_closing)
        children.append(child)
        return child
    remote = client.Network(launcher=launch, root=lambda: client.ROOTS[0])
    server = SocketlessServer(tmp_path / 'logs', accounts_path=tmp_path / 'accounts.json', port=0)
    session = setup_network.Session(lambda: server, network=remote).start()
    app = SimpleNamespace(hw=SimpleNamespace(addresses=lambda: []), _phone_setup=None)
    page = PhoneSetup(app)
    page.network = session
    try:
        eventually(lambda: session.state == 'ready')
        page.check(app)
        assert page.link().startswith('WIFI:')
        page.join_step = False
        assert page.link().startswith('http://10.42.0.1:')
        if trigger == 'address':
            bus.address = '10.42.1.1'
        elif trigger == 'ownership':
            bus.current, bus.uuids['/active/new'] = '/active/new', 'newer-choice'
        elif trigger == 'expiry':
            advance[0] = 901  # Expire the helper alone, not the client/page clock.
        else:
            session.close()
        assert entered.wait(2)
        eventually(lambda: session.state == 'closing' and server.closed)
        assert ownership.owner() == 'phone setup' and not remote.finished.is_set()
        assert children[0].frames[-1] == 'closing'
        if trigger != 'explicit' and not invalid_closing:
            expected = ('Setup expired. Reopen it for a new network and PIN.' if trigger == 'expiry' else
                        'Wi-Fi changed. Close setup and check Home Wi-Fi.')
            eventually(lambda: session.error == expected)
        if delay == 'restore':
            assert bus.current == '/', 'the AP is already gone while restoration waits'
        for join_step in (True, False):
            page.join_step = join_step
            page.code = ('stale-code', object())
            page.check(app)
            with pytest.raises(ValueError, match='not ready'):
                page.link()
            assert page.code == (None, None) and page.server is None and page.addresses == []
        with pytest.raises(ValueError, match='expired or closed'):
            server.save_keys({'wardrift_key': 'synthetic-late-key'})
        assert not (tmp_path / 'accounts.json').exists()
    finally:
        release.set()
        session.close()
        session.thread.join(4)
        eventually(lambda: session.state == 'closed')
    assert session.state == 'closed' and ownership.owner() is None
    assert remote.finished.is_set() and remote.terminal is not invalid_closing
    assert remote.outcome == ('unconfirmed' if invalid_closing else 'superseded' if trigger == 'ownership' else 'restored')
    assert ('unconfirmed' in session.error) is invalid_closing
    assert children[0].errors == [] and children[0].frames[-1] == 'closed'
    assert not client._launch_lock.locked()


def test_only_the_local_page_clock_expires_with_expiry_wording(tmp_path):
    bus = MutableAddressBus()
    backend = network(bus)
    children, advance = [], [0]

    def launch(*args, **kwargs):
        child = PipeChild(backend)
        children.append(child)
        return child

    remote = client.Network(launcher=launch, root=lambda: client.ROOTS[0])
    server = SocketlessServer(tmp_path / 'logs', port=0)
    session = setup_network.Session(lambda: server, network=remote, now=lambda: client.clock() + advance[0]).start()
    try:
        eventually(lambda: session.state == 'ready')
        advance[0] = 901
        eventually(lambda: session.state == 'closed')
        assert session.error == 'Setup expired. Reopen it for a new network and PIN.'
        assert remote.outcome == 'restored' and remote.error == ''
    finally:
        session.close()
        session.thread.join(4)
    assert ownership.owner() is None and not client._launch_lock.locked()
    assert children[0].errors == []


@pytest.mark.parametrize('completion', ['restored', 'superseded', 'missing', 'invalid'])
@pytest.mark.parametrize('page_error', ['none', 'before', 'during'])
def test_deferred_reap_reconciles_only_its_warning_after_valid_completion(tmp_path, completion, page_error):
    bus = MutableAddressBus()
    backend = network(bus)
    children, notices = [], []

    def launch(*args, **kwargs):
        child = PipeChild(backend, completion=completion, defer_reap=True)
        children.append(child)
        return child

    remote = client.Network(launcher=launch, root=lambda: client.ROOTS[0])
    server = SocketlessServer(tmp_path / 'logs', port=0)
    session = setup_network.Session(lambda: server, network=remote, on_done=notices.append).start()
    try:
        eventually(lambda: session.state == 'ready')
        if completion == 'superseded':
            bus.current, bus.uuids['/active/new'] = '/active/new', 'newer-choice'
        if page_error == 'before':
            def fail():
                raise OSError('synthetic page shutdown failure')
            server.stop = fail
        session.close()
        assert children[0].reaping.wait(2)
        eventually(lambda: 'unconfirmed' in session.error)
        assert session.state == 'closing' and ownership.owner() == 'phone setup'
        assert not remote.finished.is_set() and client._launch_lock.locked() and not notices
        if page_error == 'during':
            session.error = 'A separate page failure while cleanup was pending.'
        children[0].release_reap.set()
        eventually(lambda: session.state == 'closed')
        confirmed = completion in ('restored', 'superseded')
        assert ('unconfirmed' in session.error) is not confirmed
        assert ('page could not close normally' in session.error) is (page_error == 'before')
        assert ('separate page failure' in session.error) is (page_error == 'during')
        assert remote.outcome == (completion if confirmed else 'unconfirmed')
        assert notices == [session.error]
    finally:
        if children:
            children[0].release_reap.set()
        session.close()
        session.thread.join(4)
        eventually(lambda: session.state == 'closed')
    assert ownership.owner() is None and not client._launch_lock.locked()
    assert children[0].errors == []
