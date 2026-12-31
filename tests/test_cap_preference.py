"""Persistent cap selection uses only synthetic files and an injected SPI kernel."""
import json
import os
import shutil
import sys
import uuid

import pytest

from quartermaster.system import cap_preference_state as public
from tools import cap_preference as preference, cap_profile_switch as switch, cap_runtime as runtime
from tests import test_cap_runtime as runtime_tests
from tests.test_cap_profile_plan import live as boot_layout

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux atomic ownership fixtures')
prepared, host, machine = runtime_tests.prepared, runtime_tests.host, runtime_tests.machine


def remember(machine, target):
    return preference.remember(machine.switch_paths, machine.source, target, operations=machine.kernel)


def restore(machine):
    return preference.restore(machine.switch_paths, machine.source, operations=machine.kernel)


def status(machine):
    return public.status(machine.paths.root, os.geteuid())


def record(machine):
    return public.read(machine.paths.root, os.geteuid())


def record_path(machine):
    return machine.paths.at(public.RECORD)


def normal_boot(machine):
    # Model the OS boot boundary: configfs and /run disappear, baseline SPI
    # state returns and the kernel supplies a new boot identity.
    if runtime.public.live_profile(machine.paths.root) == 'lora':
        machine.kernel.remove()
    shutil.rmtree(machine.paths.at('/run/quartermaster'))
    machine.put(machine.paths.at('/proc/sys/kernel/random/boot_id'), str(uuid.uuid4()).encode())
    machine.kernel.calls.clear()


def test_absent_preference_is_read_only_and_keeps_legacy_behavior(machine):
    before = runtime_tests.switch_tests.snapshot(machine)
    assert status(machine) is None
    assert record(machine) is None
    assert runtime_tests.switch_tests.snapshot(machine) == before
    assert runtime_tests.activate(machine, 'lora')['runtime_profile'] == 'lora'
    assert status(machine) is None


@pytest.mark.parametrize('target', ['scout', 'lora'])
def test_explicit_selection_remembers_cap_and_preserves_all_app_settings(machine, target):
    result = remember(machine, target)
    assert result['remembered_profile'] == result['runtime_profile'] == target
    assert result['ready'] and not result['blocked'] and not result['pending']
    assert not result['reboot_requested'] and not result['settings_changed'] and not result['firmware_changed']
    assert result['prepared_profile'] == 'scout' and result['can_remember'] and not result['can_prepare']
    assert result['gpio_changed'] and not result['boot_configuration_changed']
    assert record(machine)['phase'] == 'selected'
    assert record_path(machine).stat().st_mode & 0o777 == 0o644
    assert not status(machine)['blocked'] and not status(machine)['startup_restore_needed']
    runtime_tests.preserved(machine)


def test_previously_prepared_lora_is_replaced_by_exact_reversible_baseline(machine):
    switch.select(machine.switch_paths, machine.source, 'lora')
    assert machine.paths.config.read_bytes() == machine.original
    before = machine.switch_paths.settings.read_bytes()
    result = remember(machine, 'lora')
    assert result['runtime_profile'] == 'lora' and result['prepared_profile'] == 'scout'
    assert result['gpio_changed'] and result['boot_configuration_changed']
    assert machine.paths.config.read_bytes() == machine.original + runtime.migration.SUFFIX
    assert machine.switch_paths.settings.read_bytes() == before
    assert runtime.migration.boot_id(machine.paths) == machine.boot


def test_repeated_choice_does_not_rewrite_files_or_operate_kernel(machine):
    remember(machine, 'lora')
    before = runtime_tests.switch_tests.snapshot(machine)
    calls = list(machine.kernel.calls)
    result = remember(machine, 'lora')
    assert result['ready'] and not result['gpio_changed'] and not result['boot_configuration_changed']
    assert runtime_tests.switch_tests.snapshot(machine) == before
    assert machine.kernel.calls == calls


def test_bidirectional_switch_changes_target_and_owned_child_only(machine):
    for target in ['lora', 'scout', 'lora', 'scout']:
        result = remember(machine, target)
        assert result['runtime_profile'] == record(machine)['target_profile'] == target
        assert not status(machine)['blocked']
        runtime_tests.preserved(machine)
    assert machine.kernel.calls.count('add') == 2
    assert machine.kernel.calls.count('remove') == 2


@pytest.mark.parametrize('target', ['scout', 'lora'])
def test_normal_boot_restores_fresh_owner_and_does_not_rewrite_preference(machine, target):
    remember(machine, target)
    before, previous_owner = record_path(machine).read_bytes(), runtime.receipt(machine.switch_paths)
    normal_boot(machine)
    assert status(machine)['startup_restore_needed'] and status(machine)['blocked']
    assert not status(machine)['preference_pending']
    result = restore(machine)
    assert result['runtime_profile'] == target and result['ready']
    owner = runtime.receipt(machine.switch_paths)
    assert owner['boot_id'] != previous_owner['boot_id'] and owner['transaction'] != previous_owner['transaction']
    assert record_path(machine).read_bytes() == before
    assert not status(machine)['blocked'] and not status(machine)['startup_restore_needed']
    calls = list(machine.kernel.calls)
    assert restore(machine)['ready']
    assert machine.kernel.calls == calls
    assert machine.switch_paths.settings.read_bytes() == machine.saved['/home/pi/.config/quartermaster/config.json']


def test_remembered_lora_after_boot_can_select_scout_without_reactivating_lora(machine):
    from quartermaster.system import cap_startup
    remember(machine, 'lora')
    previous = record(machine)
    normal_boot(machine)
    before = runtime_tests.switch_tests.snapshot(machine)
    assert status(machine)['remembered_profile'] == 'lora'
    assert status(machine)['startup_restore_needed']
    assert cap_startup.header_reason(root=machine.paths.root, owner=os.geteuid()) == cap_startup.CONFIRM_FITTED
    assert not machine.kernel.calls
    assert runtime_tests.switch_tests.snapshot(machine) == before
    assert runtime.public.live_profile(machine.paths.root) == 'scout'
    result = remember(machine, 'scout')
    assert result['ready'] and result['runtime_profile'] == result['remembered_profile'] == 'scout'
    assert 'add' not in machine.kernel.calls and 'remove' not in machine.kernel.calls
    assert record(machine)['target_profile'] == 'scout'
    assert record(machine)['selected_boot'] != previous['selected_boot']
    assert not status(machine)['blocked']
    assert machine.switch_paths.settings.read_bytes() == machine.saved['/home/pi/.config/quartermaster/config.json']
    assert machine.paths.config.read_bytes() == machine.saved['/boot/firmware/config.txt']


def test_boot_applied_lora_without_runtime_ownership_is_not_adopted(machine):
    switch.select(machine.switch_paths, machine.source, 'lora')
    boot_layout(machine, 'lora')
    before = runtime_tests.switch_tests.snapshot(machine)
    with pytest.raises((runtime.setup.SetupError, ValueError), match='baseline|Runtime'):
        remember(machine, 'lora')
    assert runtime_tests.switch_tests.snapshot(machine) == before
    assert not machine.kernel.calls and not record_path(machine).exists()


@pytest.mark.parametrize('phase', ['before-config', 'after-config', 'before-selected'])
@pytest.mark.parametrize('resume', ['scout', 'lora'])
def test_interrupted_baseline_preparation_requires_explicit_choice_and_resumes(machine, monkeypatch, phase, resume):
    switch.select(machine.switch_paths, machine.source, 'lora')
    real = runtime.setup.replace_exact
    def interrupted(paths, path, expected, desired, mode, **kwargs):
        if phase == 'before-config' and path == machine.paths.config:
            raise SystemExit('simulated power loss')
        if phase == 'before-selected' and path == record_path(machine) and json.loads(desired)['phase'] == 'selected':
            raise SystemExit('simulated power loss')
        result = real(paths, path, expected, desired, mode, **kwargs)
        if phase == 'after-config' and path == machine.paths.config:
            raise SystemExit('simulated power loss')
        return result
    with monkeypatch.context() as scoped:
        scoped.setattr(runtime.setup, 'replace_exact', interrupted)
        with pytest.raises(SystemExit):
            remember(machine, 'lora')
    assert record(machine)['phase'] == 'preparing'
    assert status(machine)['blocked'] and status(machine)['preference_pending']
    assert not status(machine)['startup_restore_needed']
    with pytest.raises(runtime.setup.SetupError, match='completed remembered'):
        restore(machine)
    assert not machine.kernel.calls
    assert remember(machine, resume)['ready']
    assert record(machine)['target_profile'] == resume
    runtime_tests.preserved(machine)


def test_interruption_after_committed_choice_can_restore_without_reselecting(machine, monkeypatch):
    def interrupted(*args, **kwargs):
        raise SystemExit('stopped before any kernel operation')
    with monkeypatch.context() as scoped:
        scoped.setattr(runtime, 'activate', interrupted)
        with pytest.raises(SystemExit):
            remember(machine, 'lora')
    assert record(machine)['phase'] == 'selected' and status(machine)['startup_restore_needed']
    assert restore(machine)['ready']


def test_interrupted_kernel_write_is_not_automatically_retried(machine):
    def interrupted(phase):
        if phase == 'after-add':
            raise SystemExit('kernel write completed before owner checkpoint')
    machine.kernel.hook = interrupted
    with pytest.raises(SystemExit):
        remember(machine, 'lora')
    assert status(machine)['blocked'] and not status(machine)['startup_restore_needed']
    assert status(machine)['preference_pending']
    machine.kernel.hook = lambda phase: None
    assert remember(machine, 'lora')['ready']
    assert machine.kernel.calls.count('add') == 1


def test_failed_kernel_operation_stays_blocked_without_repeat_registration(machine):
    def failed(phase):
        if phase == 'after-add':
            raise ValueError('synthetic kernel error')
    machine.kernel.hook = failed
    with pytest.raises(runtime.setup.SetupError, match='handover'):
        remember(machine, 'lora')
    calls = list(machine.kernel.calls)
    assert status(machine)['blocked'] and not status(machine)['startup_restore_needed']
    with pytest.raises(runtime.setup.SetupError):
        restore(machine)
    with pytest.raises(runtime.setup.SetupError):
        remember(machine, 'scout')
    assert machine.kernel.calls == calls


@pytest.mark.parametrize('kind', ['foreign-key', 'duplicate-key', 'mode', 'symlink', 'policy',
                                'migration', 'baseline', 'overlay', 'unknown-file'])
def test_untrusted_preference_or_changed_inputs_stop_before_any_kernel_operation(machine, kind):
    remember(machine, 'scout')
    path = record_path(machine)
    value = record(machine)
    if kind == 'mode':
        path.chmod(0o666)
    elif kind == 'symlink':
        stored = path.with_name('foreign.json')
        path.rename(stored)
        path.symlink_to(stored)
    elif kind == 'unknown-file':
        machine.put(path.with_name('other'), b'foreign')
    elif kind == 'baseline':
        machine.paths.config.write_bytes(machine.paths.config.read_bytes() + b'# foreign change\n')
    elif kind == 'duplicate-key':
        path.write_text(path.read_text().replace('"policy": 1', '"policy": 1, "policy": 1'))
    else:
        key = {'foreign-key': 'extra', 'policy': 'policy', 'migration': 'migration_receipt_sha256',
               'overlay': 'overlay_sha256'}[kind]
        value[key] = 2 if kind == 'policy' else 'f' * 64
        path.write_bytes(runtime.setup.encoded(value))
    calls = list(machine.kernel.calls)
    if kind != 'migration':
        assert status(machine)['blocked']
    with pytest.raises((runtime.setup.SetupError, ValueError, OSError)):
        restore(machine)
    assert machine.kernel.calls == calls


@pytest.mark.parametrize('action', ['select', 'activate', 'rollback', 'legacy-setup', 'approval', 'legacy-trial-remove'])
def test_legacy_owners_cannot_override_even_interrupted_preference(machine, action):
    observed = switch._inspect(machine.switch_paths, machine.source)
    with preference.locked(machine.switch_paths):
        preference._write(machine.switch_paths, preference._intent(observed, 'lora'))
    before = runtime_tests.switch_tests.snapshot(machine)
    operation = {'select': lambda: switch.select(machine.switch_paths, machine.source, 'lora'),
                 'activate': lambda: runtime_tests.activate(machine, 'lora'),
                 'rollback': lambda: runtime.migration.rollback(machine.paths),
                 'legacy-setup': lambda: runtime.setup.host(runtime.setup.Paths(machine.paths.root)),
                 'approval': lambda: runtime.migration.approval_ready(machine.paths),
                 'legacy-trial-remove': lambda: runtime.trial.remove(machine.paths, machine.paths.state)}[action]
    with pytest.raises(runtime.setup.SetupError, match='remembered cap|remembered-cap'):
        operation()
    assert runtime_tests.switch_tests.snapshot(machine) == before
    assert not machine.kernel.calls


@pytest.mark.parametrize('device', ['/dev/ttyACM0', '/dev/spidev0.1', '/dev/gpiochip0'])
def test_live_gps_or_header_owner_blocks_remember_without_new_state(machine, device):
    process = machine.paths.at('/proc/123')
    machine.put(process / 'cmdline', b'synthetic-owner\0')
    (process / 'fd').mkdir()
    (process / 'fd/3').symlink_to(device)
    machine.put(process / 'maps', b'')
    before = runtime_tests.switch_tests.snapshot(machine)
    with pytest.raises(runtime.setup.SetupError, match='in use'):
        remember(machine, 'lora')
    assert runtime_tests.switch_tests.snapshot(machine) == before
    assert not machine.kernel.calls
