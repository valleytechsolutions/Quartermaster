"""Keep an explicit cap choice separate from the reversible Scout boot baseline.

All boot bytes still pass through the retained migration's selector. The selected
cap is restored with a fresh owned runtime child after each normal boot. A durable
intent precedes boot preparation; interrupted intents remain visible and require
an explicit cap choice. Neither action reboots, flashes, identifies hardware, or
changes application preferences.
"""
from contextlib import contextmanager
import os
import uuid

from quartermaster.system import cap_preference_state as public
from tools import cap_profile_switch as switch, cap_runtime as runtime

setup = switch.setup


def directory(paths):
    return paths.at(public.DIRECTORY)


def _files(paths):
    if setup.lexists(directory(paths)):
        setup.secure(paths, directory(paths), directory=True, mode=0o755)
        setup.require({p.name for p in directory(paths).iterdir()} <= {'lock', 'preference.json'},
                      'Unrecognized remembered-cap files need review')


def require_legacy_allowed(paths):
    """Legacy boot/runtime selectors cannot silently override a remembered choice."""
    _files(paths)
    setup.require(public.read(paths.root, os.geteuid()) is None,
                  'A remembered cap owns the startup baseline. Use Switch cap to change the selected cap.')


@contextmanager
def locked(paths):
    """Acquire after setup, selector and runtime locks; never invert that order."""
    setup._mkdir(paths, directory(paths).parent, 0o755)
    setup._mkdir(paths, directory(paths), 0o755)
    _files(paths)
    path, data = directory(paths) / 'lock', (public.TOOL + '\n').encode()
    if not setup.lexists(path):
        try:
            setup.publish(paths, path, data, 0o600)
        except FileExistsError:
            pass
    setup.require(setup.read(paths, path, mode=0o600) == data, 'Remembered-cap lock is unrecognized')
    descriptor = os.open(path, os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0))
    try:
        import fcntl
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise setup.SetupError('Another remembered-cap action is running') from exc
        yield
    finally:
        os.close(descriptor)


def _load(paths, observed):
    value = public.read(paths.root, os.geteuid())
    if value is None:
        return None
    expected = {'migration_receipt_sha256': setup.sha(observed['migration_raw']),
                'migration_transaction': observed['receipt']['transaction'],
                'baseline_sha256': setup.sha(observed['profiles']['scout']),
                'original_sha256': setup.sha(observed['profiles']['lora'])}
    setup.require(all(value[key] == item for key, item in expected.items()),
                  'Remembered cap no longer matches the retained migration or startup baseline')
    if value['phase'] == 'selected':
        setup.require(observed['current'] == 'scout' and
                      (observed['selector'] is None or observed['selector']['state'] == 'prepared'),
                      'The remembered cap startup baseline was changed or its preparation is unfinished')
    return value


def describe(paths, observed):
    """Add durable choice to a root status check without any writes or claims."""
    record = _load(paths, observed)
    if record is None:
        return dict(preference_enabled=False, remembered_profile=None, startup_restore_needed=False,
                    preference_pending=False, preference_blocked=False, preference_reason='')
    value = public.status(paths.root, os.geteuid())
    setup.require(value is not None, 'Remembered cap changed during inspection')
    value['preference_blocked'] = value.pop('blocked')
    return value


def _write(paths, value):
    _files(paths)
    path, data = directory(paths) / 'preference.json', setup.encoded(value)
    if setup.lexists(path):
        previous = setup.read(paths, path, mode=0o644)
        if previous != data:
            setup.replace_exact(paths, path, previous, data, 0o644)
    else:
        setup.publish(paths, path, data, 0o644)


def _intent(observed, target):
    return dict(schema=1, tool=public.TOOL, policy=1, transaction=uuid.uuid4().hex,
                phase='preparing', target_profile=target, selected_boot=observed['boot'],
                migration_receipt_sha256=setup.sha(observed['migration_raw']),
                migration_transaction=observed['receipt']['transaction'],
                baseline_sha256=setup.sha(observed['profiles']['scout']),
                original_sha256=setup.sha(observed['profiles']['lora']),
                overlay_sha256=runtime.public.OVERLAY_SHA256)


def _preflight(paths, folder):
    observed = switch._inspect(paths, folder)
    record = _load(paths, observed)
    details = runtime.describe(paths, folder, observed)
    setup.require(details['can_activate'], details['runtime_reason'])
    switch.planner._active_users(paths)
    return observed, record


def remember(paths, folder, target, *, operations=None):
    """Use this explicit cap now and retain the reversible baseline for next boot."""
    setup.require(target in switch.TARGETS, 'Choose Scout or LoRa explicitly')
    initial, record = _preflight(paths, folder)
    with setup.locked(setup.Paths(paths.root)), setup.locked(switch.LockPaths(paths.root)), \
            runtime.locked(paths), locked(paths):
        observed, current = _preflight(paths, folder)
        setup.require(observed == initial and current == record, 'Remembered cap inputs changed before selection')
        if current is None or current['phase'] != 'selected' or current['target_profile'] != target:
            intent = _intent(observed, target)
            _write(paths, intent)
            # The old selector retains its exact before/after proof and crash
            # recovery. A boot-applied LoRa device is never adopted as ours.
            switch.select(paths, folder, 'scout', _locks_held=True, _preference_owned=True)
            after = switch._inspect(paths, folder)
            setup.require(after['current'] == 'scout' and all(after[key] == observed[key]
                          for key in ('settings', 'migration_raw', 'boot')),
                          'Protected inputs changed while preparing the remembered cap')
            current = dict(intent, phase='selected')
            _write(paths, current)
        _load(paths, switch._inspect(paths, folder))
        activation = runtime.activate(paths, folder, target, operations=operations,
                                      _locks_held=True, _preference_owned=True)
        result = switch.status(paths, folder)
        result['gpio_changed'] = activation['gpio_changed']
        result['boot_configuration_changed'] = observed['config'] != observed['profiles']['scout']
        setup.require(not result['blocked'] and result['ready'] and result['remembered_profile'] == target,
                      'The remembered cap did not reach its verified host state')
    result.update(code='remembered_cap_active', requested_profile=target, selected_profile=target,
                  reason='Selected cap is active and remembered for startup. No reboot was requested.')
    return result


def restore(paths, folder, *, operations=None):
    """Restore only a committed protected choice; never infer one from hardware."""
    initial, record = _preflight(paths, folder)
    setup.require(record is not None and record['phase'] == 'selected',
                  'No completed remembered cap choice is available; select the fitted cap in Switch cap')
    with setup.locked(setup.Paths(paths.root)), setup.locked(switch.LockPaths(paths.root)), \
            runtime.locked(paths), locked(paths):
        observed, current = _preflight(paths, folder)
        setup.require(observed == initial and current == record, 'Remembered cap inputs changed before restoration')
        activation = runtime.activate(paths, folder, current['target_profile'], operations=operations,
                                      _locks_held=True, _preference_owned=True)
        result = switch.status(paths, folder)
        result['gpio_changed'] = activation['gpio_changed']
        result['boot_configuration_changed'] = False
        setup.require(not result['blocked'] and result['ready'] and
                      result['remembered_profile'] == current['target_profile'],
                      'The remembered cap did not restore to its verified host state')
    result.update(code='remembered_cap_restored', requested_profile=current['target_profile'],
                  reason='Remembered cap host profile restored. No reboot was requested.')
    return result
