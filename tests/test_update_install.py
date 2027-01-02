"""Root updater checks against synthetic files and package-manager responses."""
import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import subprocess
import tarfile
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(sys.platform != 'linux', reason='Linux process and package ownership')
spec = importlib.util.spec_from_file_location('update_install', Path(__file__).parents[1] / 'packaging/update_install.py')
if sys.platform == 'linux':
    updater = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(updater)


def tar(items):
    result = io.BytesIO()
    with tarfile.open(fileobj=result, mode='w') as out:
        for name, options in items:
            item = tarfile.TarInfo(name)
            item.mode, item.uid, item.gid = 0o644, 0, 0
            data = options.pop('data', b'fixture')
            item.size = len(data)
            for key, value in options.items():
                setattr(item, key, value)
            out.addfile(item, io.BytesIO(data))
    result.seek(0)
    return result


@pytest.mark.parametrize('platform', ['cardputer', 'pi'])
def test_package_payload_stays_inside_exact_platform_layout(platform):
    root = updater.ROOTS[platform].lstrip('/')
    members = [(root + '/quartermaster/' + name, {}) for name in ('__init__.py', '__main__.py')]
    members += [('usr/lib/quartermaster/update_install.py', {})]
    updater.archive_members(tar(members), platform)


@pytest.mark.parametrize('bad', [('../boot/config.txt', {}), ('/etc/passwd', {}),
    ('home/pi/.config/quartermaster/config.json', {}), ('boot/firmware/config.txt', {}),
    ('etc/sudoers.d/quartermaster-updates', {}), ('usr/lib/quartermaster/radiod.py', {'mode': 0o4755}),
    ('usr/lib/quartermaster/radiod.py', {'type': tarfile.SYMTYPE, 'linkname': '/etc/passwd'}),
    ('usr/lib/quartermaster/radiod.py', {'uid': 1000})])
def test_payload_refuses_other_paths_links_owners_and_privilege_bits(bad):
    with pytest.raises(updater.Refused):
        updater.archive_members(tar([(bad[0], dict(bad[1]))]), 'cardputer')


def test_control_rejects_unreviewed_hooks():
    updater.archive_members(tar([(name, {}) for name in ('control', 'postinst', 'prerm')]), 'pi', control=True)
    with pytest.raises(updater.Refused):
        updater.archive_members(tar([('preinst', {})]), 'pi', control=True)


@pytest.mark.parametrize('change', ['none', 'other-command', 'other-user', 'mode'])
def test_pi_authorization_accepts_only_reviewed_bytes_and_permissions(change):
    root = updater.ROOTS['pi'].lstrip('/')
    members = [(root + '/quartermaster/' + name, {}) for name in ('__init__.py', '__main__.py')]
    members += [('usr/lib/quartermaster/update_install.py', {})]
    data = updater.PI_AUTHORIZATION
    if change == 'other-command':
        data += b'_quartermaster ALL=(root) NOPASSWD: ALL\n'
    if change == 'other-user':
        data = data.replace(b'_quartermaster, %quartermaster-radio ALL', b'ALL ALL')
    members += [(updater.AUTHORIZATION.lstrip('/'), {'data': data, 'mode': 0o644 if change == 'mode' else 0o440})]
    if change == 'none':
        assert updater.archive_members(tar(members), 'pi')[updater.AUTHORIZATION.lstrip('/')] == data
    else:
        with pytest.raises(updater.Refused, match='authorization differs'):
            updater.archive_members(tar(members), 'pi')


def test_authorization_constant_matches_packaged_policy_source():
    path = Path(__file__).parents[1] / 'packaging/quartermaster-updates.sudoers'
    assert path.read_bytes().replace(b'\r\n', b'\n') == updater.PI_AUTHORIZATION


def installed_rows():
    return {'python3': [('3.13.0', 'arm64', 'install ok installed', '')],
            'smbus2': [('1.0', 'all', 'install ok installed', 'python3-smbus (= 1.0)')]}


@pytest.mark.parametrize('depends', ['python3 (>= 3.11)', 'missing | python3', 'python3-smbus (>= 1.0)', 'python3:any'])
def test_installed_dependencies_and_versioned_virtual_alternatives(depends):
    updater.dependencies({'Depends': depends}, installed_rows(), 'arm64', 'quartermaster')


@pytest.mark.parametrize('depends', ['missing', 'python3 (>= 4.0)', 'python3-smbus (>> 1.0)', 'python3 [arm64]', 'python3:amd64'])
def test_missing_old_foreign_or_unsupported_dependencies_refuse(depends):
    with pytest.raises(updater.Refused):
        updater.dependencies({'Depends': depends}, installed_rows(), 'arm64', 'quartermaster')


def test_conflicting_package_is_not_silently_replaced():
    with pytest.raises(updater.Refused):
        updater.dependencies({'Conflicts': 'python3'}, installed_rows(), 'arm64', 'quartermaster')


@pytest.fixture
def machine(tmp_path, monkeypatch):
    root = tmp_path / 'root'
    root.mkdir()
    # Model privileged ownership only inside this synthetic machine. Keep real
    # inode/type/mode/time and descriptor behavior so ordinary-user CI exercises
    # the same production checks without chown privileges or weaker guards.
    actual_stat, actual_lstat, actual_fstat, actual_chown = os.stat, os.lstat, os.fstat, os.chown
    actual_uid, actual_gid = os.geteuid(), os.getegid()
    owners = {}

    def inside(name, dir_fd=None):
        if isinstance(name, int):
            name = os.readlink('/proc/self/fd/' + str(name))
        elif dir_fd is not None:
            name = Path(os.readlink('/proc/self/fd/' + str(dir_fd))) / name
        return Path(os.path.abspath(name)).is_relative_to(root)

    def modeled(info):
        uid, gid = owners.get((info.st_dev, info.st_ino),
            (0 if info.st_uid == actual_uid else info.st_uid, 0 if info.st_gid == actual_gid else info.st_gid))
        fields = {key: getattr(info, key) for key in dir(info) if key.startswith('st_')}
        fields.update(st_uid=uid, st_gid=gid)
        return SimpleNamespace(**fields)

    def fixture_stat(name, *, dir_fd=None, follow_symlinks=True):
        info = actual_stat(name, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        return modeled(info) if inside(name, dir_fd) else info

    def fixture_fstat(fd):
        info = actual_fstat(fd)
        return modeled(info) if inside(fd) else info

    def fixture_lstat(name, *, dir_fd=None):
        info = actual_lstat(name, dir_fd=dir_fd)
        return modeled(info) if inside(name, dir_fd) else info

    def fixture_chown(name, uid, gid, *, dir_fd=None, follow_symlinks=True):
        if not inside(name, dir_fd):
            return actual_chown(name, uid, gid, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        info = fixture_stat(name, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        owners[info.st_dev, info.st_ino] = (info.st_uid if uid == -1 else uid, info.st_gid if gid == -1 else gid)

    monkeypatch.setattr(updater.os, 'stat', fixture_stat)
    monkeypatch.setattr(updater.os, 'lstat', fixture_lstat)
    monkeypatch.setattr(updater.os, 'fstat', fixture_fstat)
    monkeypatch.setattr(updater.os, 'chown', fixture_chown)
    def put(name, data=b'fixture', mode=0o644):
        path = root / name.lstrip('/')
        path.parent.mkdir(parents=True, exist_ok=True)
        for folder in (path.parent, *path.parent.parents):
            if not folder.is_relative_to(root):
                break
            folder.chmod(0o755)
        path.write_bytes(data)
        path.chmod(mode)
        return path
    secure = updater.secure
    monkeypatch.setattr(updater, 'secure', lambda path, **kw: secure(path, root=root, owner=0,
        **{k: v for k, v in kw.items() if k != 'owner'}))
    for path in ('/var/lib/dpkg/lock', '/var/lib/dpkg/lock-frontend', '/usr/lib/quartermaster/update_install.py'):
        put(path)
    (root / 'var/cache').mkdir()
    (root / 'proc').mkdir()
    app = updater.ROOTS['cardputer']
    for path in ('quartermaster/__init__.py', 'quartermaster/__main__.py', 'quartermaster/online/update_release.py'):
        put(app + '/' + path)
    put('/home/pi/.config/quartermaster/config.json', b'{"saved":true}', 0o600)
    put('/boot/firmware/config.txt', b'retained boot\n')
    item = SimpleNamespace(root=root, put=put, platform='cardputer', version='1.0.0', state='install ok installed', calls=[],
                           fail_install=False, changed_protected=False, download_fail=False)
    class Release:
        @staticmethod
        def identity(platform, target):
            assert platform == item.platform
            package = 'quartermaster' if platform == 'cardputer' else 'quartermaster-pi'
            return package, ('v' if platform == 'cardputer' else 'pi-v') + target, package + '_' + target + '_all.deb'
        @staticmethod
        def fetch(platform, target):
            return dict(filename=Release.identity(platform, target)[2], sha256='a' * 64, size=7)
        @staticmethod
        def download(offer, output):
            if item.download_fail:
                raise ValueError('Synthetic download unavailable')
            output.write(b'fixture')
    item.release = Release
    def run(args, **kwargs):
        item.calls.append(tuple(args))
        package = 'quartermaster' if item.platform == 'cardputer' else 'quartermaster-pi'
        if args[:2] == ['/usr/bin/dpkg-query', '-S']:
            return 0, (package + ': ' + args[2] + '\n').encode()
        if '${Conffiles}' in ' '.join(args):
            return 0, (' /etc/quartermaster/display ' + hashlib.md5(b'st7735-128\n').hexdigest() + '\n').encode()
        if args[:2] == ['/usr/bin/dpkg-query', '-W']:
            return 0, (package + '\t' + item.version + '\tall\t' + item.state + '\t\n'
                        'python3\t3.13.0\tarm64\tinstall ok installed\t\n'
                        'sudo\t1.9.16\tarm64\tinstall ok installed\t\n').encode()
        if args[:2] == ['/usr/bin/dpkg', '--compare-versions']:
            if args[3] == 'gt':
                newer = [tuple(map(int, value.split('.'))) for value in (args[2], args[4])]
                return (0 if newer[0] > newer[1] else 1), b''
            return (0 if args[2] != args[4] else 1), b''
        if args[:2] == ['/usr/bin/dpkg-deb', '--field']:
            return 0, ('Package: ' + package + '\nVersion: 1.1.0\nArchitecture: all\nInstalled-Size: 1\n'
                       'Depends: python3' + (', sudo (>= 1.9.10)' if item.platform == 'pi' else '') + '\n').encode()
        if args == ['/usr/bin/dpkg', '--print-architecture']:
            return 0, b'arm64\n'
        if '--force-confold' in args:
            if item.fail_install:
                item.state = 'install ok half-configured'
                return 1, b'failed'
            item.version = '1.1.0'
            if item.changed_protected:
                put('/boot/firmware/config.txt', b'changed')
        return 0, b''
    item.run = run
    for path in (root, *root.rglob('*')):
        if path.is_dir():
            path.chmod(0o755)
    monkeypatch.setattr(updater, 'contents', lambda *args: None)
    return item


def install(machine):
    def network(platform, target, stage, release, run):
        offer = release.fetch(platform, target)
        with open(stage / offer['filename'], 'x+b') as output:
            release.download(offer, output)
        return offer
    return updater.Installer(machine.platform, '1.1.0', machine.release, root=machine.root, run=machine.run, network=network)


def test_machine_ownership_agrees_across_path_descriptor_and_symlink_stats(machine):
    path = machine.put('/fixture-owner')
    link = path.with_name('fixture-link')
    link.symlink_to(path.name)
    os.chown(link, 1234, 1235, follow_symlinks=False)
    identity = lambda s: (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid, s.st_nlink,
                          s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    with path.open('rb') as handle:
        assert identity(path.lstat()) == identity(os.lstat(path)) == identity(os.stat(path)) == identity(os.fstat(handle.fileno()))
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert identity(os.lstat(link.name, dir_fd=directory)) == identity(link.lstat()) == identity(os.stat(link, follow_symlinks=False))
    finally:
        os.close(directory)
    assert (link.lstat().st_uid, link.lstat().st_gid) == (1234, 1235)
    assert (link.stat().st_uid, link.stat().st_gid) == (0, 0)
    outside = machine.root.parent / 'outside-owner-model'
    outside.write_bytes(b'outside')
    with outside.open('rb') as handle:
        assert identity(outside.lstat()) == identity(os.stat(outside)) == identity(os.fstat(handle.fileno()))
    assert (outside.lstat().st_uid, outside.lstat().st_gid) == (os.geteuid(), os.getegid())


def test_complete_install_is_configured_preserves_files_and_has_completed_journal(machine):
    before = updater.protected(machine.root)
    value = install(machine).outcome()
    assert value['success'] and value['restart_safe'] and not value['outcome_uncertain'], value['reason']
    assert updater.protected(machine.root) == before
    journal = json.loads((machine.root / updater.STATE.lstrip('/') / 'journal.json').read_bytes())
    assert journal['phase'] == 'completed' and journal['version'] == '1.1.0'
    assert sum('--force-confold' in args for args in machine.calls) == 1


def test_download_refusal_can_reopen_configured_existing_app(machine):
    machine.download_fail = True
    value = install(machine).outcome()
    assert not value['success'] and value['restart_safe'] and not value['outcome_uncertain']
    assert not any('--force-confold' in args for args in machine.calls)


def test_official_diy_service_home_is_preserved_and_does_not_own_updater_state(machine):
    setting = machine.put('/var/lib/quartermaster/.config/quartermaster/config.json', b'{"service":true}', 0o600)
    (machine.root / 'var/lib/quartermaster').chmod(0o750)
    before = setting.read_bytes()
    assert not Path(updater.STATE).is_relative_to('/var/lib/quartermaster')
    assert str(setting) in updater.protected(machine.root)
    value = install(machine).outcome()
    assert value['success'], value['reason']
    assert setting.read_bytes() == before
    assert (machine.root / 'var/lib/quartermaster').stat().st_mode & 0o777 == 0o750


def test_pi_install_preserves_service_settings_display_and_admin_policy(machine, monkeypatch):
    machine.platform = 'pi'
    for name in ('quartermaster/__init__.py', 'quartermaster/__main__.py', 'quartermaster/online/update_release.py'):
        machine.put(updater.ROOTS['pi'] + '/' + name)
    settings = machine.put('/var/lib/quartermaster/.config/quartermaster/config.json', b'{"saved":"DIY"}', 0o600)
    display = machine.put('/etc/quartermaster/display', b'st7789-240\n')
    policy = machine.put(updater.AUTHORIZATION, updater.PI_AUTHORIZATION + b'# Administrator note retained\n', 0o440)
    before = {path: path.read_bytes() for path in (settings, display, policy)}
    monkeypatch.setattr(updater, 'contents', lambda *args: {'etc/quartermaster/display': b'st7735-128\n',
        updater.AUTHORIZATION.lstrip('/'): updater.PI_AUTHORIZATION})
    value = install(machine).outcome()
    assert value['success'] and value['restart_safe'], value['reason']
    assert all(path.read_bytes() == raw for path, raw in before.items())


@pytest.mark.parametrize('arguments', [
    ['--platform', 'pi', '--version', '1.1.0', '--platform', 'cardputer'],
    ['--platform', 'pi', '--version', '1.1.0', '--version', '9.0.0'],
    ['--version', '1.1.0', '--platform', 'pi'],
    ['--platform', 'pi', '--version', '1.1.0', '--root', '/tmp'],
])
def test_exact_cli_shape_cannot_override_fixed_authorization(arguments):
    with pytest.raises(SystemExit) as exc:
        updater.main(arguments)
    assert exc.value.code == 2


def test_insufficient_remaining_budget_refuses_before_install(machine):
    runner = install(machine)
    import time
    runner.deadline = time.monotonic() + 100
    value = runner.outcome()
    assert not value['success'] and value['restart_safe'] and not value['outcome_uncertain']
    assert 'time budget' in value['reason']
    assert not any('--force-confold' in args for args in machine.calls)


def test_failed_install_is_uncertain_never_retried_and_does_not_restart(machine):
    machine.fail_install = True
    value = install(machine).outcome()
    assert not value['success'] and not value['restart_safe'] and value['outcome_uncertain']
    assert json.loads((machine.root / updater.STATE.lstrip('/') / 'journal.json').read_bytes())['phase'] == 'installing'
    assert len(list((machine.root / updater.CACHE.lstrip('/')).glob('*/*.deb'))) == 1
    first = len(machine.calls)
    again = install(machine).outcome()
    assert not again['success'] and again['restart_safe'] and 'AppStore' in again['reason']
    assert not any('--force-confold' in args for args in machine.calls[first:])


def test_changed_protected_file_keeps_uncertain_journal_even_with_configured_package(machine):
    machine.changed_protected = True
    value = install(machine).outcome()
    assert not value['success'] and value['outcome_uncertain'] and not value['restart_safe']


@pytest.mark.parametrize('command_name', ['quartermaster', 'rtl_fm', 'esptool.py'])
def test_application_capture_or_flash_owner_blocks_install(machine, command_name):
    machine.put('/proc/421/cmdline', ('python3\0-m\0' + command_name + '\0').encode())
    value = install(machine).outcome()
    assert not value['success'] and value['restart_safe']
    assert not any('--force-confold' in args for args in machine.calls)


def test_unrelated_gpsd_and_linked_hat_parent_do_not_block(machine):
    machine.put('/proc/421/cmdline', b'/usr/sbin/gpsd\0-n\0/dev/ttyAMA0\0')
    machine.put('/proc/422/cmdline', b'python3\0/usr/lib/raspyjack/hat.py\0')
    assert install(machine).outcome()['success']


def test_pending_cap_owner_blocks_install(machine):
    machine.put('/run/quartermaster/cap-runtime/receipt.json', b'{"phase":"failed"}', 0o600)
    value = install(machine).outcome()
    assert not value['success'] and not any('--force-confold' in args for args in machine.calls)


def test_unrecognized_earlier_record_blocks_install_and_reopens_the_unchanged_app(machine):
    path = machine.put(updater.STATE + '/journal.json', b'{"schema":1,"phase":"installing"}', 0o600)
    path.parent.chmod(0o700)
    value = install(machine).outcome()
    assert not value['success'] and value['outcome_uncertain'] and value['restart_safe']
    assert not any('--force-confold' in args for args in machine.calls)


def test_failure_after_intent_write_is_uncertain_and_never_installs(machine, monkeypatch):
    publish = updater.publish
    def interrupted(path, value):
        publish(path, value)
        raise updater.Refused('Interrupted after durable intent')
    monkeypatch.setattr(updater, 'publish', interrupted)
    value = install(machine).outcome()
    assert value['outcome_uncertain'] and not value['restart_safe']
    assert not any('--force-confold' in args for args in machine.calls)


def test_radio_worker_blocks_but_idle_radio_service_is_allowed(machine):
    machine.put('/proc/421/cmdline', b'/usr/bin/python3\0-I\0/usr/lib/quartermaster/radiod.py\0')
    machine.put('/proc/421/net/packet', b'sk RefCnt Type Proto Iface R Rmem User Inode\n')
    process = machine.root / 'proc/421'
    (process / 'fd').mkdir()
    (process / 'task/421').mkdir(parents=True)
    updater.active_users(machine.root)
    (process / 'task/422').mkdir()
    with pytest.raises(updater.Refused, match='client or worker'):
        updater.active_users(machine.root)


def test_radio_packet_socket_or_recovery_obligation_blocks(machine):
    machine.put('/proc/421/cmdline', b'/usr/bin/python3\0-I\0/usr/lib/quartermaster/radiod.py\0')
    machine.put('/proc/421/net/packet', b'header\n0000 3 3 0003 2 1 0 100 987\n')
    process = machine.root / 'proc/421'
    (process / 'fd').mkdir()
    (process / 'task/421').mkdir(parents=True)
    (process / 'fd/5').symlink_to('socket:[987]')
    with pytest.raises(updater.Refused, match='radio or USB'):
        updater.active_users(machine.root)
    (process / 'fd/5').unlink()
    machine.put('/run/quartermaster-radiod/state.json', b'[{"kind":"exclusive"}]')
    with pytest.raises(updater.Refused, match='recovery work'):
        updater.active_users(machine.root)


def test_reading_changes_atime_only_without_false_refusal(machine):
    path = machine.root / 'boot/firmware/config.txt'
    info = path.stat()
    os.utime(path, ns=(1, info.st_mtime_ns))
    assert updater.protected(machine.root)[str(path)] is not None


def private_radio(machine, owner=(65534, 65534), data=b'[]'):
    state = machine.put('/run/private/quartermaster-radiod/state.json', data)
    barrier = state.parent.parent
    barrier.chmod(0o700)
    for path in (state.parent, state):
        os.chown(path, *owner)
    public = machine.root / 'run/quartermaster-radiod'
    public.symlink_to('private/quartermaster-radiod')
    return public, barrier, state


@pytest.mark.parametrize('owner', [(65534, 65534), (61184, 61184), (65519, 65519)])
@pytest.mark.parametrize('data', [b'[]', b' [ ]\n'])
def test_updater_accepts_empty_preserved_systemd_radio_state(machine, owner, data):
    public, barrier, state = private_radio(machine, owner, data)
    before = (public.lstat(), barrier.stat(), state.stat(), state.read_bytes())
    updater.active_users(machine.root)
    after = (public.lstat(), barrier.stat(), state.stat(), state.read_bytes())
    for left, right in zip(before[:3], after[:3]):
        assert (left.st_ino, left.st_mode, left.st_uid, left.st_gid, left.st_mtime_ns, left.st_ctime_ns) == (
            right.st_ino, right.st_mode, right.st_uid, right.st_gid, right.st_mtime_ns, right.st_ctime_ns)
    assert before[3] == after[3]


@pytest.mark.parametrize('private', [False, True])
def test_radio_journal_accepts_exact_named_static_service_identity(machine, monkeypatch, private):
    owner = (992, 991)
    monkeypatch.setattr(updater.pwd, 'getpwnam', lambda name: SimpleNamespace(pw_uid=owner[0])
        if name == 'quartermaster-radio-helper' else pytest.fail(name))
    monkeypatch.setattr(updater.grp, 'getgrnam', lambda name: SimpleNamespace(gr_gid=owner[1])
        if name == 'quartermaster-radio-helper' else pytest.fail(name))
    if private:
        private_radio(machine, owner)
    else:
        state = machine.put('/run/quartermaster-radiod/state.json', b'[]')
        for path in (state.parent, state):
            os.chown(path, *owner)
    updater.journals(machine.root)


@pytest.mark.parametrize('layout', ['absent', 'root-direct', 'empty-private'])
def test_radio_journal_absence_and_legacy_root_layout(machine, layout):
    if layout == 'root-direct':
        machine.put('/run/quartermaster-radiod/state.json', b'[]')
    elif layout == 'empty-private':
        _, _, state = private_radio(machine)
        state.unlink()
    updater.journals(machine.root)


@pytest.mark.parametrize('public_layout', ['absent', 'direct'])
@pytest.mark.parametrize('data', [b'[]', b'[{"kind":"exclusive"}]'])
def test_orphan_private_radio_state_is_not_hidden_by_missing_or_direct_public_path(machine, public_layout, data):
    public, _, _ = private_radio(machine, data=data)
    public.unlink()
    if public_layout == 'direct':
        public.mkdir()
        (public / 'state.json').write_bytes(b'[]')
    with pytest.raises(updater.Refused, match='incomplete'):
        updater.journals(machine.root)


@pytest.mark.parametrize('data', [b'[{"kind":"exclusive"}]', b'{}', b'null', b'false', b'0', b'""', b'broken', b''])
def test_private_radio_state_must_still_be_an_empty_json_list(machine, data):
    private_radio(machine, data=data)
    with pytest.raises((updater.Refused, ValueError)):
        updater.journals(machine.root)


@pytest.mark.parametrize('change', ['absolute-link', 'other-link', 'link-owner', 'link-hardlink',
    'barrier-owner', 'barrier-mode', 'barrier-symlink', 'service-owner', 'service-mode', 'service-symlink',
    'state-owner', 'state-group', 'state-mode', 'state-hardlink', 'state-symlink', 'state-directory',
    'state-fifo', 'state-size', 'run-owner', 'run-mode', 'dangling'])
def test_private_radio_layout_rejects_redirection_unsafe_identity_and_special_files(machine, change):
    public, barrier, state = private_radio(machine)
    if change in ('absolute-link', 'other-link'):
        public.unlink()
        public.symlink_to(str(state.parent) if change == 'absolute-link' else '../elsewhere')
    elif change == 'link-owner':
        os.chown(public, 1000, 1000, follow_symlinks=False)
    elif change == 'link-hardlink':
        os.link(public, public.with_name('other-link'), follow_symlinks=False)
    elif change == 'barrier-owner':
        os.chown(barrier, 1000, 1000)
    elif change == 'barrier-mode':
        barrier.chmod(0o755)
    elif change in ('barrier-symlink', 'service-symlink'):
        path = barrier if change == 'barrier-symlink' else state.parent
        moved = path.with_name(path.name + '-moved')
        path.rename(moved)
        path.symlink_to(moved.name)
    elif change == 'service-owner':
        for path in (state.parent, state):
            os.chown(path, 1000, 1000)
    elif change == 'service-mode':
        state.parent.chmod(0o777)
    elif change in ('state-owner', 'state-group'):
        os.chown(state, 1000 if change == 'state-owner' else 65534, 1000 if change == 'state-group' else 65534)
    elif change == 'state-mode':
        state.chmod(0o666)
    elif change == 'state-hardlink':
        os.link(state, state.with_name('alias'))
    elif change in ('state-symlink', 'state-directory', 'state-fifo'):
        state.unlink()
        if change == 'state-symlink':
            state.symlink_to(machine.put('/elsewhere', b'[]'))
        elif change == 'state-directory':
            state.mkdir()
        else:
            os.mkfifo(state)
    elif change == 'state-size':
        state.write_bytes(b' ' * ((1 << 20) + 1))
    elif change == 'run-owner':
        os.chown(public.parent, 1000, 1000)
    elif change == 'run-mode':
        public.parent.chmod(0o777)
    else:
        state.unlink()
        state.parent.rmdir()
    with pytest.raises(updater.Refused):
        updater.journals(machine.root)


@pytest.mark.parametrize('owner', [(65534, 65534), (61184, 61184), (65519, 65519), (1000, 1000)])
def test_private_owner_allowance_does_not_apply_to_public_directory(machine, monkeypatch, owner):
    def absent(_):
        raise KeyError
    monkeypatch.setattr(updater.pwd, 'getpwnam', absent)
    state = machine.put('/run/quartermaster-radiod/state.json', b'[]')
    for path in (state.parent, state):
        os.chown(path, *owner)
    with pytest.raises(updater.Refused):
        updater.journals(machine.root)


@pytest.mark.parametrize('change', ['replace-state', 'rewrite-state', 'replace-service', 'replace-link', 'barrier-mode'])
def test_radio_journal_rejects_changes_during_read(machine, monkeypatch, change):
    public, barrier, state = private_radio(machine)
    read = updater.os.read
    changed = False
    def racing_read(fd, count):
        nonlocal changed
        data = read(fd, count)
        if not changed:
            changed = True
            if change == 'replace-state':
                newer = state.with_name('state.tmp')
                newer.write_bytes(b'[]')
                os.chown(newer, 65534, 65534)
                newer.replace(state)
            elif change == 'rewrite-state':
                state.write_bytes(b'[{"kind":"exclusive"}]')
            elif change == 'replace-service':
                state.parent.rename(state.parent.with_name('old-radio'))
                state.parent.mkdir()
                os.chown(state.parent, 65534, 65534)
            elif change == 'replace-link':
                public.unlink()
                public.symlink_to('private/quartermaster-radiod')
            else:
                barrier.chmod(0o755)
        return data
    monkeypatch.setattr(updater.os, 'read', racing_read)
    with pytest.raises(updater.Refused):
        updater.journals(machine.root)
    assert changed


def test_radio_state_open_is_nonblocking_if_replaced_with_fifo(machine, monkeypatch):
    _, _, state = private_radio(machine)
    original = updater.os.open
    def replace_before_open(name, flags, *args, **kwargs):
        if name == 'state.json':
            assert flags & os.O_NONBLOCK and flags & os.O_NOFOLLOW
            state.unlink()
            os.mkfifo(state)
        return original(name, flags, *args, **kwargs)
    monkeypatch.setattr(updater.os, 'open', replace_before_open)
    with pytest.raises(updater.Refused):
        updater.journals(machine.root)


def test_absent_radio_state_created_during_layout_check_is_not_missed(machine, monkeypatch):
    _, _, state = private_radio(machine)
    state.unlink()
    original = updater.os.stat
    saw_absence = False
    created = False
    def racing_stat(name, *args, **kwargs):
        nonlocal saw_absence, created
        if name == 'state.json' and not saw_absence:
            saw_absence = True
        elif name == 'quartermaster-radiod' and saw_absence and not created:
            created = True
            state.write_bytes(b'[{"kind":"exclusive"}]')
            os.chown(state, 65534, 65534)
        return original(name, *args, **kwargs)
    monkeypatch.setattr(updater.os, 'stat', racing_stat)
    with pytest.raises(updater.Refused, match='owns recovery work'):
        updater.journals(machine.root)
    assert created


def test_empty_private_journal_does_not_bypass_live_radio_worker(machine):
    private_radio(machine)
    machine.put('/proc/555/cmdline', b'/usr/bin/python3\0-I\0/usr/lib/quartermaster/radiod.py\0')
    machine.put('/proc/555/task/555/placeholder')
    machine.put('/proc/555/task/556/placeholder')
    with pytest.raises(updater.Refused, match='client or worker'):
        updater.active_users(machine.root)


def test_command_timeout_kills_group_before_return(tmp_path):
    pid_file = tmp_path / 'pid'
    code = 'import os,time,pathlib; pathlib.Path(' + repr(str(pid_file)) + ').write_text(str(os.getpid())); time.sleep(30)'
    with pytest.raises(updater.Refused, match='timed out'):
        updater.command([sys.executable, '-c', code], timeout=0.2)
    pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_command_output_is_bounded():
    with pytest.raises(updater.Refused, match='output limit'):
        updater.command([sys.executable, '-c', 'print("x"*100000)'], maximum=1000)


@pytest.mark.parametrize('state,threads,running', [
    ('Z', 1, False), ('X', 1, False), ('x', 1, False), ('Z', 2, True),
    ('R', 1, True), ('S', 1, True), ('D', 1, True), ('T', 1, True), ('t', 1, True)])
def test_process_group_distinguishes_exited_tasks_from_live_threads(tmp_path, monkeypatch, state, threads, running):
    process = tmp_path / '123'
    process.mkdir()
    # A command name may contain spaces and parentheses; fields begin after its final ') '.
    fields = [state, '1', '123', '123'] + ['0'] * 13 + [str(threads)]
    (process / 'stat').write_text('123 (command ) with spaces) ' + ' '.join(fields) + '\n')
    monkeypatch.setattr(updater.os, 'killpg', lambda *_: None)
    assert updater.group_running(123, proc=tmp_path) is running


@pytest.mark.parametrize('problem', ['absent-members', 'malformed', 'wrong-session', 'unreadable'])
def test_unverifiable_process_group_never_counts_as_finished(tmp_path, monkeypatch, problem):
    monkeypatch.setattr(updater.os, 'killpg', lambda *_: None)
    if problem != 'absent-members':
        process = tmp_path / '123'
        process.mkdir()
        fields = ['Z', '1', '123', '456' if problem == 'wrong-session' else '123'] + ['0'] * 13 + ['1']
        path = process / 'stat'
        path.write_text('broken' if problem == 'malformed' else '123 (fixture) ' + ' '.join(fields))
        if problem == 'unreadable':
            original = Path.read_bytes
            def refused(item):
                if item == path:
                    raise PermissionError('Fixture process is unreadable')
                return original(item)
            monkeypatch.setattr(Path, 'read_bytes', refused)
    with pytest.raises(updater.Refused, match='process'):
        updater.group_running(123, proc=tmp_path)


@pytest.mark.parametrize('mode,expected', [('zombie', ''), ('closed-pipe', 'left a child process'),
                                         ('open-pipe', 'timed out')])
def test_command_handles_orphan_lifecycle_without_reaping_other_children(tmp_path, mode, expected):
    # A separate subreaper keeps the orphan observable and reaps only this test's
    # known PID. It does not change pytest's child handling or depend on PID 1's
    # reaping schedule (which differs between CI runners and normal hosts).
    harness = r'''
import ctypes, importlib.util, json, os, pathlib, signal, sys, time
module_path, pid_path, mode = sys.argv[1:]
assert ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) == 0
spec = importlib.util.spec_from_file_location('isolated_update_install', module_path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
child = r"""
import os, pathlib, sys, time
path, mode = pathlib.Path(sys.argv[1]), sys.argv[2]
pid = os.fork()
if pid == 0:
    if mode == 'zombie':
        os._exit(0)
    if mode == 'closed-pipe':
        os.close(1)
        os.close(2)
    time.sleep(30)
    os._exit(0)
path.write_text(str(pid))
if mode == 'zombie':
    deadline = time.monotonic() + 2
    while pathlib.Path('/proc/%d/stat' % pid).read_bytes().rpartition(b') ')[2].split()[0] != b'Z':
        if time.monotonic() >= deadline:
            raise RuntimeError('Fixture did not become a zombie')
        time.sleep(0.005)
os._exit(0)
"""
error, result = '', None
try:
    try:
        result = module.command([sys.executable, '-c', child, pid_path, mode],
                                timeout=1 if mode == 'open-pipe' else 3)
    except module.Refused as exc:
        error = str(exc)
    pid = int(pathlib.Path(pid_path).read_text())
    state = pathlib.Path('/proc/%d/stat' % pid).read_bytes().rpartition(b') ')[2].split()[0].decode()
    waited, status = os.waitpid(pid, os.WNOHANG)
    assert waited == pid, 'command returned while its descendant could still run'
    print(json.dumps(dict(error=error, returncode=None if result is None else result[0],
                          state=state, reaped=True, killed=os.WIFSIGNALED(status) and
                          os.WTERMSIG(status) == signal.SIGKILL)))
finally:
    if pathlib.Path(pid_path).exists():
        pid = int(pathlib.Path(pid_path).read_text())
        try:
            waited, _ = os.waitpid(pid, os.WNOHANG)
            if not waited:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
        except ChildProcessError:
            pass
'''
    run = subprocess.run([sys.executable, '-c', harness, str(Path(updater.__file__).resolve()),
                          str(tmp_path / 'orphan.pid'), mode], capture_output=True, text=True, timeout=12)
    assert run.returncode == 0, run.stdout + run.stderr
    report = json.loads(run.stdout)
    assert report['reaped'] and report['state'] in ('Z', 'X', 'x')
    if expected:
        assert expected in report['error'] and report['killed'] and report['returncode'] is None
    else:
        assert report['error'] == '' and report['returncode'] == 0 and not report['killed']


def test_root_import_checks_package_initializers_and_cached_bytecode(machine):
    app = updater.ROOTS['cardputer']
    machine.put(app + '/quartermaster/online/__init__.py', b'')
    updater.trusted_release_tree(machine.root / app.lstrip('/'))
    cache = machine.put(app + '/quartermaster/online/__pycache__/update_release.cpython-313.pyc', b'cache')
    cache.chmod(0o666)
    with pytest.raises(updater.Refused, match='not trusted'):
        updater.trusted_release_tree(machine.root / app.lstrip('/'))


@pytest.fixture
def active_runtime(machine):
    from quartermaster.system import cap_runtime_state as public
    from tools import cap_runtime as runtime
    source = Path(__file__).parents[1]
    base = updater.ROOTS['cardputer'].lstrip('/')
    payload = {}
    for name in ('quartermaster/system/cap_runtime_state.py', 'tools/cap_runtime.py',
                 'tools/cap_runtime/cap-lora-runtime.dtbo'):
        key = base + '/' + name
        payload[key] = (source / name).read_bytes()
        machine.put(key, payload[key])
    boot = '00000000-1111-2222-3333-444444444444'
    machine.put('/proc/sys/kernel/random/boot_id', (boot + '\n').encode())
    receipt = dict(schema=1, tool=public.TOOL, boot_id=boot, phase='active', transaction='a' * 32,
        from_profile='scout', target_profile='lora', overlay_sha256=public.OVERLAY_SHA256,
        module_sha256=runtime.MODULE_SHA256, spidev_sha256=runtime.SPIDEV_SHA256, migration_receipt_sha256='b' * 64)
    marker = dict(schema=1, tool=public.TOOL, boot_id=boot, runtime_pending=False, hardware_verified=False,
        runtime_profile='lora', target_profile='lora', overlay_sha256=public.OVERLAY_SHA256)
    machine.put('/run/quartermaster/cap-runtime/receipt.json', updater.encoded(receipt), 0o600)
    machine.put('/run/quartermaster/cap-runtime/status.json', updater.encoded(marker))
    machine.put('/run/quartermaster/cap-runtime/lock', (public.TOOL + '\n').encode(), 0o600)
    return machine, payload, receipt, marker


def test_active_matching_runtime_contract_remains_eligible(active_runtime):
    machine, payload, _, _ = active_runtime
    for name in payload:
        if name.endswith('.py'):
            payload[name] = payload[name].replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
    before = {p: p.read_bytes() for p in (machine.root / 'run/quartermaster/cap-runtime').iterdir()}
    updater.runtime_compatibility(machine.root, 'cardputer', payload)
    assert all(p.read_bytes() == raw for p, raw in before.items())


@pytest.fixture
def remembered_cap(machine):
    from quartermaster.system import cap_preference_state as preference
    from quartermaster.system import cap_runtime_state as runtime
    source = Path(__file__).parents[1]
    base = updater.ROOTS['cardputer'].lstrip('/')
    payload = {}
    for name in (item.lstrip('/') for item in updater.PREFERENCE_ARTIFACTS):
        payload[base + '/' + name] = (source / name).read_bytes()
        machine.put(base + '/' + name, payload[base + '/' + name])
    value = dict(schema=1, tool=preference.TOOL, policy=1, transaction='a' * 32,
        phase='selected', target_profile='lora', selected_boot='00000000-1111-2222-3333-444444444444',
        migration_receipt_sha256='b' * 64, migration_transaction='c' * 32,
        baseline_sha256='d' * 64, original_sha256='e' * 64, overlay_sha256=runtime.OVERLAY_SHA256)
    path = machine.put(updater.CAP_PREFERENCE + '/preference.json', updater.encoded(value))
    machine.put(updater.CAP_PREFERENCE + '/lock', (preference.TOOL + '\n').encode(), 0o600)
    return machine, payload, value, path


def test_remembered_cap_survives_compatible_app_update(remembered_cap, monkeypatch):
    machine, payload, _, path = remembered_cap
    monkeypatch.setattr(updater, 'contents', lambda *args: payload)
    before = updater.protected(machine.root)
    assert str(path) in before
    value = install(machine).outcome()
    assert value['success'], value['reason']
    assert updater.protected(machine.root) == before


@pytest.mark.parametrize('change', ['pending', 'schema', 'policy', 'fields', 'target', 'boot',
                                  'contract', 'missing-helper', 'missing-lock', 'runtime-code', 'runtime-reader',
                                  'runtime-overlay', 'selector-code', 'overlay-record'])
def test_remembered_cap_mismatch_stops_before_install(remembered_cap, monkeypatch, change):
    machine, payload, record, path = remembered_cap
    if change == 'pending':
        record['phase'] = 'preparing'
    elif change == 'schema':
        record['schema'] = True
    elif change == 'policy':
        record['policy'] = 2
    elif change == 'fields':
        record['unknown'] = 1
    elif change == 'target':
        record['target_profile'] = 'unknown'
    elif change == 'boot':
        record['selected_boot'] = 'invalid'
    elif change == 'contract':
        payload[next(iter(payload))] += b'\n# a changed cap owner\n'
    elif change in ('runtime-code', 'runtime-reader', 'runtime-overlay', 'selector-code'):
        suffix = {'runtime-code': '/tools/cap_runtime.py', 'runtime-reader': '/quartermaster/system/cap_runtime_state.py',
                  'runtime-overlay': '/tools/cap_runtime/cap-lora-runtime.dtbo',
                  'selector-code': '/tools/cap_profile_switch.py'}[change]
        payload[updater.ROOTS['cardputer'].lstrip('/') + suffix] += b'changed'
    elif change == 'overlay-record':
        record['overlay_sha256'] = '0' * 64
    elif change == 'missing-helper':
        payload.pop(next(iter(payload)))
    elif change == 'missing-lock':
        (path.parent / 'lock').unlink()
    path.write_bytes(updater.encoded(record))
    monkeypatch.setattr(updater, 'contents', lambda *args: payload)
    before = path.read_bytes()
    value = install(machine).outcome()
    assert not value['success']
    assert not any('--force-confold' in args for args in machine.calls)
    assert path.read_bytes() == before


def test_durable_cap_mutation_during_install_prevents_restart(remembered_cap, monkeypatch):
    machine, payload, record, path = remembered_cap
    monkeypatch.setattr(updater, 'contents', lambda *args: payload)
    original = machine.run
    def changed(args, **kwargs):
        result = original(args, **kwargs)
        if '--force-confold' in args:
            path.write_bytes(updater.encoded(dict(record, target_profile='scout')))
        return result
    machine.run = changed
    value = install(machine).outcome()
    assert not value['success'] and value['outcome_uncertain'] and not value['restart_safe']


def test_remembered_cap_owner_cannot_overlap_package_update(remembered_cap, monkeypatch):
    machine, payload, _, path = remembered_cap
    monkeypatch.setattr(updater, 'contents', lambda *args: payload)
    with updater.lock(path.parent / 'lock', flock=True):
        value = install(machine).outcome()
    assert not value['success']
    assert not any('--force-confold' in args for args in machine.calls)


def test_abandoned_cap_preflight_without_intent_does_not_block_update(remembered_cap, monkeypatch):
    machine, payload, _, path = remembered_cap
    path.unlink()
    monkeypatch.setattr(updater, 'contents', lambda *args: payload)
    value = install(machine).outcome()
    assert value['success'], value['reason']


@pytest.mark.parametrize('artifact', updater.PREFERENCE_ARTIFACTS if sys.platform == 'linux' else [])
def test_every_remembered_owner_dependency_is_guarded_before_first_start(remembered_cap, artifact):
    machine, payload, _, path = remembered_cap
    assert not (machine.root / 'run/quartermaster/cap-runtime').exists()
    key = updater.ROOTS['cardputer'].lstrip('/') + artifact
    payload[key] += b'changed owner dependency'
    before = path.read_bytes()
    with pytest.raises(updater.Refused, match='remembered cap owner'):
        updater.preference_compatibility(machine.root, 'cardputer', payload)
    assert path.read_bytes() == before


@pytest.mark.parametrize('compatible', [True, False])
def test_installer_checks_active_runtime_contract_before_dpkg(active_runtime, monkeypatch, compatible):
    machine, payload, _, _ = active_runtime
    if not compatible:
        key = updater.ROOTS['cardputer'].lstrip('/') + '/tools/cap_runtime.py'
        payload[key] += b'\n# different owner\n'
    monkeypatch.setattr(updater, 'contents', lambda *args: payload)
    before = {p: p.read_bytes() for p in (machine.root / 'run/quartermaster/cap-runtime').iterdir()}
    value = install(machine).outcome()
    assert value['success'] is compatible, value['reason']
    assert any('--force-confold' in args for args in machine.calls) is compatible
    assert all(p.read_bytes() == raw for p, raw in before.items())


@pytest.mark.parametrize('change', ['public-code', 'private-code', 'dtbo', 'missing', 'schema', 'fields', 'module', 'marker'])
def test_active_runtime_contract_mismatch_refuses_without_owner_mutation(active_runtime, change):
    machine, payload, receipt, marker = active_runtime
    names = list(payload)
    if change == 'public-code':
        payload[names[0]] += b'\n# changed owner implementation\n'
    elif change == 'private-code':
        payload[names[1]] += b'\n# changed owner implementation\n'
    elif change == 'dtbo':
        payload[names[2]] += b'changed'
    elif change == 'missing':
        del payload[names[1]]
    elif change == 'schema':
        receipt['schema'] = 2
    elif change == 'fields':
        receipt['new_contract'] = True
    elif change == 'module':
        receipt['module_sha256'] = '0' * 64
    else:
        marker['target_profile'] = 'scout'
    machine.put('/run/quartermaster/cap-runtime/receipt.json', updater.encoded(receipt), 0o600)
    machine.put('/run/quartermaster/cap-runtime/status.json', updater.encoded(marker))
    before = {p: p.read_bytes() for p in (machine.root / 'run/quartermaster/cap-runtime').iterdir()}
    with pytest.raises(updater.Refused, match='runtime cap owner'):
        updater.runtime_compatibility(machine.root, 'cardputer', payload)
    assert all(p.read_bytes() == raw for p, raw in before.items())


@pytest.mark.parametrize('valid', [True, False])
def test_network_worker_has_fixed_deadline_and_download_is_reverified(machine, valid):
    stage = machine.root / 'var/cache/download'
    stage.mkdir(mode=0o700)
    blob = b'fixture package'
    def worker(args, **kwargs):
        assert args[:4] == ['/usr/bin/python3', '-I', '-B', '-c']
        assert args[4] == updater.DOWNLOAD_WORKER
        assert args[5:7] == ['cardputer', '1.1.0']
        assert kwargs == {'timeout': 230, 'maximum': 16384}
        Path(args[-1]).write_bytes(blob)
        Path(args[-1]).chmod(0o600)
        return 0, json.dumps(dict(platform='cardputer', version='1.1.0', package='quartermaster',
            filename='quartermaster_1.1.0_all.deb', sha256=hashlib.sha256(blob).hexdigest() if valid else '0' * 64,
            size=len(blob))).encode()
    if valid:
        assert updater.download_offer('cardputer', '1.1.0', stage, machine.release, worker)['size'] == len(blob)
    else:
        with pytest.raises(updater.Refused, match='changed after verification'):
            updater.download_offer('cardputer', '1.1.0', stage, machine.release, worker)


@pytest.mark.parametrize('local', [b'st7735-128\n', b'st7789-240\n'])
def test_pi_display_keeps_unchanged_default_or_locally_modified_selection(machine, local):
    machine.put('/etc/quartermaster/display', local)
    def query(args):
        assert args[-1] == 'quartermaster-pi'
        return 0, (' /etc/quartermaster/display ' + hashlib.md5(b'st7735-128\n').hexdigest() + '\n').encode()
    updater.display_preflight(machine.root, 'pi', {'etc/quartermaster/display': b'st7735-128\n'}, query)


def test_pi_new_default_cannot_replace_unmodified_current_display(machine):
    local = b'st7735-128\n'
    machine.put('/etc/quartermaster/display', local)
    def query(args):
        return 0, (' /etc/quartermaster/display ' + hashlib.md5(local).hexdigest() + '\n').encode()
    with pytest.raises(updater.Refused, match='changes the default display'):
        updater.display_preflight(machine.root, 'pi', {'etc/quartermaster/display': b'st7789-240\n'}, query)


def test_real_dpkg_uses_existing_frontend_lock_without_touching_system_database(tmp_path):
    package = tmp_path / 'package'
    (package / 'DEBIAN').mkdir(parents=True)
    (package / 'DEBIAN/control').write_text('Package: qm-lock-fixture\nVersion: 1.0.0\nArchitecture: all\n'
        'Maintainer: Test <test@example.invalid>\nDescription: isolated empty test package\n')
    archive = tmp_path / 'sample.deb'
    assert updater.command(['/usr/bin/dpkg-deb', '--root-owner-group', '--build', str(package), str(archive)])[0] == 0
    root = tmp_path / 'root'
    db = root / 'var/lib/dpkg'
    db.mkdir(parents=True)
    (db / 'status').write_text('')
    (root / 'var/log').mkdir()
    import fcntl
    with (db / 'lock-frontend').open('w+') as held:
        fcntl.lockf(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code, output = updater.command(['/usr/bin/dpkg', '--root=' + str(root), '--log=' + str(root / 'var/log/dpkg.log'),
            '--force-not-root', '--install', str(archive)], frontend_locked=True)
    assert code == 0, output.decode()
    assert 'Status: install ok installed' in (db / 'status').read_text()


def test_update_is_possible_again_after_the_package_manager_repairs_an_interrupted_one(machine):
    machine.fail_install = True
    assert not install(machine).outcome()['success']
    machine.fail_install, machine.state = False, 'install ok installed'
    value = install(machine).outcome()
    assert value['success'], value['reason']


@pytest.fixture
def interrupted(machine, monkeypatch):
    """A DIY Pi whose power failed while dpkg was installing the verified package."""
    machine.platform = 'pi'
    for name in ('quartermaster/__init__.py', 'quartermaster/__main__.py', 'quartermaster/online/update_release.py'):
        machine.put(updater.ROOTS['pi'] + '/' + name)
    machine.put('/etc/quartermaster/display', b'st7789-240\n')
    monkeypatch.setattr(updater, 'contents', lambda *args: {'etc/quartermaster/display': b'st7789-240\n'})
    offer = machine.release.fetch
    machine.release.fetch = lambda *args: dict(offer(*args), sha256=hashlib.sha256(b'fixture').hexdigest())
    machine.fail_install = True
    assert not install(machine).outcome()['success']
    next((machine.root / updater.CACHE.lstrip('/')).glob('*/*.deb')).chmod(0o600)  # As the real download worker creates it.
    machine.fail_install = False
    machine.calls.clear()
    machine.marker = machine.root / updater.STATE.lstrip('/') / 'resume'
    machine.journal = machine.marker.with_name('journal.json')
    assert machine.marker.exists()
    return machine


def installs(machine):
    return sum('--force-confold' in args for args in machine.calls)


def test_next_start_finishes_only_the_retained_verified_package(interrupted):
    run = interrupted.run
    def repaired(args, **kwargs):
        result = run(args, **kwargs)
        if '--force-confold' in args:
            interrupted.state = 'install ok installed'
        return result
    before = updater.protected(interrupted.root)
    # dpkg's backup link on a half-replaced helper must not prevent the repair.
    os.link(interrupted.root / updater.HELPER.lstrip('/'), interrupted.root / (updater.HELPER.lstrip('/') + '.dpkg-tmp'))
    assert '1.1.0 is complete' in updater.resume(interrupted.root, repaired)
    assert installs(interrupted) == 1 and updater.protected(interrupted.root) == before
    assert json.loads(interrupted.journal.read_bytes())['phase'] == 'completed' and not interrupted.marker.exists()
    assert not list((interrupted.root / updater.CACHE.lstrip('/')).iterdir())


def test_resume_only_records_a_package_that_already_finished(interrupted):
    interrupted.version, interrupted.state = '1.1.0', 'install ok installed'
    updater.resume(interrupted.root, interrupted.run)
    assert installs(interrupted) == 0 and not interrupted.marker.exists()


def test_resume_refuses_changed_bytes_and_a_running_app(interrupted):
    archive = next((interrupted.root / updater.CACHE.lstrip('/')).glob('*/*.deb'))
    archive.write_bytes(b'altered')
    with pytest.raises(updater.Refused, match='changed'):
        updater.resume(interrupted.root, interrupted.run)
    interrupted.put('/proc/421/cmdline', b'python3\0-m\0quartermaster\0')
    with pytest.raises(updater.Refused, match='still active'):
        updater.resume(interrupted.root, interrupted.run)
    assert installs(interrupted) == 0


def test_resume_gives_up_after_three_failed_starts(interrupted):
    interrupted.fail_install = True
    for _ in range(3):
        assert 'Restart the Pi' in install(interrupted).outcome()['reason']
        with pytest.raises(updater.Refused):
            updater.resume(interrupted.root, interrupted.run)
    assert installs(interrupted) == 3 and not interrupted.marker.exists()
    value = install(interrupted).outcome()
    assert not value['success'] and 'by hand' in value['reason'] and 'Restart' not in value['reason']


@pytest.mark.parametrize('version,state', [('1.2.0', 'install ok installed'), ('1.2.0', 'install ok half-configured'),
                                           ('1.2.0', 'hold ok installed'), ('0.9.0', 'install ok installed')])
def test_resume_never_replaces_a_version_installed_by_hand_since(interrupted, version, state):
    interrupted.version, interrupted.state = version, state
    assert 'Nothing was changed' in updater.resume(interrupted.root, interrupted.run)
    assert installs(interrupted) == 0 and interrupted.version == version and not interrupted.marker.exists()


def test_a_new_marker_never_replays_an_older_journal(interrupted, monkeypatch):
    # The package was repaired by hand, then power failed between the next update's marker and its journal.
    interrupted.version, interrupted.state = '1.0.0', 'install ok installed'
    older, publish = interrupted.journal.read_bytes(), updater.publish
    def cut(path, value):
        if path.name == 'journal.json':
            raise updater.Refused('Synthetic power cut')
        publish(path, value)
    monkeypatch.setattr(updater, 'publish', cut)
    assert not install(interrupted).outcome()['success']
    monkeypatch.setattr(updater, 'publish', publish)
    assert interrupted.marker.exists() and interrupted.journal.read_bytes() == older
    assert 'No unfinished' in updater.resume(interrupted.root, interrupted.run)
    assert installs(interrupted) == 0 and not interrupted.marker.exists()


def test_every_installation_refuses_a_downgrade(interrupted):
    interrupted.version = '1.0.0'
    updater_run = interrupted.run
    def repaired(args, **kwargs):
        result = updater_run(args, **kwargs)
        if '--force-confold' in args:
            interrupted.state = 'install ok installed'
        return result
    updater.resume(interrupted.root, repaired)
    assert all('--refuse-downgrade' in args for args in interrupted.calls if '--force-confold' in args)
    assert installs(interrupted) == 1


def test_the_helper_replaces_the_callers_umask_and_limits(monkeypatch):
    limits, before = {}, os.umask(0o077)
    try:
        monkeypatch.setattr(updater.resource, 'setrlimit', lambda name, value: limits.update({name: value}))
        updater.own_limits()
        assert os.umask(0o022) == 0o022
    finally:
        os.umask(before)
    assert limits[updater.resource.RLIMIT_FSIZE] == (updater.resource.RLIM_INFINITY,) * 2


def test_slow_installation_is_not_failed_by_the_preparation_budget(machine, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(updater.time, 'monotonic', lambda: clock[0])
    run = machine.run
    def slow(args, **kwargs):
        if '--force-confold' in args:
            assert kwargs['timeout'] == updater.INSTALL_SECONDS
            clock[0] += 350
        return run(args, **kwargs)
    machine.run = slow
    runner = install(machine)
    clock[0] += 280
    value = runner.outcome()
    assert value['success'], value['reason']
