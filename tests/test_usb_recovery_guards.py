"""Recovery must not cut unknown-route power or reset a rejoined USB attachment."""
import errno
import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from quartermaster.system import power
from tests.test_radiod import radiod


@pytest.mark.parametrize('route', ['1', '255', '', 'garbage', 'missing', 'io-error', 'retry-type-error'])
def test_owned_header_power_survives_usb_or_unknown_route(tmp_path, monkeypatch, route):
    top, grove, switch = (tmp_path / name for name in ('top', 'grove', 'route'))
    top.write_text('0')
    grove.write_text('0')
    if route != 'missing':
        switch.write_text(route)
    monkeypatch.setattr(power, 'RAILS', (top, grove))
    read = Path.read_text
    def read_route(path, *args, **kwargs):
        if path == switch and route in ('io-error', 'retry-type-error'):
            if route == 'io-error':
                raise OSError(errno.EAGAIN, 'route unavailable')
            raise TypeError('sysfs retry')
        return read(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', read_route)
    rails = power.Rails([top, grove], keep=lambda path: power.top_usb_keeps(path, switch))
    assert rails.on('gps')
    rails.restore('gps')
    assert top.read_text() == '1'
    assert grove.read_text() == '0', 'Other rails must still restore normally'


def test_known_gpio_route_releases_owned_power_but_not_another_user(tmp_path, monkeypatch):
    top, switch = tmp_path / 'top', tmp_path / 'route'
    top.write_text('0')
    switch.write_text('0\n')
    monkeypatch.setattr(power, 'RAILS', (top, tmp_path / 'grove'))
    rails = power.Rails([top], keep=lambda path: power.top_usb_keeps(path, switch))
    assert rails.on('gps')
    assert not rails.on('lora')
    rails.restore('gps')
    assert top.read_text() == '1'
    rails.restore('lora')
    assert top.read_text() == '0'


def test_externally_enabled_header_power_is_never_restored_off(tmp_path, monkeypatch):
    top, switch = tmp_path / 'top', tmp_path / 'route'
    top.write_text('255')
    switch.write_text('0')
    monkeypatch.setattr(power, 'RAILS', (top, tmp_path / 'grove'))
    rails = power.Rails([top], keep=lambda path: power.top_usb_keeps(path, switch))
    assert not rails.on('gps')
    rails.restore_all()
    assert top.read_text() == '255'


def attach(root, port='1-1.3', address=7):
    node = root / 'usb' / port
    (node / (port + ':1.0')).mkdir(parents=True)
    for name, value in [('idVendor', '0e8d'), ('idProduct', '7961'), ('busnum', '1'), ('devnum', str(address))]:
        (node / name).write_text(value)
    return node


def system(tmp_path):
    attach(tmp_path)
    return radiod.System(sys_usb=str(tmp_path / 'usb'), dev_usb=str(tmp_path / 'dev'))


def descriptor(usb_id='0e8d:7961', byteorder=None):
    vendor, product = (int(part, 16) for part in usb_id.split(':'))
    byteorder = byteorder or radiod.sys.byteorder
    return b'\x12\x01' + b'\0' * 6 + vendor.to_bytes(2, byteorder) + product.to_bytes(2, byteorder) + b'\0' * 6


def inert_usb(monkeypatch, *, after_open=None, raw=None, mode=stat.S_IFCHR, ioctl_error=None):
    calls = []
    def opened(path, flags):
        calls.append(('open', path, flags))
        assert flags & os.O_RDWR and flags & os.O_NOFOLLOW and flags & os.O_CLOEXEC
        if after_open:
            after_open()
        return 831
    def read(fd, size):
        assert (fd, size) == (831, 18)
        return descriptor() if raw is None else raw
    def ioctl(fd, command, arg):
        calls.append(('ioctl', fd, command, arg))
        if ioctl_error is not None:
            raise ioctl_error
    monkeypatch.setattr(radiod.os, 'open', opened)
    monkeypatch.setattr(radiod.os, 'fstat', lambda fd: SimpleNamespace(st_mode=mode))
    monkeypatch.setattr(radiod.os, 'read', read)
    monkeypatch.setattr(radiod.os, 'close', lambda fd: calls.append(('close', fd)))
    monkeypatch.setattr(radiod.fcntl, 'ioctl', ioctl)
    return calls


def test_stable_stalled_attachment_resets_exact_opened_node(tmp_path, monkeypatch):
    adapter = system(tmp_path)
    target = adapter.usb_device('1-1.3')
    with monkeypatch.context() as scoped:
        calls = inert_usb(scoped)
        adapter.usb_reset('1-1.3', target)
    assert calls[0][1] == str(tmp_path / 'dev/001/007')
    assert calls[1:] == [('ioctl', 831, radiod.USBDEVFS_RESET, 0), ('close', 831)]


@pytest.mark.parametrize('byteorder', ['little', 'big'])
def test_usbfs_descriptor_uses_native_cpu_order(tmp_path, monkeypatch, byteorder):
    adapter = system(tmp_path)
    target = adapter.usb_device('1-1.3')
    raw = descriptor(byteorder=byteorder)
    with monkeypatch.context() as scoped:
        scoped.setattr(radiod.sys, 'byteorder', byteorder)
        calls = inert_usb(scoped, raw=raw)
        adapter.usb_reset('1-1.3', target)
    assert calls[1:] == [('ioctl', 831, radiod.USBDEVFS_RESET, 0), ('close', 831)]


@pytest.mark.parametrize('change', ['net', 'phy', 'address', 'replacement', 'gone'])
@pytest.mark.parametrize('when', ['before_open', 'after_open'])
def test_usb_reset_refuses_changed_or_working_target(tmp_path, monkeypatch, change, when):
    adapter = system(tmp_path)
    target = adapter.usb_device('1-1.3')
    node = tmp_path / 'usb/1-1.3'
    def changed():
        if change == 'net':
            (node / '1-1.3:1.0/net/wlan2').mkdir(parents=True)
        elif change == 'phy':
            (node / '1-1.3:1.0/ieee80211/phy8').mkdir(parents=True)
        elif change == 'address':
            (node / 'devnum').write_text('8')
        else:
            node.rename(node.with_name('previous-attachment'))
            if change == 'replacement':
                attach(tmp_path)  # Same ID, port and address; only attachment inode differs.
    if when == 'before_open':
        changed()
    with monkeypatch.context() as scoped:
        calls = inert_usb(scoped, after_open=changed if when == 'after_open' else None)
        with pytest.raises(radiod.Refused, match='target changed or is working'):
            adapter.usb_reset('1-1.3', target)
    assert not any(call[0] == 'ioctl' for call in calls)
    if when == 'after_open':
        assert calls[-1] == ('close', 831)
    else:
        assert not calls


@pytest.mark.parametrize('raw,mode', [(b'', stat.S_IFCHR), (b'\x12\x02' + b'\0' * 16, stat.S_IFCHR),
                                     (descriptor('10c4:ea60'), stat.S_IFCHR), (descriptor(), stat.S_IFREG)])
def test_usb_reset_refuses_wrong_descriptor_or_node_and_closes_fd(tmp_path, monkeypatch, raw, mode):
    adapter = system(tmp_path)
    target = adapter.usb_device('1-1.3')
    with monkeypatch.context() as scoped:
        calls = inert_usb(scoped, raw=raw, mode=mode)
        with pytest.raises(radiod.Refused):
            adapter.usb_reset('1-1.3', target)
    assert calls[-1] == ('close', 831)
    assert not any(call[0] == 'ioctl' for call in calls)


def test_usb_reset_closes_fd_after_ioctl_failure(tmp_path, monkeypatch):
    adapter = system(tmp_path)
    target = adapter.usb_device('1-1.3')
    with monkeypatch.context() as scoped:
        calls = inert_usb(scoped, ioctl_error=OSError(errno.ENODEV, 'gone'))
        with pytest.raises(OSError):
            adapter.usb_reset('1-1.3', target)
    assert calls[-1] == ('close', 831)


def test_rejoin_while_reset_waits_for_helper_lock_is_refused(tmp_path, monkeypatch):
    adapter = system(tmp_path)
    node = tmp_path / 'usb/1-1.3/1-1.3:1.0/net/wlan2'
    class Rejoin:
        def __enter__(self):
            node.mkdir(parents=True)
        def __exit__(self, *args):
            return False
    session = radiod.Session.__new__(radiod.Session)
    session.system = adapter
    session.helper = SimpleNamespace(clock=lambda: 1000, lock=Rejoin(), resets={})
    with monkeypatch.context() as scoped:
        calls = inert_usb(scoped)
        with pytest.raises(radiod.Refused, match='target changed or is working'):
            session.do_usb_reset('1-1.3')
    assert calls == []


def test_attachment_replaced_during_snapshot_is_not_returned(tmp_path, monkeypatch):
    adapter = system(tmp_path)
    node = tmp_path / 'usb/1-1.3'
    original = os.listdir
    swapped = False
    def listdir(path):
        nonlocal swapped
        result = original(path)
        if Path(path) == node and not swapped:
            swapped = True
            node.rename(node.with_name('previous-attachment'))
            attach(tmp_path)
        return result
    monkeypatch.setattr(radiod.os, 'listdir', listdir)
    assert adapter.usb_device('1-1.3') is None
