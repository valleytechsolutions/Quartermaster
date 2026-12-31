"""Runtime host transitions use synthetic files and an injected kernel interface."""
import hashlib
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import struct
import sys
from types import SimpleNamespace

import pytest

from quartermaster.system import cap_runtime_state as public
from tools import cap_runtime as runtime
from tools import cap_profile_switch as switch
from tests import test_cap_profile_switch as switch_tests
from tests.test_cap_profile_plan import live as boot_layout

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux synthetic ownership fixtures')
prepared, host = switch_tests.prepared, switch_tests.host


class Kernel:
    def __init__(self, fixture):
        self.host, self.paths = fixture, fixture.switch_paths
        self.calls = []
        self.hook = lambda phase: None

    def inputs(self):
        self.calls.append('inputs')
        self.hook('inputs')

    def ensure_spidev(self):
        self.calls.append('spidev')
        self.hook('spidev')
        self.paths.at('/sys/bus/spi/drivers/spidev').mkdir(exist_ok=True)

    def add(self, blob):
        self.calls.append('add')
        self.hook('before-add')
        overlay = runtime._overlay(self.paths)
        overlay.mkdir()
        overlay.chmod(0o755)
        self.host.put(overlay / 'dtbo', blob)
        self.host.put(overlay / 'path', b'\n')
        self.host.put(overlay / 'status', b'applied\n', 0o444)
        phandle = self.paths.at('/proc/device-tree' + public.GPIO + '/phandle').read_bytes()
        self.host.put(self.paths.at('/proc/device-tree' + public.SPI + '/spidev@1/cs-gpios'),
                      phandle + (7).to_bytes(4, 'big') + (1).to_bytes(4, 'big'))
        self.host.put(self.paths.at('/proc/device-tree' + public.SPI + '/spidev@1/status'), b'okay\0')
        self.host.put(self.paths.at('/dev/spidev0.1'), b'synthetic character device')
        device = self.paths.at('/sys/bus/spi/devices/spi0.1')
        device.mkdir()
        (device / 'driver').symlink_to(self.paths.at('/sys/bus/spi/drivers/spidev'), target_is_directory=True)
        (device / 'of_node').symlink_to(self.paths.at('/sys/firmware/devicetree/base' + public.SPI + '/spidev@1'),
                                      target_is_directory=True)
        self.hook('after-add')

    def remove(self):
        self.calls.append('remove')
        self.hook('before-remove')
        overlay = runtime._overlay(self.paths)
        for name in ('dtbo', 'path', 'status'):
            (overlay / name).unlink()
        overlay.rmdir()
        self.paths.at('/proc/device-tree' + public.SPI + '/spidev@1/cs-gpios').unlink()
        self.host.put(self.paths.at('/proc/device-tree' + public.SPI + '/spidev@1/status'), b'disabled\0')
        self.paths.at('/dev/spidev0.1').unlink(missing_ok=True)
        device = self.paths.at('/sys/bus/spi/devices/spi0.1')
        if device.exists():
            shutil.rmtree(device)
        self.hook('after-remove')

    def wait(self, expected):
        self.calls.append('wait-' + expected)
        assert public.live_profile(self.paths.root) == expected


@pytest.fixture
def machine(prepared, monkeypatch):
    item, paths = prepared, prepared.switch_paths
    root = paths.root
    dt = paths.at('/sys/firmware/devicetree/base')
    dt.parent.mkdir(parents=True)
    paths.at('/proc/device-tree').rename(dt)
    paths.at('/proc/device-tree').symlink_to(dt, target_is_directory=True)
    item.put(dt / (public.SPI.lstrip('/') + '/compatible'), b'brcm,bcm2835-spi\0')
    item.put(dt / (public.SPI.lstrip('/') + '/cs-gpios'), b'\0\0\0\7\0\0\0\10\0\0\0\1')
    item.put(dt / (public.GPIO.lstrip('/') + '/phandle'), b'\0\0\0\7')
    item.put(dt / '__symbols__/gpio', (public.GPIO + '\0').encode('ascii'))
    item.put(dt / (public.GPIO.lstrip('/') + '/#gpio-cells'), (2).to_bytes(4, 'big'))
    item.put(dt / (public.GPIO.lstrip('/') + '/gpio-controller'), b'')
    item.put(dt / (public.SPI.lstrip('/') + '/spidev@1/reg'), (1).to_bytes(4, 'big'))
    item.put(dt / (public.SPI.lstrip('/') + '/spidev@1/compatible'), b'spidev\0')
    for name in ('spidev', 'panel-mipi-dbi-spi'):
        paths.at('/sys/bus/spi/drivers/' + name).mkdir(parents=True)
    display = paths.at('/sys/bus/spi/devices/spi0.0')
    display.mkdir(parents=True)
    (display / 'driver').symlink_to(paths.at('/sys/bus/spi/drivers/panel-mipi-dbi-spi'), target_is_directory=True)
    (display / 'of_node').symlink_to(dt / (public.SPI.lstrip('/') + '/st7789v@0'), target_is_directory=True)
    paths.at('/sys/bus/platform/drivers/spi-bcm2835').mkdir(parents=True)
    chip = paths.at('/sys/devices/platform/soc/3f200000.gpio/gpiochip0')
    chip.mkdir(parents=True)
    paths.at('/sys/bus/gpio/devices').mkdir(parents=True)
    paths.at('/sys/bus/gpio/devices/gpiochip0').symlink_to(chip, target_is_directory=True)
    item.put(chip.parent / 'gpio/gpiochip512/label', b'pinctrl-bcm2835\n')
    item.put(paths.at('/dev/gpiochip0'), b'synthetic character device')
    monkeypatch.setattr(public, '_character_device', lambda path: path.read_bytes() == b'synthetic character device')
    paths.at(public.OVERLAYS).mkdir(parents=True)
    item.put(paths.at('/proc/mounts'), b'configfs /sys/kernel/config configfs rw,relatime 0 0\n')
    item.put(paths.at('/boot/config-' + runtime.trial.EXPECTED_KERNEL),
             b'CONFIG_OF_DYNAMIC=y\nCONFIG_OF_OVERLAY=y\nCONFIG_OF_CONFIGFS=y\nCONFIG_CONFIGFS_FS=y\n'
             b'CONFIG_SPI_BCM2835=m\nCONFIG_SPI_SPIDEV=m\n')
    module = b'synthetic reviewed SPI driver'
    monkeypatch.setattr(runtime, 'MODULE_SHA256', hashlib.sha256(module).hexdigest())
    item.put(paths.at('/lib/modules/' + runtime.trial.EXPECTED_KERNEL + '/kernel/drivers/spi/spi-bcm2835.ko.xz'), module)
    peripheral = b'synthetic reviewed spidev driver'
    monkeypatch.setattr(runtime, 'SPIDEV_SHA256', hashlib.sha256(peripheral).hexdigest())
    item.put(paths.at('/lib/modules/' + runtime.trial.EXPECTED_KERNEL + '/kernel/drivers/spi/spidev.ko.xz'), peripheral)
    item.put(paths.at('/usr/sbin/modprobe'), b'synthetic module loader', 0o755)
    blob = (Path(runtime.__file__).parent / 'cap_runtime/cap-lora-runtime.dtbo').read_bytes()
    item.put(item.source.parent / 'cap_runtime/cap-lora-runtime.dtbo', blob)
    paths.at('/run').mkdir()
    monkeypatch.setitem(sys.modules, 'gpiod', SimpleNamespace(request_lines=lambda *a, **k:
                        pytest.fail('Only injected kernel operations may request GPIO')))
    item.kernel = Kernel(item)
    item.saved = {name: paths.at(name).read_bytes() for name in
                  ('/boot/firmware/config.txt', '/home/pi/.config/quartermaster/config.json',
                   '/proc/device-tree' + public.SPI + '/cs-gpios',
                   '/proc/device-tree' + public.GPIO + '/spi0_cs_pins/brcm,pins')}
    item.boot = runtime.migration.boot_id(paths)
    for path in (root, *root.rglob('*')):
        if path.is_dir() and not path.is_symlink() and path.stat().st_mode & 0o022:
            path.chmod(0o755)
    return item


def activate(machine, target):
    return runtime.activate(machine.switch_paths, machine.source, target, operations=machine.kernel)


def check(machine):
    return switch.status(machine.switch_paths, machine.source)


def preserved(machine):
    assert all(machine.switch_paths.at(name).read_bytes() == data for name, data in machine.saved.items())
    assert runtime.migration.boot_id(machine.switch_paths) == machine.boot
    public._driver(machine.switch_paths.root, 'spi0.0', 'panel-mipi-dbi-spi', public.SPI + '/st7789v@0')


def test_packaged_overlay_exact_hash_and_single_child_scope():
    source = Path(runtime.__file__).parent / 'cap_runtime'
    blob = (source / 'cap-lora-runtime.dtbo').read_bytes()
    assert hashlib.sha256(blob).hexdigest() == public.OVERLAY_SHA256
    assert b'/soc/spi@7e204000/spidev@1\0' in blob
    assert b'cs-gpios\0' in blob and b'gpio-spi-cs\0' not in blob
    magic, total, start, strings, _, version, _, _, string_size, size = struct.unpack_from('>10I', blob)
    assert magic == 0xD00DFEED and total == len(blob) and version >= 17
    names = blob[strings:strings + string_size]
    nodes, stack, at = {}, [], start
    while at < start + size:
        token, = struct.unpack_from('>I', blob, at)
        at += 4
        if token == 1:
            end = blob.index(b'\0', at)
            stack.append(blob[at:end].decode('ascii'))
            nodes['/' + '/'.join(stack[1:])] = {}
            at = (end + 4) & ~3
        elif token == 2:
            stack.pop()
        elif token == 3:
            length, offset = struct.unpack_from('>II', blob, at)
            at += 8
            key = names[offset:names.index(b'\0', offset)].decode('ascii')
            nodes['/' + '/'.join(stack[1:])][key] = blob[at:at + length]
            at = (at + length + 3) & ~3
        elif token == 9:
            assert not stack
            break
        else:
            assert token == 4
    assert nodes == {
        '/': {'compatible': b'brcm,bcm2835\0'},
        '/fragment@0': {'target-path': (public.SPI + '/spidev@1\0').encode('ascii')},
        '/fragment@0/__overlay__': {'status': b'okay\0', 'cs-gpios': b'\xff' * 4 + struct.pack('>II', 7, 1)},
        '/__fixups__': {'gpio': b'/fragment@0/__overlay__:cs-gpios:0\0'},
    }


@pytest.mark.parametrize('name,value', [
    ('__symbols__/gpio', b'/soc/unreviewed-gpio\0'),
    (public.GPIO.lstrip('/') + '/#gpio-cells', (3).to_bytes(4, 'big')),
    (public.GPIO.lstrip('/') + '/gpio-controller', b'changed'),
    (public.SPI.lstrip('/') + '/spidev@1/cs-gpios', struct.pack('>III', 7, 7, 1)),
])
def test_gpio_fixup_and_clean_scout_shape_are_required_before_mutation(machine, name, value):
    machine.put(machine.paths.at('/proc/device-tree/' + name), value)
    assert not check(machine)['can_activate']
    with pytest.raises((runtime.setup.SetupError, OSError, ValueError)):
        activate(machine, 'lora')
    assert not machine.kernel.calls and not runtime._directory(machine.switch_paths).exists()
    preserved(machine)


@pytest.mark.parametrize('change', ['missing', 'active-high', 'wrong-pin', 'wrong-phandle', 'grandchild', 'cs-high', 'singular'])
def test_runtime_lora_requires_exact_child_chip_select(machine, change):
    activate(machine, 'lora')
    child = machine.paths.at('/proc/device-tree' + public.SPI + '/spidev@1')
    if change == 'missing':
        (child / 'cs-gpios').unlink()
    elif change == 'grandchild':
        machine.put(child / 'foreign@0/reg', bytes(4))
    elif change in ('cs-high', 'singular'):
        machine.put(child / ('spi-cs-high' if change == 'cs-high' else 'cs-gpio'), b'')
    else:
        values = {'active-high': (7, 7, 0), 'wrong-pin': (7, 8, 1), 'wrong-phandle': (8, 7, 1)}[change]
        (child / 'cs-gpios').write_bytes(struct.pack('>III', *values))
    assert public.status(machine.paths.root, os.geteuid())['blocked']
    calls = list(machine.kernel.calls)
    with pytest.raises((runtime.setup.SetupError, OSError, ValueError)):
        activate(machine, 'scout')
    assert machine.kernel.calls == calls
    preserved(machine)


@pytest.mark.parametrize('phase', ['after-add', 'after-remove'])
def test_incomplete_chip_select_property_lifecycle_fails_without_retry(machine, phase):
    child = machine.paths.at('/proc/device-tree' + public.SPI + '/spidev@1/cs-gpios')
    if phase == 'after-remove':
        activate(machine, 'lora')
    def incomplete(where):
        if where == phase:
            if phase == 'after-add':
                child.unlink()
            else:
                machine.put(child, struct.pack('>III', 7, 7, 1))
    machine.kernel.hook = incomplete
    with pytest.raises(runtime.setup.SetupError, match='could not be verified'):
        activate(machine, 'lora' if phase == 'after-add' else 'scout')
    assert runtime.receipt(machine.switch_paths)['phase'] == 'failed'
    assert public.status(machine.paths.root, os.geteuid())['blocked']
    calls = list(machine.kernel.calls)
    with pytest.raises((runtime.setup.SetupError, OSError, ValueError)):
        activate(machine, 'scout')
    assert machine.kernel.calls == calls
    preserved(machine)


def test_inspection_is_passive_and_keeps_boot_choice_distinct(machine, monkeypatch):
    assert public.status(machine.paths.root, os.geteuid()) is None
    monkeypatch.setattr(runtime.Operations, 'inputs', lambda *_: pytest.fail('Status changed GPIO'))
    first = check(machine)
    assert first['runtime_supported'] and first['can_activate'] and first['runtime_profile'] == 'scout', json.dumps(first)
    assert not runtime._directory(machine.switch_paths).exists()
    switch.select(machine.switch_paths, machine.source, 'lora')
    value = check(machine)
    assert value['runtime_supported'] and value['prepared_profile'] == 'lora'
    assert value['active_profile'] == 'scout' and 'Next boot is prepared for LoRa' in value['runtime_reason']
    assert not machine.kernel.calls
    assert first['gpio_changed'] is False


def test_repeated_runtime_roundtrip_preserves_boot_settings_display_and_boot_id(machine):
    for target in ('lora', 'scout', 'lora', 'scout'):
        value = activate(machine, target)
        assert not value['blocked'] and value['runtime_profile'] == target and value['active_profile'] == target
        assert value['runtime_supported'] and value['can_activate'] and not value['runtime_pending']
        assert value['prepared_profile'] == 'scout' and not value['hardware_verified']
        assert value['gpio_changed'] is True
        marker = public.status(machine.paths.root, os.geteuid())
        assert marker['runtime_profile'] == target and not marker['blocked']
        child = machine.paths.at('/proc/device-tree' + public.SPI + '/spidev@1/cs-gpios')
        assert child.exists() is (target == 'lora')
        if target == 'lora':
            assert child.read_bytes() == struct.pack('>III', 7, 7, 1)
        preserved(machine)
    assert machine.kernel.calls.count('add') == machine.kernel.calls.count('remove') == 2


def test_repeated_active_choice_performs_no_kernel_operations(machine):
    activate(machine, 'lora')
    before, owner = list(machine.kernel.calls), runtime.receipt(machine.switch_paths)
    same = activate(machine, 'lora')
    assert same['runtime_profile'] == 'lora' and same['gpio_changed'] is False
    assert machine.kernel.calls == before and runtime.receipt(machine.switch_paths) == owner


@pytest.mark.parametrize('phase,target', [('after-add', 'lora'), ('after-add', 'scout'), ('after-remove', 'scout')])
def test_known_completed_kernel_step_can_finish_after_interruption(machine, phase, target):
    if phase == 'after-remove':
        activate(machine, 'lora')
    def crash(where):
        if where == phase:
            raise SystemExit('Simulated process termination')
    machine.kernel.hook = crash
    with pytest.raises(SystemExit):
        activate(machine, 'scout' if phase == 'after-remove' else 'lora')
    assert public.status(machine.paths.root, os.geteuid())['blocked']
    machine.kernel.hook = lambda _: None
    assert activate(machine, target)['runtime_profile'] == target
    preserved(machine)


def test_interrupted_registration_without_verified_child_is_never_reissued(machine):
    machine.kernel.hook = lambda phase: (_ for _ in ()).throw(SystemExit()) if phase == 'before-add' else None
    with pytest.raises(SystemExit):
        activate(machine, 'lora')
    machine.kernel.hook = lambda _: None
    calls = list(machine.kernel.calls)
    for target in ('lora', 'scout'):
        with pytest.raises(runtime.setup.SetupError, match='uncertain'):
            activate(machine, target)
    assert machine.kernel.calls == calls
    preserved(machine)


@pytest.mark.parametrize('phase', ['before-add', 'after-add', 'before-remove', 'after-remove', 'inputs', 'spidev'])
def test_kernel_failure_is_retained_and_never_automatically_retried(machine, phase):
    if 'remove' in phase:
        activate(machine, 'lora')
    def fail(where):
        if where == phase:
            raise OSError('synthetic kernel refusal')
    machine.kernel.hook = fail
    with pytest.raises(runtime.setup.SetupError, match='could not be verified'):
        activate(machine, 'scout' if 'remove' in phase else 'lora')
    assert runtime.receipt(machine.switch_paths)['phase'] == 'failed'
    assert public.status(machine.paths.root, os.geteuid())['blocked']
    calls = list(machine.kernel.calls)
    with pytest.raises((runtime.setup.SetupError, ValueError)):
        activate(machine, 'lora')
    assert machine.kernel.calls == calls
    preserved(machine)


@pytest.mark.parametrize('kind', ['module', 'spidev-module', 'overlay-source', 'foreign-overlay', 'gpio-label', 'mount', 'kernel', 'display'])
def test_changed_prerequisites_refuse_before_kernel_or_receipt_writes(machine, kind):
    paths = machine.switch_paths
    if kind == 'foreign-overlay':
        paths.at(public.OVERLAYS + '/another-owner').mkdir()
    elif kind == 'display':
        (paths.at('/sys/bus/spi/devices/spi0.0') / 'driver').unlink()
    else:
        path = {'module': paths.at('/lib/modules/' + runtime.trial.EXPECTED_KERNEL + '/kernel/drivers/spi/spi-bcm2835.ko.xz'),
                'spidev-module': paths.at('/lib/modules/' + runtime.trial.EXPECTED_KERNEL + '/kernel/drivers/spi/spidev.ko.xz'),
                'overlay-source': machine.source.parent / 'cap_runtime/cap-lora-runtime.dtbo',
                'gpio-label': paths.at('/sys/devices/platform/soc/3f200000.gpio/gpio/gpiochip512/label'),
                'mount': paths.at('/proc/mounts'), 'kernel': paths.at('/boot/config-' + runtime.trial.EXPECTED_KERNEL)}[kind]
        path.write_bytes(b'changed')
    assert not check(machine)['can_activate']
    with pytest.raises((runtime.setup.SetupError, OSError, ValueError)):
        activate(machine, 'lora')
    assert not machine.kernel.calls and not runtime._directory(paths).exists()


def test_active_owner_blocks_before_transition(machine):
    process = machine.paths.at('/proc/9991')
    machine.put(process / 'cmdline', b'python3\0-m\0quartermaster\0')
    machine.put(process / 'stat', b'irrelevant')
    assert check(machine)['can_activate'], 'App close releases its owner before the root helper activates'
    with pytest.raises(runtime.setup.SetupError, match='active'):
        activate(machine, 'lora')
    assert not machine.kernel.calls and not runtime._directory(machine.switch_paths).exists()


def test_lora_boot_baseline_is_not_rebound_to_enable_runtime_switching(machine):
    switch.select(machine.switch_paths, machine.source, 'lora')
    boot_layout(machine, 'lora')
    value = check(machine)
    assert not value['runtime_supported'] and not value['can_activate']
    assert 'Scout boot baseline' in value['runtime_reason']
    with pytest.raises(runtime.setup.SetupError):
        activate(machine, 'scout')
    assert not machine.kernel.calls


@pytest.mark.parametrize('kind', ['stale-boot', 'marker-target', 'valid-target-mismatch', 'marker-mode', 'missing-marker',
                                  'missing-receipt', 'receipt-mode', 'directory-mode', 'overlay', 'device', 'display'])
def test_public_runtime_marker_never_overrides_changed_live_evidence(machine, kind):
    activate(machine, 'lora')
    paths = machine.switch_paths
    marker = paths.at(public.MARKER)
    if kind in ('stale-boot', 'marker-target'):
        value = json.loads(marker.read_text())
        value['boot_id' if kind == 'stale-boot' else 'runtime_profile'] = 'changed'
        marker.write_text(json.dumps(value))
    elif kind == 'marker-mode':
        marker.chmod(0o666)
    elif kind == 'valid-target-mismatch':
        value = json.loads(marker.read_text())
        value['target_profile'] = 'scout'
        marker.write_text(json.dumps(value))
    elif kind == 'missing-marker':
        marker.unlink()
    elif kind == 'missing-receipt':
        (marker.parent / 'receipt.json').unlink()
    elif kind == 'receipt-mode':
        (marker.parent / 'receipt.json').chmod(0o644)
    elif kind == 'directory-mode':
        marker.parent.chmod(0o700)
    elif kind == 'overlay':
        (runtime._overlay(paths) / 'dtbo').write_bytes(b'foreign')
    elif kind == 'device':
        paths.at('/dev/spidev0.1').write_bytes(b'not a character device')
    else:
        (paths.at('/sys/bus/spi/devices/spi0.0') / 'driver').unlink()
    assert public.status(paths.root, os.geteuid())['blocked']


def test_runtime_lock_is_exclusive(machine):
    with runtime.locked(machine.switch_paths):
        with pytest.raises(runtime.setup.SetupError, match='Another cap'):
            activate(machine, 'lora')
    assert not machine.kernel.calls


def test_spidev_load_is_only_needed_after_idle_and_pending_marker(machine):
    machine.paths.at('/sys/bus/spi/drivers/spidev').rmdir()
    assert check(machine)['can_activate'] and not machine.kernel.calls
    def watch(phase):
        if phase == 'spidev':
            assert public.status(machine.paths.root, os.geteuid())['blocked']
    machine.kernel.hook = watch
    assert activate(machine, 'lora')['runtime_profile'] == 'lora'


@pytest.mark.parametrize('name', ['/run/quartermaster', public.DIRECTORY, public.MARKER])
def test_inaccessible_runtime_path_blocks_instead_of_falling_back(machine, monkeypatch, name):
    with runtime.locked(machine.switch_paths):
        pass
    original = Path.lstat
    def inaccessible(path, *args, **kwargs):
        if path == machine.paths.at(name):
            raise PermissionError('synthetic inaccessible owner')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'lstat', inaccessible)
    assert public.status(machine.paths.root, os.geteuid())['blocked']


@pytest.mark.parametrize('start', ['scout', 'lora'])
@pytest.mark.parametrize('boundary', ['pending-marker', 'intent-receipt', 'completed-receipt'])
def test_checkpoint_write_boundaries_block_transport_and_remain_recoverable(machine, monkeypatch, start, boundary):
    activate(machine, start)
    target = 'lora' if start == 'scout' else 'scout'
    original = runtime._write
    def interrupted(paths, name, value, mode):
        original(paths, name, value, mode)
        hit = ((boundary == 'pending-marker' and name == 'status.json' and value['runtime_pending']) or
               (boundary == 'intent-receipt' and name == 'receipt.json' and value['phase'] == 'intent') or
               (boundary == 'completed-receipt' and name == 'receipt.json' and value['phase'] == 'active'))
        if hit:
            assert public.status(paths.root, os.geteuid())['blocked']
            raise SystemExit('synthetic crash between atomic files')
    monkeypatch.setattr(runtime, '_write', interrupted)
    with pytest.raises(SystemExit):
        activate(machine, target)
    monkeypatch.setattr(runtime, '_write', original)
    assert public.status(machine.paths.root, os.geteuid())['blocked']
    assert check(machine)['intended_profile'] == target
    assert activate(machine, target)['runtime_profile'] == target


@pytest.mark.parametrize('version', [1, 2])
def test_real_gpio_adapter_requests_only_inputs_and_releases_before_readback(machine, monkeypatch, version):
    events = []
    lines = SimpleNamespace(release=lambda: events.append('release'))
    if version == 2:
        def request(path, *, consumer, config):
            assert path == str(machine.paths.at('/dev/gpiochip0')) and consumer == runtime.TOOL
            assert config == {(7, 22, 23): 'input-settings'}
            events.append('request-inputs')
            return lines
        def settings(*, direction):
            assert direction == 'input'
            return 'input-settings'
        api = SimpleNamespace(request_lines=request, LineSettings=settings,
                              line=SimpleNamespace(Direction=SimpleNamespace(INPUT='input')))
    else:
        def request(*, consumer, type):
            assert consumer == runtime.TOOL and type == 'input'
            events.append('request-inputs')
        lines.request = request
        def get_lines(pins):
            assert pins == (7, 22, 23)
            return lines
        def chip(path):
            assert path == str(machine.paths.at('/dev/gpiochip0'))
            return SimpleNamespace(get_lines=get_lines, close=lambda: events.append('close'))
        api = SimpleNamespace(Chip=chip, LINE_REQ_DIR_IN='input')
    monkeypatch.setitem(sys.modules, 'gpiod', api)
    def readback(paths):
        assert 'release' in events
        events.append('read-inputs')
        return runtime.PIN_STATE
    monkeypatch.setattr(runtime.migration, 'read_pin_functions', readback)
    runtime.Operations(machine.switch_paths).inputs()
    assert events == (['request-inputs', 'release', 'close', 'read-inputs'] if version == 1 else
                      ['request-inputs', 'release', 'read-inputs'])


def test_real_module_adapter_loads_only_fixed_spidev_and_never_reloads(machine, monkeypatch):
    driver = machine.paths.at('/sys/bus/spi/drivers/spidev')
    driver.rmdir()
    calls = []
    def run(command, **kwargs):
        assert command == [str(machine.paths.at('/usr/sbin/modprobe')), '--config=/dev/null',
                           '--ignore-install', '--', 'spidev']
        assert kwargs['timeout'] == 5 and kwargs['check'] is False
        assert kwargs['stdin'] is runtime.subprocess.DEVNULL
        calls.append(command)
        driver.mkdir()
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(runtime.subprocess, 'run', run)
    operations = runtime.Operations(machine.switch_paths)
    operations.ensure_spidev()
    operations.ensure_spidev()
    assert len(calls) == 1


def test_kernel_setup_error_records_failed_receipt(machine):
    def fail(phase):
        if phase == 'inputs':
            raise runtime.setup.SetupError('Input readback changed')
    machine.kernel.hook = fail
    with pytest.raises(runtime.setup.SetupError, match='Input readback changed'):
        activate(machine, 'lora')
    assert runtime.receipt(machine.switch_paths)['phase'] == 'failed'


def test_cli_failed_activation_reports_gpio_effects_as_unknown(machine, monkeypatch):
    monkeypatch.setattr(switch, 'Paths', lambda: machine.switch_paths)
    monkeypatch.setattr(runtime.trial, 'require_root', lambda: None)
    def refused(*args, **kwargs):
        raise runtime.setup.SetupError('Synthetic uncertain activation')
    monkeypatch.setattr(runtime, 'activate', refused)
    output = io.StringIO()
    with redirect_stdout(output):
        assert switch.main(['--activate', 'lora']) == 1
    value = json.loads(output.getvalue())
    assert value['blocked'] and value['gpio_changed'] is None
    assert value['requested_profile'] == 'lora' and not value['reboot_requested']


def test_owner_is_rechecked_after_pending_marker_before_gpio(machine, monkeypatch):
    original = runtime.checkpoint
    def checkpoint(paths, owner, phase, target=None):
        result = original(paths, owner, phase, target)
        if phase == 'intent':
            process = paths.at('/proc/9991')
            machine.put(process / 'cmdline', b'python3\0-m\0quartermaster\0')
            machine.put(process / 'stat', b'irrelevant')
        return result
    monkeypatch.setattr(runtime, 'checkpoint', checkpoint)
    with pytest.raises(runtime.setup.SetupError, match='active'):
        activate(machine, 'lora')
    assert not machine.kernel.calls
    assert public.status(machine.paths.root, os.geteuid())['blocked']
