"""Owned runtime SPI0.1 lifecycle on the reviewed Scout boot baseline.

No boot configuration, application settings, power rails, firmware, controller
binding or display device is changed. A completed transaction verifies host
resources only; the application still has to identify and connect the fitted cap.
"""
from contextlib import contextmanager, ExitStack, nullcontext
import hashlib
import json
import os
import re
import subprocess
import time
import uuid

from tools import scout_companion_migrate as migration
from quartermaster.system import cap_runtime_state as public

setup, trial = migration.setup, migration.trial
TOOL = public.TOOL
MODULE_SHA256 = '6e0ed04074297e4815981f66983efe9e2352ed145e21a1a19853043ac31db073'
SPIDEV_SHA256 = 'd4f88fda4578f727aa22115e33d6950b55801afa6bcaacff480700c0d8a6da20'
PHASES = {'intent', 'inputs', 'registering', 'registered', 'removing', 'removed', 'active', 'failed'}
KEYS = {'schema', 'tool', 'boot_id', 'transaction', 'phase', 'from_profile', 'target_profile',
        'overlay_sha256', 'module_sha256', 'spidev_sha256', 'migration_receipt_sha256'}
UNSUPPORTED = 'Runtime switching needs the Scout boot baseline. The prepared boot profile is unchanged.'
FAILED = 'Runtime handover could not be verified. Keep cap connections closed; review the host before another attempt.'
PIN_STATE = {7: 0, 22: 0, 23: 0}


def _directory(paths):
    return paths.at(public.DIRECTORY)


def _overlay(paths):
    return paths.at(public.OVERLAYS) / public.OVERLAY_NAME


def _files(paths):
    folder = _directory(paths)
    if not setup.lexists(folder):
        return
    setup.secure(paths, folder, directory=True, mode=0o755)
    setup.require({p.name for p in folder.iterdir()} <= {'lock', 'receipt.json', 'status.json'},
                  'Unrecognized runtime owner files need review')


def receipt(paths):
    """Private current-boot intent, including known interrupted phases."""
    _files(paths)
    path = _directory(paths) / 'receipt.json'
    if not setup.lexists(path):
        setup.require(not setup.lexists(_directory(paths) / 'status.json'), 'Runtime marker has no private owner')
        return None
    value = json.loads(setup.read(paths, path, mode=0o600), object_pairs_hook=trial.unique_object)
    setup.require(type(value) is dict and set(value) == KEYS and type(value['schema']) is int
                  and value['schema'] == 1 and value['tool'] == TOOL, 'Runtime receipt is unrecognized')
    setup.require(value['boot_id'] == migration.boot_id(paths), 'Runtime receipt belongs to another boot')
    setup.require(type(value['transaction']) is str and re.fullmatch('[0-9a-f]{32}', value['transaction']),
                  'Runtime transaction is unrecognized')
    setup.require(value['phase'] in PHASES and value['from_profile'] in ('scout', 'lora')
                  and value['target_profile'] in ('scout', 'lora'), 'Runtime phase is unrecognized')
    setup.require(value['overlay_sha256'] == public.OVERLAY_SHA256 and value['module_sha256'] == MODULE_SHA256
                  and value['spidev_sha256'] == SPIDEV_SHA256,
                  'Runtime source references changed')
    setup.require(type(value['migration_receipt_sha256']) is str and
                  re.fullmatch('[0-9a-f]{64}', value['migration_receipt_sha256']), 'Runtime migration reference is invalid')
    return value


def overlay_state(paths):
    """Only our fixed configfs name and exact blob are eligible for removal."""
    parent = paths.at(public.OVERLAYS)
    setup.secure(paths, parent, directory=True)
    setup.require({p.name for p in parent.iterdir()} <= {public.OVERLAY_NAME},
                  'Another runtime overlay is present; its owner must review the host')
    overlay = _overlay(paths)
    if not setup.lexists(overlay):
        return 'absent'
    setup.secure(paths, overlay, directory=True)
    setup.require({p.name for p in overlay.iterdir()} == {'dtbo', 'path', 'status'},
                  'Runtime overlay attributes are outside the reviewed interface')
    setup.require(not public.configfs_attribute(paths.root, 'path', os.geteuid()).strip(),
                  'Runtime overlay was loaded through another path')
    blob = public.configfs_attribute(paths.root, 'dtbo', os.geteuid())
    state = public.configfs_attribute(paths.root, 'status', os.geteuid()).strip()
    if not blob and state == b'unapplied':
        return 'empty'
    setup.require(hashlib.sha256(blob).hexdigest() == public.OVERLAY_SHA256 and state == b'applied',
                  'Runtime overlay is changed or incompletely applied; no repeat registration is allowed')
    return 'applied'


def owned_live(paths):
    """Accept the non-boot SPI combination only with its exact private owner."""
    owner = receipt(paths)
    setup.require(owner is not None, 'An active runtime SPI device has no owner')
    setup.require(owner['phase'] != 'failed', FAILED)
    state = overlay_state(paths)
    live = public.live_profile(paths.root)
    setup.require((live == 'lora' and state == 'applied') or (live == 'scout' and state in ('absent', 'empty')),
                  'Runtime overlay and live SPI device disagree')
    if owner['phase'] == 'active':
        setup.require(live == owner['target_profile'], 'Runtime device changed outside its owner')
        marker = public.status(paths.root, os.geteuid())
        setup.require(marker is not None and (not marker['blocked'] or
                      marker.get('tool') == TOOL and marker.get('boot_id') == owner['boot_id']
                      and marker['runtime_pending'] and marker['runtime_profile'] is None),
                      'Runtime public result is missing or changed')
    return live


def _source(paths, folder):
    path = folder.parent / 'cap_runtime/cap-lora-runtime.dtbo'
    blob = setup.read(paths, path)
    setup.require(hashlib.sha256(blob).hexdigest() == public.OVERLAY_SHA256,
                  'Packaged runtime overlay does not match its reviewed source')
    return blob


def prerequisites(paths, folder):
    """Read-only runtime facilities, exact module and public device API checks."""
    _source(paths, folder)
    config = setup.read(paths, paths.at('/boot/config-' + trial.EXPECTED_KERNEL)).decode()
    for flag in ('CONFIG_OF_DYNAMIC=y', 'CONFIG_OF_OVERLAY=y', 'CONFIG_OF_CONFIGFS=y',
                 'CONFIG_CONFIGFS_FS=y', 'CONFIG_SPI_BCM2835=m', 'CONFIG_SPI_SPIDEV=m'):
        setup.require(flag in config.splitlines(), 'Kernel lacks a required runtime cap facility')
    mounts = paths.at('/proc/mounts').read_text().splitlines()
    setup.require(any(len(row := line.split()) >= 4 and row[1] == '/sys/kernel/config'
                      and row[2] == 'configfs' and 'rw' in row[3].split(',') for line in mounts),
                  'Writable kernel runtime overlay interface is unavailable')
    for name, expected in (('spi-bcm2835', MODULE_SHA256), ('spidev', SPIDEV_SHA256)):
        module = paths.at('/lib/modules/' + trial.EXPECTED_KERNEL + '/kernel/drivers/spi/' + name + '.ko.xz').resolve(strict=True)
        setup.require(module.is_relative_to(paths.root), 'SPI module path is outside the reviewed host')
        setup.require(hashlib.sha256(setup.read(paths, module)).hexdigest() == expected,
                      'SPI driver differs from the reviewed runtime module')
    loader = paths.at('/usr/sbin/modprobe').resolve(strict=True)
    setup.require(loader.is_relative_to(paths.root), 'Module loader is outside the reviewed host')
    setup.secure(paths, loader)
    setup.require(paths.at('/sys/bus/platform/drivers/spi-bcm2835').is_dir(), 'SPI controller driver is unavailable')
    chip = paths.at('/sys/bus/gpio/devices/gpiochip0').resolve(strict=True)
    setup.require(chip == paths.at('/sys/devices/platform/soc/3f200000.gpio/gpiochip0'),
                  'GPIO chip controller is outside the reviewed profile')
    labels = list((chip.parent / 'gpio').glob('gpiochip*/label'))
    setup.require(len(labels) == 1 and labels[0].read_text().strip() == 'pinctrl-bcm2835',
                  'GPIO chip identity is outside the reviewed profile')
    setup.require(public._character_device(paths.at('/dev/gpiochip0')), 'GPIO character device is unavailable')
    import gpiod
    setup.require(callable(getattr(gpiod, 'request_lines', None)) or
                  callable(getattr(gpiod, 'Chip', None)) and hasattr(gpiod, 'LINE_REQ_DIR_IN'),
                  'A supported GPIO input ownership API is unavailable')


def describe(paths, folder, observed):
    value = dict(runtime_supported=False, can_activate=False, runtime_profile=None,
                 runtime_reason=UNSUPPORTED, runtime_pending=False)
    try:
        owner = receipt(paths)
        intended = owner['target_profile'] if owner is not None else None
        value['runtime_pending'] = owner is not None and owner['phase'] != 'active'
        if observed['live'] == 'lora' and owner is None:
            return value
        live = public.live_profile(paths.root)
        state = overlay_state(paths)
        prerequisites(paths, folder)
        setup.require(owner is not None or live == 'scout' and state == 'absent',
                      'Runtime SPI state has no private owner')
        if owner is not None:
            setup.require(owner['migration_receipt_sha256'] == setup.sha(observed['migration_raw']),
                          'Runtime migration ownership changed')
            setup.require(owner['phase'] != 'failed', FAILED)
            setup.require((live == 'lora' and state == 'applied') or (live == 'scout' and state in ('absent', 'empty')),
                          'Runtime overlay and device disagree')
            if owner['phase'] == 'active':
                setup.require(owned_live(paths) == live, 'Runtime result changed')
                marker = public.status(paths.root, os.geteuid())
                value['runtime_pending'] = marker['runtime_pending']
                if marker['runtime_pending']:
                    intended = marker['target_profile']
        reason = ('Next boot is prepared for LoRa; runtime switching is available only in this Scout-based boot.'
                  if observed['current'] == 'lora' else
                  'Runtime switching changes this boot only. Check the fitted cap separately.')
        if value['runtime_pending']:
            reason = 'Runtime handover is unfinished. Use the same cap choice or return to the last verified host state.'
            value['intended_profile'] = intended
        value.update(runtime_supported=True, can_activate=True, runtime_profile=live, runtime_reason=reason)
    except (setup.SetupError, OSError, ValueError, TypeError, KeyError, ImportError) as exc:
        value['runtime_reason'] = str(exc) or UNSUPPORTED
        if setup.lexists(_directory(paths) / 'receipt.json'):
            value['runtime_pending'] = True
    return value


@contextmanager
def locked(paths):
    parent = paths.at('/run/quartermaster')
    setup._mkdir(paths, parent, 0o755)
    setup._mkdir(paths, _directory(paths), 0o755)
    _files(paths)
    path = _directory(paths) / 'lock'
    data = (TOOL + '\n').encode()
    if not setup.lexists(path):
        try:
            setup.publish(paths, path, data, 0o600)
        except FileExistsError:
            pass
    setup.require(setup.read(paths, path, mode=0o600) == data, 'Unrecognized runtime owner lock')
    descriptor = os.open(path, os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0))
    try:
        import fcntl
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise setup.SetupError('Another cap runtime handover is running') from exc
        yield
    finally:
        os.close(descriptor)


def _write(paths, name, value, mode):
    path, data = _directory(paths) / name, setup.encoded(value)
    if setup.lexists(path):
        previous = setup.read(paths, path, mode=mode)
        if previous != data:
            setup.replace_exact(paths, path, previous, data, mode)
    else:
        setup.publish(paths, path, data, mode)


def checkpoint(paths, owner, phase, target=None):
    owner = dict(owner, phase=phase, target_profile=target or owner['target_profile'])
    marker = dict(schema=1, tool=TOOL, boot_id=owner['boot_id'],
        runtime_profile=owner['target_profile'] if phase == 'active' else None,
        runtime_pending=phase != 'active', target_profile=owner['target_profile'],
        overlay_sha256=public.OVERLAY_SHA256, hardware_verified=False)
    # Block new app owners before changing private intent. Publish permission
    # to connect only after the private completed receipt is durable.
    if phase != 'active':
        _write(paths, 'status.json', marker, 0o644)
    _write(paths, 'receipt.json', owner, 0o600)
    if phase == 'active':
        _write(paths, 'status.json', marker, 0o644)
    return owner


class Operations:
    """Fixed configfs child operations and exclusive input-only GPIO requests."""
    def __init__(self, paths):
        self.paths = paths

    def ensure_spidev(self):
        driver = self.paths.at('/sys/bus/spi/drivers/spidev')
        if not driver.is_dir():
            # Only the pinned peripheral driver is loaded; SPI0 and the LCD
            # remain bound throughout. No module is unloaded by this workflow.
            result = subprocess.run([str(self.paths.at('/usr/sbin/modprobe')), '--config=/dev/null',
                                     '--ignore-install', '--', 'spidev'],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=5, check=False, env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C'})
            setup.require(result.returncode == 0, 'The reviewed spidev driver could not be loaded')
        setup.require(driver.is_dir(), 'The spidev driver did not become available')
        public._driver(self.paths.root, 'spi0.0', 'panel-mipi-dbi-spi', public.SPI + '/st7789v@0')

    def inputs(self):
        import gpiod
        path = str(self.paths.at('/dev/gpiochip0'))
        with ExitStack() as cleanup:
            if hasattr(gpiod, 'request_lines'):
                settings = gpiod.LineSettings(direction=gpiod.line.Direction.INPUT)
                lines = gpiod.request_lines(path, consumer=TOOL, config={tuple(PIN_STATE): settings})
                cleanup.callback(lines.release)
            else:
                chip = gpiod.Chip(path)
                cleanup.callback(chip.close)
                lines = chip.get_lines(tuple(PIN_STATE))
                lines.request(consumer=TOOL, type=gpiod.LINE_REQ_DIR_IN)
                cleanup.callback(lines.release)
        setup.require(migration.read_pin_functions(self.paths) == PIN_STATE,
                      'Header pins did not return to verified inputs')

    def add(self, blob):
        path = _overlay(self.paths)
        setup.require(not setup.lexists(path), 'Runtime overlay name is already occupied')
        path.mkdir(mode=0o755)
        descriptor = os.open(path / 'dtbo', os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0))
        try:
            setup.require(os.write(descriptor, blob) == len(blob), 'Runtime overlay write was incomplete')
        finally:
            os.close(descriptor)

    def remove(self):
        setup.require(overlay_state(self.paths) in ('applied', 'empty'), 'Runtime overlay cannot be removed safely')
        _overlay(self.paths).rmdir()

    def wait(self, expected):
        deadline = time.monotonic() + 2.0
        while True:
            # Check the LCD independently even while the new child is settling.
            public._driver(self.paths.root, 'spi0.0', 'panel-mipi-dbi-spi', public.SPI + '/st7789v@0')
            try:
                if public.live_profile(self.paths.root) == expected:
                    return
            except (OSError, ValueError):
                pass
            setup.require(time.monotonic() < deadline, 'Runtime SPI child did not reach its verified state')
            time.sleep(0.05)


def activate(paths, folder, target, *, operations=None, _locks_held=False, _preference_owned=False):
    """Activate a host profile after application shutdown; never retry failed kernel operations."""
    from tools import cap_profile_switch as switch
    from tools import cap_preference
    setup.require(target in ('scout', 'lora'), 'Choose a supported cap runtime profile')
    if not _preference_owned:
        cap_preference.require_legacy_allowed(paths)
    initial = switch._inspect(paths, folder)
    details = describe(paths, folder, initial)
    setup.require(details['can_activate'], details['runtime_reason'])
    switch.planner._active_users(paths)
    ops = operations if operations is not None else Operations(paths)
    with (nullcontext() if _locks_held else setup.locked(setup.Paths(paths.root))), \
            (nullcontext() if _locks_held else setup.locked(switch.LockPaths(paths.root))), \
            (nullcontext() if _locks_held else locked(paths)):
        if not _preference_owned:
            cap_preference.require_legacy_allowed(paths)
        observed = switch._inspect(paths, folder)
        setup.require(observed == initial, 'Host inputs changed before runtime handover')
        switch.planner._active_users(paths)
        prerequisites(paths, folder)
        owner = receipt(paths)
        live, state = public.live_profile(paths.root), overlay_state(paths)
        if owner is not None:
            setup.require(owner['phase'] != 'failed', FAILED)
        if owner is not None and owner['phase'] == 'active' and live == target and not details['runtime_pending']:
            return switch.status(paths, folder)
        if owner is None:
            setup.require(live == 'scout' and state == 'absent', 'Runtime state cannot be adopted')
            owner = dict(schema=1, tool=TOOL, boot_id=observed['boot'], transaction=uuid.uuid4().hex,
                phase='intent', from_profile=live, target_profile=target, overlay_sha256=public.OVERLAY_SHA256,
                module_sha256=MODULE_SHA256, spidev_sha256=SPIDEV_SHA256,
                migration_receipt_sha256=setup.sha(observed['migration_raw']))
        elif owner['phase'] == 'active':
            owner = dict(owner, transaction=uuid.uuid4().hex, from_profile=live, target_profile=target, phase='intent')
        # Only a proven completed registration may resume beyond its write phase.
        setup.require(not (owner['phase'] == 'registering' and state != 'applied'),
                      'An interrupted registration is uncertain; no repeat overlay write is allowed in this boot')
        owner = checkpoint(paths, owner, owner['phase'], target)
        try:
            switch.planner._active_users(paths)
            if target == 'lora' and state != 'applied':
                setup.require(state == 'absent' and owner['phase'] in ('intent', 'inputs', 'removed'),
                              'Runtime registration cannot be safely repeated')
                ops.inputs()
                owner = checkpoint(paths, owner, 'inputs')
                switch.planner._active_users(paths)
                ops.ensure_spidev()
                setup.require(switch._inspect(paths, folder) == observed, 'Host inputs changed before child registration')
                owner = checkpoint(paths, owner, 'registering')
                ops.add(_source(paths, folder))
                ops.wait('lora')
                setup.require(overlay_state(paths) == 'applied', 'Runtime overlay did not apply exactly')
                owner = checkpoint(paths, owner, 'registered')
            elif target == 'scout' and state != 'absent':
                switch.planner._active_users(paths)
                owner = checkpoint(paths, owner, 'removing')
                ops.remove()
                ops.wait('scout')
                setup.require(overlay_state(paths) == 'absent', 'Runtime overlay removal is incomplete')
                owner = checkpoint(paths, owner, 'removed')
            if target == 'scout':
                switch.planner._active_users(paths)
                ops.inputs()
            ops.wait(target)
            after = switch._inspect(paths, folder)
            setup.require(all(after[key] == observed[key] for key in ('config', 'settings', 'migration_raw', 'boot')),
                          'Protected host inputs changed during runtime handover')
            setup.require(public.live_profile(paths.root) == target, 'Runtime profile changed before completion')
            checkpoint(paths, owner, 'active')
        except (setup.SetupError, OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as exc:
            # A kernel failure can have partial effects. Preserve the owner and
            # block automatic retries; never rebind SPI0 to try to repair it.
            checkpoint(paths, owner, 'failed')
            raise setup.SetupError(FAILED + ' ' + str(exc)) from exc
    value = switch.status(paths, folder)
    value.update(requested_profile=target, code='runtime_active', gpio_changed=True,
                 reason='Runtime host profile active. Check the fitted cap separately; no reboot was requested.')
    return value
