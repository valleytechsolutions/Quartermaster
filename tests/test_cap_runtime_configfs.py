"""Configfs attribute lifetime regression, using synthetic Linux files only."""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from quartermaster.system import cap_runtime_state as public
from tools import cap_runtime as runtime
from tests import test_cap_runtime as runtime_tests

machine, prepared, host = runtime_tests.machine, runtime_tests.prepared, runtime_tests.host
pytestmark = runtime_tests.pytestmark


def applied(machine):
    machine.kernel.add(runtime._source(machine.switch_paths, machine.source))
    return runtime._overlay(machine.switch_paths)


def altered(info, **changed):
    fields = {name: getattr(info, name) for name in dir(info) if name.startswith('st_')}
    return SimpleNamespace(**dict(fields, **changed))


@pytest.mark.parametrize('name', ['path', 'dtbo', 'status'])
def test_attribute_identity_is_checked_only_while_descriptor_is_held(machine, monkeypatch, name):
    overlay = applied(machine)
    path = overlay / name
    expected = path.read_bytes()
    original_stat, original_open, original_close = Path.stat, os.open, os.close
    held = set()
    def opened(file, flags, *args, **kwargs):
        descriptor = original_open(file, flags, *args, **kwargs)
        if Path(file) == path or str(file) == name and 'dir_fd' in kwargs:
            held.add(descriptor)
        return descriptor
    def closed(descriptor):
        original_close(descriptor)
        held.discard(descriptor)
    def rematerialized(item, *args, **kwargs):
        info = original_stat(item, *args, **kwargs)
        # Actual configfs samples on the reviewed host had new inode/time
        # identities outside an open FD, but stable FD/path identities within it.
        if item == path and not held:
            return altered(info, st_ino=info.st_ino + 10000, st_ctime_ns=info.st_ctime_ns + 10000)
        return info
    monkeypatch.setattr(os, 'open', opened)
    monkeypatch.setattr(os, 'close', closed)
    monkeypatch.setattr(Path, 'stat', rematerialized)
    with pytest.raises(runtime.setup.SetupError, match='File changed while reading'):
        runtime.setup.read(machine.switch_paths, path)
    held.clear()  # fdopen's C close does not pass through os.close.
    assert public.configfs_attribute(machine.paths.root, name, os.geteuid()) == expected
    assert not held


@pytest.mark.parametrize('kind', ['symlink', 'writable', 'oversize', 'foreign-overlay', 'nested-mount', 'changed-held', 'foreign-owner'])
def test_attribute_reader_refuses_untrusted_or_changed_evidence(machine, monkeypatch, kind):
    overlay = applied(machine)
    path = overlay / 'dtbo'
    if kind == 'symlink':
        path.unlink()
        path.symlink_to(machine.source.parent / 'cap_runtime/cap-lora-runtime.dtbo')
    elif kind == 'writable':
        path.chmod(0o666)
    elif kind == 'oversize':
        path.write_bytes(bytes(public.ATTRIBUTE_LIMITS['dtbo'] + 1))
    elif kind == 'foreign-overlay':
        (overlay.parent / 'foreign').mkdir()
    elif kind == 'nested-mount':
        mounts = machine.paths.at('/proc/mounts')
        mounts.write_text(mounts.read_text() + 'tmpfs ' + public.OVERLAYS + ' tmpfs rw 0 0\n')
    elif kind == 'changed-held':
        original = os.read
        def changed(descriptor, size):
            result = original(descriptor, size)
            if result:
                path.write_bytes(b'changed during held read')
            return result
        monkeypatch.setattr(os, 'read', changed)
    else:
        original = os.fstat
        def wrong_owner(descriptor):
            info = original(descriptor)
            return altered(info, st_uid=info.st_uid + 1) if info.st_size == path.stat().st_size else info
        monkeypatch.setattr(os, 'fstat', wrong_owner)
    with pytest.raises((OSError, ValueError)):
        public.configfs_attribute(machine.paths.root, 'dtbo', os.geteuid())


def test_attribute_materialization_may_update_parent_timestamps(machine, monkeypatch):
    overlay = applied(machine)
    original = os.read
    def materialized(descriptor, size):
        result = original(descriptor, size)
        os.utime(overlay, ns=(100, 100))
        return result
    monkeypatch.setattr(os, 'read', materialized)
    assert public.configfs_attribute(machine.paths.root, 'status', os.geteuid()) == b'applied\n'


@pytest.mark.parametrize('kind', ['attribute-replaced', 'parent-replaced', 'parent-symlink'])
def test_attribute_reader_refuses_path_replacement_while_held(machine, monkeypatch, kind):
    overlay = applied(machine)
    original = os.read
    changed = False
    def replaced(descriptor, size):
        nonlocal changed
        result = original(descriptor, size)
        if result and not changed:
            changed = True
            if kind == 'attribute-replaced':
                path = overlay / 'dtbo'
                saved = path.read_bytes()
                path.unlink()
                path.write_bytes(saved)
            else:
                retired = overlay.with_name('retired')
                overlay.rename(retired)
                if kind == 'parent-symlink':
                    overlay.symlink_to(retired, target_is_directory=True)
                else:
                    overlay.mkdir()
                    for path in retired.iterdir():
                        new = overlay / path.name
                        new.write_bytes(path.read_bytes())
                        new.chmod(path.stat().st_mode & 0o777)
        return result
    monkeypatch.setattr(os, 'read', replaced)
    with pytest.raises((OSError, ValueError)):
        public.configfs_attribute(machine.paths.root, 'dtbo', os.geteuid())


def test_attribute_reader_accepts_only_fixed_owned_names(machine):
    applied(machine)
    for name in ('../status', '/etc/passwd', 'other', ''):
        with pytest.raises(ValueError):
            public.configfs_attribute(machine.paths.root, name, os.geteuid())
