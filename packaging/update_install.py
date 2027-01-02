"""Fixed installed-package updater; invoked only after the app has closed.

No arbitrary URL, package path, command, boot setting or route is accepted.
An interrupted installation stays journaled. The next system start may finish only
that same verified package, a few times at most, before the app opens.
"""
from contextlib import contextmanager, ExitStack
import argparse
import ast
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import pwd
import re
import resource
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

ROOTS = {'cardputer': '/usr/share/APPLaunch/apps/quartermaster', 'pi': '/usr/lib/quartermaster/app'}
HELPER = '/usr/lib/quartermaster/update_install.py'
STATE = '/var/lib/quartermaster-app-update'
CACHE = '/var/cache/quartermaster-update'
AUTHORIZATION = '/etc/sudoers.d/quartermaster-updates'
PACKAGES = {'cardputer': 'quartermaster', 'pi': 'quartermaster-pi'}
RESUME_UNIT = 'quartermaster-update-resume.service'
RESUME_ATTEMPTS = 3
# Stopping dpkg part way does more harm than waiting for a slow card or CPU.
INSTALL_SECONDS = 360
CAP_PREFERENCE = '/var/lib/quartermaster/cap-preference'
PREFERENCE_TOOL = 'quartermaster-cap-preference-v1'
PREFERENCE_ARTIFACTS = ('/quartermaster/system/cap_preference_state.py', '/tools/cap_preference.py',
    '/quartermaster/system/cap_runtime_state.py', '/tools/cap_runtime.py',
    '/tools/cap_runtime/cap-lora-runtime.dtbo', '/tools/cap_profile_switch.py',
    '/tools/cap_profile_plan.py', '/tools/scout_gpio_setup.py', '/tools/scout_companion_migrate.py',
    '/tools/scout_gpio_trial.py', '/tools/scout_gpio_trial/manifest.json',
    '/tools/scout_gpio_trial/scout-header-reserve.dtbo', '/quartermaster/nodes/scout_companion_profile.py')
PI_AUTHORIZATION = (b'# The accounts that run the DIY app may install only a verified stable Pi app update.\n'
    b'# The fixed helper independently validates the version, release, package and host state.\n'
    b'_quartermaster, %quartermaster-radio ALL=(root) NOPASSWD: /usr/bin/python3 ^-I -B /usr/lib/quartermaster/update_install[.]py '
    b'--platform pi --version [0-9]+[.][0-9]+[.][0-9]+$\n')
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
       'DEBIAN_FRONTEND': 'noninteractive'}
DEPENDENCY = re.compile(r'([a-z0-9][a-z0-9+.-]*)(?::(any|native|[a-z0-9-]+))?(?:\s*\((<<|<=|=|>=|>>)\s*([^\s()]+)\))?')
CAPTURES = {'tcpdump', 'dumpcap', 'tshark', 'rtl_adsb', 'rtl_fm', 'rtl_sdr', 'hackrf_transfer',
            'sync2w-worker', 'esptool', 'esptool.py', 'dfu-util', 'receive-demod', 'gpspipe'}
DOWNLOAD_WORKER = '''import json,os,sys
roots={'cardputer':'/usr/share/APPLaunch/apps/quartermaster','pi':'/usr/lib/quartermaster/app'}
platform,target,path=sys.argv[1:]
sys.path.insert(0,roots[platform])
from quartermaster.online import update_release as release
offer=release.fetch(platform,target)
fd=os.open(path,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'w+b') as output:
    release.download(offer,output)
    output.flush()
    os.fsync(output.fileno())
print(json.dumps(offer,sort_keys=True))
'''


class Refused(RuntimeError):
    pass


def require(value, reason):
    if not value:
        raise Refused(reason)


def unique(pairs):
    value = {}
    for key, item in pairs:
        require(key not in value, 'Duplicate owner record fields need review.')
        value[key] = item
    return value


def encoded(value):
    return (json.dumps(value, sort_keys=True, indent=2) + '\n').encode()


def secure(path, *, directory=False, owner=0, root=Path('/')):
    path = Path(path)
    require(path.is_absolute() and '..' not in path.parts and path.is_relative_to(root), 'An updater path is outside its fixed layout.')
    for item in (path, *path.parents):
        info = item.lstat()
        require(info.st_uid == owner and not info.st_mode & 0o022 and not stat.S_ISLNK(info.st_mode),
                'An installed updater path is not trusted.')
        require(stat.S_ISDIR(info.st_mode) if item != path or directory else
                stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'An updater path has an unexpected type.')
        if item == root:
            break
    return info


def read(path, *, maximum=1 << 20, owner=0):
    secure(path, owner=owner)
    return read_stable(path, maximum=maximum)


def trusted_release_tree(root):
    """Root imports execute both package initializers and may read bytecode."""
    for relative in ('quartermaster/__init__.py', 'quartermaster/online/__init__.py',
                     'quartermaster/online/update_release.py'):
        path = root / relative
        secure(path)
        cache = path.parent / '__pycache__'
        if os.path.lexists(cache):
            secure(cache, directory=True)
            for bytecode in cache.glob(path.stem + '.*.pyc'):
                secure(bytecode)


def read_stable(path, *, maximum=1 << 20):
    """Ordinary files; access time is deliberately not part of their identity."""
    path = Path(path)
    for parent in (path, *path.parents):
        require(not parent.is_symlink(), 'A protected file path is redirected.')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        before = os.fstat(fd)
        require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size <= maximum,
                'A protected file has an unsupported size or type.')
        data = bytearray()
        while len(data) <= maximum:
            chunk = os.read(fd, maximum + 1 - len(data))
            if not chunk:
                break
            data.extend(chunk)
        identity = lambda x: (x.st_dev, x.st_ino, x.st_mode, x.st_uid, x.st_gid, x.st_nlink,
                              x.st_size, x.st_mtime_ns, x.st_ctime_ns)
        require(len(data) <= maximum and identity(before) == identity(os.fstat(fd)) == identity(Path(path).lstat()),
                'An owner record changed during inspection.')
        return bytes(data)
    finally:
        os.close(fd)


def sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def mkdir(path):
    path = Path(path)
    secure(path.parent, directory=True)
    try:
        path.mkdir(mode=0o700)
        sync(path.parent)
    except FileExistsError:
        pass
    secure(path, directory=True)
    require(stat.S_IMODE(path.stat().st_mode) == 0o700, 'Updater state permissions need review.')


def publish(path, value):
    path = Path(path)
    secure(path.parent, directory=True)
    if os.path.lexists(path):
        secure(path)
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, 'wb') as output:
            output.write(encoded(value))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
        sync(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def lock(path, *, create=False, flock=False):
    path = Path(path)
    secure(path.parent, directory=True)
    if not create or os.path.lexists(path):
        secure(path)
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | (os.O_CREAT if create else 0), 0o600)
    try:
        try:
            (fcntl.flock if flock else fcntl.lockf)(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused('Another package or update operation is running.') from exc
        yield
    finally:
        os.close(fd)


def group_running(group, *, proc=Path('/proc')):
    """A reaped leader may leave only zombies awaiting their separate parent.

    killpg(..., 0) reports those exited processes too. Inspect their group and
    session without adopting or reaping unrelated children. A zombie leader
    with other threads is still live; uncertain inspection must not claim that
    package activity has finished.
    """
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    seen = False
    try:
        for path in proc.iterdir():
            if not path.name.isdecimal():
                continue
            try:
                data = (path / 'stat').read_bytes()
            except (FileNotFoundError, ProcessLookupError):
                continue
            prefix, separator, tail = data.rpartition(b') ')
            fields = tail.split()
            require(separator and prefix.startswith(path.name.encode() + b' (') and len(fields) >= 18,
                    'A package process could not be inspected; its result needs review.')
            if int(fields[2]) != group:  # /proc/PID/stat fields 5 (pgrp), 6 (session)
                continue
            require(int(fields[3]) == group,
                    'A package process group changed identity; its result needs review.')
            threads = int(fields[17])  # field 20 (num_threads)
            require(threads >= 1, 'A package process could not be inspected; its result needs review.')
            seen = True
            if fields[0] not in (b'Z', b'X', b'x') or threads != 1:
                return True
    except (OSError, ValueError, IndexError) as exc:
        raise Refused('A package process could not be inspected; its result needs review.') from exc
    if seen:
        return False  # All observed members have exited, with no surviving threads.
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False  # The group disappeared during inspection.
    raise Refused('A package process group could not be verified; its result needs review.')


def command(args, *, timeout=20, maximum=4 << 20, output=None, frontend_locked=False):
    """Own a bounded process group until its output is closed and leader reaped."""
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, env=dict(ENV, **({'DPKG_FRONTEND_LOCKED': '1'} if frontend_locked else {})),
        close_fds=True, start_new_session=True)
    poller = selectors.DefaultSelector()
    poller.register(process.stdout, selectors.EVENT_READ)
    deadline, size, finished = time.monotonic() + timeout, 0, False
    collected = bytearray()
    try:
        while poller.get_map():
            require(time.monotonic() < deadline, 'A package command timed out; its result needs review.')
            for key, _ in poller.select(min(0.2, max(0, deadline - time.monotonic()))):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    poller.unregister(key.fileobj)
                    continue
                size += len(chunk)
                require(size <= maximum, 'A package command exceeded its output limit.')
                if output is None:
                    collected.extend(chunk)
                else:
                    output.write(chunk)
        process.wait(timeout=max(0.01, deadline - time.monotonic()))
        # An exited orphan can remain visible until its parent/init reaps it.
        # Live descendants must still be stopped before the wrapper resumes.
        require(not group_running(process.pid),
                'A package command left a child process; its result needs review.')
        finished = True
        return process.returncode, bytes(collected)
    finally:
        poller.close()
        process.stdout.close()
        if not finished:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait(timeout=3)
        if not finished:
            cleanup_deadline = time.monotonic() + 3
            while group_running(process.pid):
                require(time.monotonic() < cleanup_deadline,
                        'A package child process did not stop; its result needs review.')
                time.sleep(0.02)


def packages(run=command):
    code, data = run(['/usr/bin/dpkg-query', '-W', '-f=${Package}\t${Version}\t${Architecture}\t${Status}\t${Provides}\n'])
    require(code == 0, 'The installed package database could not be read.')
    rows = {}
    for line in data.decode().splitlines():
        fields = line.split('\t')
        require(len(fields) == 5 and re.fullmatch(r'[a-z0-9][a-z0-9+.-]*', fields[0]),
                'The installed package database contains an unsupported entry.')
        rows.setdefault(fields[0], []).append(tuple(fields[1:]))
    return rows


def installed(rows, name):
    return [row for row in rows.get(name, []) if row[2] in ('install ok installed', 'hold ok installed')]


def compare(left, operation, right, run=command):
    code, _ = run(['/usr/bin/dpkg', '--compare-versions', left, operation, right])
    require(code in (0, 1), 'Package versions cannot be compared safely.')
    return code == 0


def dependency_groups(text):
    if not text:
        return []
    groups = []
    for group in text.split(','):
        alternatives = []
        for part in group.split('|'):
            match = DEPENDENCY.fullmatch(part.strip())
            require(match is not None, 'This release uses dependency syntax that needs a manual package update.')
            alternatives.append(match.groups())
        groups.append(alternatives)
    return groups


def satisfies(term, rows, architecture, run=command):
    name, qualifier, operation, requested = term
    require(qualifier in (None, 'any', 'native', architecture), 'A foreign dependency architecture needs review.')
    available = [(row[0], row[1]) for row in installed(rows, name)]
    for records in rows.values():
        for version, arch, status, provides in records:
            if status not in ('install ok installed', 'hold ok installed'):
                continue
            for group in dependency_groups(provides):
                require(len(group) == 1, 'Installed virtual package metadata needs review.')
                provided, _, relation, provided_version = group[0]
                if provided == name and relation in (None, '='):
                    available.append((provided_version, arch))
    return any(arch in ('all', architecture) and (operation is None or version is not None
               and compare(version, operation, requested, run)) for version, arch in available)


def dependencies(fields, rows, architecture, package, run=command):
    for field in ('Pre-Depends', 'Depends'):
        for alternatives in dependency_groups(fields.get(field, '')):
            choices = ' or '.join(name + (':' + qualifier if qualifier else '') +
                (' (' + operation + ' ' + requested + ')' if operation else '')
                for name, qualifier, operation, requested in alternatives)[:120]
            require(any(satisfies(term, rows, architecture, run) for term in alternatives),
                    'Required dependency missing or too old: ' + choices + '. Install it through the system package manager first.')
    without_self = {name: value for name, value in rows.items() if name != package}
    for field in ('Conflicts', 'Breaks'):
        for alternatives in dependency_groups(fields.get(field, '')):
            require(not any(satisfies(term, without_self, architecture, run) for term in alternatives),
                    'This release conflicts with an installed package; use the system package manager.')


def metadata(path, platform, target, release, run=command):
    package, _, _ = release.identity(platform, target)
    code, raw = run(['/usr/bin/dpkg-deb', '--field', str(path)])
    require(code == 0 and len(raw) <= 65536, 'The downloaded file is not a valid Debian package.')
    fields, key = {}, None
    for line in raw.decode().splitlines():
        if line.startswith((' ', '\t')):
            require(key is not None, 'Package metadata is malformed.')
            fields[key] += ' ' + line.strip()
        elif line:
            key, sep, value = line.partition(':')
            require(sep and key not in fields, 'Package metadata is malformed.')
            fields[key] = value.strip()
    require(fields.get('Package') == package and fields.get('Version') == target and fields.get('Architecture') == 'all',
            'The downloaded package identity does not match the selected platform release.')
    size = fields.get('Installed-Size', '')
    require(size.isdecimal() and 0 < int(size) <= 512 * 1024, 'The installed package size is outside the updater limit.')
    return fields


def download_offer(platform, target, stage, release, run=command):
    """DNS, TLS and transfer all live in one bounded, reaped root child."""
    package, _, filename = release.identity(platform, target)
    destination = stage / filename
    code, raw = run(['/usr/bin/python3', '-I', '-B', '-c', DOWNLOAD_WORKER,
                    platform, target, str(destination)], timeout=230, maximum=16384)
    require(code == 0, 'The authoritative release download failed or timed out. No installation was started.')
    offer = json.loads(raw, object_pairs_hook=unique)
    require(type(offer) is dict and offer.get('platform') == platform and offer.get('version') == target
            and offer.get('package') == package and offer.get('filename') == filename
            and re.fullmatch('[0-9a-f]{64}', offer.get('sha256', ''))
            and type(offer.get('size')) is int and 0 < offer['size'] <= 256 << 20,
            'The downloaded release result is invalid.')
    secure(destination)
    digest = hashlib.sha256()
    total = 0
    with destination.open('rb') as stream:
        while chunk := stream.read(65536):
            total += len(chunk)
            require(total <= offer['size'], 'The downloaded package size changed.')
            digest.update(chunk)
    require(total == offer['size'] and digest.hexdigest() == offer['sha256'],
            'The downloaded package changed after verification.')
    return offer


def payload_allowed(name, platform):
    root = ROOTS[platform].lstrip('/')
    prefixes = (root + '/', 'usr/share/doc/' + ('quartermaster-pi' if platform == 'pi' else 'quartermaster') + '/')
    files = {'usr/lib/quartermaster/radiod.py', 'usr/lib/quartermaster/update_install.py',
             'usr/lib/systemd/system/quartermaster-radio.service',
             'usr/lib/systemd/system/quartermaster-radio.socket', 'usr/lib/udev/rules.d/70-quartermaster.rules'}
    if platform == 'cardputer':
        files |= {'usr/share/APPLaunch/bin/quartermaster', 'usr/share/APPLaunch/share/images/quartermaster.png',
                  'usr/share/APPLaunch/applications/quartermaster.desktop', 'usr/lib/tmpfiles.d/quartermaster.conf'}
    else:
        files |= {'usr/bin/quartermaster', 'etc/quartermaster/display', 'usr/lib/systemd/system/quartermaster@.service',
                  'usr/lib/systemd/system/' + RESUME_UNIT, AUTHORIZATION.lstrip('/')}
    return name in files or any(name.startswith(prefix) for prefix in prefixes), files, prefixes


def archive_members(stream, platform, *, control=False):
    seen, selected = set(), {}
    with tarfile.open(fileobj=stream, mode='r:') as archive:
        for member in archive:
            name = member.name.removeprefix('./').rstrip('/')
            if name in ('', '.') and member.isdir():
                continue
            path = PurePosixPath(name)
            require(not path.is_absolute() and '..' not in path.parts and name not in seen,
                    'The package archive contains an unexpected path.')
            seen.add(name)
            require(member.uid == member.gid == 0 and not member.mode & 0o6022
                    and (member.isdir() or member.isfile()), 'The package contains unsupported ownership, links or permissions.')
            if control:
                require(name in ('control', 'postinst', 'prerm', 'conffiles', 'md5sums') and member.isfile(),
                        'The release adds an unreviewed package installation hook.')
            else:
                allowed, files, prefixes = payload_allowed(name, platform)
                parent = member.isdir() and any(value.startswith(name + '/') for value in (*files, *prefixes))
                require(allowed or parent, 'The package would write outside its platform application layout.')
            critical = {ROOTS['cardputer'].lstrip('/') + suffix for suffix in (*PREFERENCE_ARTIFACTS,
                '/quartermaster/system/cap_runtime_state.py', '/tools/cap_runtime.py',
                '/quartermaster/system/cap_preference_state.py', '/tools/cap_preference.py',
                '/tools/cap_runtime/cap-lora-runtime.dtbo')}
            if name in critical:
                require(member.isfile() and member.size <= 256 << 10, 'The runtime cap owner artifact is unsupported.')
                selected[name] = archive.extractfile(member).read((256 << 10) + 1)
            elif name in ('conffiles', 'etc/quartermaster/display', AUTHORIZATION.lstrip('/')):
                require(member.isfile() and member.size <= 4096, 'Display configuration metadata is unsupported.')
                selected[name] = archive.extractfile(member).read(4097)
                if name == AUTHORIZATION.lstrip('/'):
                    require(platform == 'pi' and member.mode == 0o440 and selected[name] == PI_AUTHORIZATION,
                            'The package updater authorization differs from its reviewed fixed command.')
    required = {'control', 'postinst', 'prerm'} if control else {
        ROOTS[platform].lstrip('/') + '/quartermaster/__init__.py',
        ROOTS[platform].lstrip('/') + '/quartermaster/__main__.py', 'usr/lib/quartermaster/update_install.py'}
    require(required <= seen, 'The platform package is missing required application files.')
    return selected


def contents(path, platform, folder, size, run=command):
    selected = {}
    for control in (True, False):
        with tempfile.TemporaryFile(dir=folder) as output:
            code, _ = run(['/usr/bin/dpkg-deb', '--ctrl-tarfile' if control else '--fsys-tarfile', str(path)],
                          timeout=30, maximum=1 << 20 if control else min(600 << 20, size * 1024 * 2 + (1 << 20)), output=output)
            require(code == 0, 'The package archive could not be inspected.')
            output.seek(0)
            selected.update(archive_members(output, platform, control=control))
    if platform == 'pi':
        require(selected.get('conffiles', b'').splitlines() ==
                [b'/etc/quartermaster/display', AUTHORIZATION.encode()]
                and selected.get('etc/quartermaster/display', b'').strip() in (b'st7735-128', b'st7789-240'),
                'The Pi display profile is not preserved as a package configuration file.')
        require(selected.get(AUTHORIZATION.lstrip('/')) == PI_AUTHORIZATION,
                'The Pi package is missing its reviewed updater authorization.')
    else:
        require(not selected.get('conffiles', b'').strip(), 'The Cardputer package adds unsupported configuration ownership.')
    return selected


def display_preflight(root, platform, payload, run=command):
    if platform != 'pi':
        return
    path = root / 'etc/quartermaster/display'
    current = read_stable(path)
    candidate = payload['etc/quartermaster/display']
    if current == candidate:
        return
    code, raw = run(['/usr/bin/dpkg-query', '-W', '-f=${Conffiles}\n', 'quartermaster-pi'])
    require(code == 0, 'The installed Pi display configuration ownership is unavailable.')
    records = [row.split() for row in raw.decode().splitlines() if row.split()]
    matches = [row for row in records if row[0] == '/etc/quartermaster/display']
    require(len(matches) == 1 and len(matches[0]) == 2 and re.fullmatch('[0-9a-f]{32}', matches[0][1]),
            'The installed Pi display configuration metadata needs review.')
    # dpkg preserves a locally modified conffile with --force-confold. An
    # unmodified old default would instead be replaced automatically; refuse
    # that change before installation so the selected display stays intact.
    require(hashlib.md5(current).hexdigest() != matches[0][1],
            'This release changes the default display profile. Use a manual package update to review that change.')


def _literal_contract(source, names):
    values = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in names:
                require(name not in values, 'The current runtime cap contract is not recognized.')
                values[name] = ast.literal_eval(node.value)
    require(set(values) == set(names), 'The current runtime cap contract is not recognized.')
    return values


def runtime_compatibility(root, platform, payload):
    """An active runtime owner cannot be migrated implicitly by an app update."""
    receipt_path = root / 'run/quartermaster/cap-runtime/receipt.json'
    marker_path = root / 'run/quartermaster/cap-runtime/status.json'
    if not os.path.lexists(receipt_path) and not os.path.lexists(marker_path):
        return
    reason = 'This update changes the active runtime cap owner. A separate reviewed migration is required before installing it.'
    require(platform == 'cardputer' and os.path.lexists(receipt_path) and os.path.lexists(marker_path), reason)
    base = ROOTS['cardputer'].lstrip('/')
    artifacts = [base + suffix for suffix in ('/quartermaster/system/cap_runtime_state.py',
                 '/tools/cap_runtime.py', '/tools/cap_runtime/cap-lora-runtime.dtbo')]
    current = {}
    for name in artifacts:
        require(name in payload, reason)
        current[name] = read(root / name, maximum=256 << 10)
        if name.endswith('.py'):
            require(current[name].replace(b'\r\n', b'\n') == payload[name].replace(b'\r\n', b'\n'), reason)
    public_contract = _literal_contract(current[artifacts[0]], {'TOOL', 'FIELDS', 'OVERLAY_SHA256'})
    private_contract = _literal_contract(current[artifacts[1]], {'KEYS', 'MODULE_SHA256', 'SPIDEV_SHA256'})
    owner = json.loads(read(receipt_path), object_pairs_hook=unique)
    marker = json.loads(read(marker_path), object_pairs_hook=unique)
    require(type(owner) is dict and set(owner) == private_contract['KEYS']
            and type(marker) is dict and set(marker) == public_contract['FIELDS'], reason)
    require(type(owner['schema']) is int and owner['schema'] == 1 and type(marker['schema']) is int and marker['schema'] == 1
            and owner['tool'] == marker['tool'] == public_contract['TOOL'] == 'quartermaster-cap-runtime-v1'
            and owner['phase'] == 'active' and marker['runtime_pending'] is False and marker['hardware_verified'] is False
            and owner['target_profile'] == marker['target_profile'] == marker['runtime_profile'] in ('scout', 'lora')
            and owner['from_profile'] in ('scout', 'lora')
            and owner['boot_id'] == marker['boot_id'] == (root / 'proc/sys/kernel/random/boot_id').read_text().strip()
            and re.fullmatch('[0-9a-f]{32}', owner['transaction'])
            and re.fullmatch('[0-9a-f]{64}', owner['migration_receipt_sha256'])
            and owner['module_sha256'] == private_contract['MODULE_SHA256']
            and owner['spidev_sha256'] == private_contract['SPIDEV_SHA256']
            and owner['overlay_sha256'] == marker['overlay_sha256'] == public_contract['OVERLAY_SHA256']
            == hashlib.sha256(current[artifacts[2]]).hexdigest() == hashlib.sha256(payload[artifacts[2]]).hexdigest(), reason)


def preference_compatibility(root, platform, payload):
    """A remembered cap is preserved, never migrated by ordinary package installation."""
    directory = root / CAP_PREFERENCE.lstrip('/')
    if not os.path.lexists(directory):
        return
    reason = 'This update changes the remembered cap owner. A reviewed cap migration is required before installing it.'
    require(platform == 'cardputer', reason)
    secure(directory, directory=True)
    names = {item.name for item in directory.iterdir()}
    require(names <= {'lock', 'preference.json'}, reason)
    if 'lock' in names:
        require(read(directory / 'lock', maximum=128) == (PREFERENCE_TOOL + '\n').encode(), reason)
    if 'preference.json' not in names:
        return  # A stopped preflight created no durable intent or selected cap.
    require('lock' in names, reason)
    base = ROOTS['cardputer'].lstrip('/')
    paths = [base + suffix for suffix in PREFERENCE_ARTIFACTS]
    for name in paths:
        require(name in payload, reason)
        current = read(root / name, maximum=256 << 10)
        require(current.replace(b'\r\n', b'\n') == payload[name].replace(b'\r\n', b'\n')
                if name.endswith('.py') else current == payload[name], reason)
    contract = _literal_contract(payload[paths[0]], {'TOOL', 'FIELDS'})
    value = json.loads(read(directory / 'preference.json', maximum=16384), object_pairs_hook=unique)
    require(type(value) is dict and set(value) == contract['FIELDS'] and contract['TOOL'] == PREFERENCE_TOOL
            and type(value['schema']) is int and value['schema'] == 1
            and type(value['policy']) is int and value['policy'] == 1 and value['tool'] == PREFERENCE_TOOL
            and value['phase'] == 'selected' and value['target_profile'] in ('scout', 'lora'), reason)
    for key in ('transaction', 'migration_transaction'):
        require(type(value[key]) is str and re.fullmatch('[0-9a-f]{32}', value[key]), reason)
    for key in ('migration_receipt_sha256', 'baseline_sha256', 'original_sha256', 'overlay_sha256'):
        require(type(value[key]) is str and re.fullmatch('[0-9a-f]{64}', value[key]), reason)
    require(value['overlay_sha256'] == hashlib.sha256(
        payload[base + '/tools/cap_runtime/cap-lora-runtime.dtbo']).hexdigest(), reason)
    require(type(value['selected_boot']) is str and re.fullmatch(
        '[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', value['selected_boot']), reason)


def radio_journal(root=Path('/')):
    """Inspect only the fixed radio runtime layout, without following links.

    DynamicUser with RuntimeDirectoryPreserve places a private directory behind
    a root-owned /run symlink. Its host owner can be nobody (id-mapped mounts) or
    a preserved dynamic ID after the service stops and its NSS identity expires.
    Those owners are accepted only behind systemd's root-only private directory.
    """
    reason = 'Radio recovery state cannot be verified.'
    root = Path(root)
    require(root.is_absolute() and '..' not in root.parts, reason)
    directory_identity = lambda s: (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid)
    file_identity = lambda s: (*directory_identity(s), s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

    def service_owner(info, private):
        pair = (info.st_uid, info.st_gid)
        if pair == (0, 0) and not private:
            return True
        if private and (pair == (65534, 65534) or all(61184 <= n <= 65519 for n in pair)):
            return True
        try:
            return pair == (pwd.getpwnam('quartermaster-radio-helper').pw_uid,
                            grp.getgrnam('quartermaster-radio-helper').gr_gid)
        except KeyError:
            return False

    try:
        with ExitStack() as stack:
            directories = []
            link = None

            def open_directory(name, parent=None):
                fd = os.open(name, directory_flags, dir_fd=parent)
                stack.callback(os.close, fd)
                info = os.fstat(fd)
                require(stat.S_ISDIR(info.st_mode) and not info.st_mode & 0o7022, reason)
                directories.append((fd, parent, name, directory_identity(info)))
                return fd, info

            def unchanged():
                for fd, parent, name, before in directories:
                    require(before == directory_identity(os.fstat(fd)) == directory_identity(
                        os.stat(name, dir_fd=parent, follow_symlinks=False)),
                        'Radio recovery layout changed during inspection.')
                if link is not None:
                    parent, before = link
                    require(before == file_identity(os.stat('quartermaster-radiod', dir_fd=parent,
                        follow_symlinks=False)) and os.readlink('quartermaster-radiod', dir_fd=parent)
                        == 'private/quartermaster-radiod', 'Radio recovery layout changed during inspection.')

            def missing(name, parent):
                try:
                    os.stat(name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    unchanged()
                    try:
                        os.stat(name, dir_fd=parent, follow_symlinks=False)
                    except FileNotFoundError:
                        return True
                return False

            base, info = open_directory(root)
            require(info.st_uid == info.st_gid == 0, reason)
            if missing('run', base):
                return None
            runtime, info = open_directory('run', base)
            require(info.st_uid == info.st_gid == 0, reason)

            def no_private_radio():
                if not missing('private', runtime):
                    fd, info = open_directory('private', runtime)
                    require(info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o700, reason)
                    require(missing('quartermaster-radiod', fd), 'Radio recovery layout is incomplete.')

            if missing('quartermaster-radiod', runtime):
                no_private_radio()
                require(missing('quartermaster-radiod', runtime), 'Radio recovery layout changed during inspection.')
                return None
            public = os.stat('quartermaster-radiod', dir_fd=runtime, follow_symlinks=False)
            private = stat.S_ISLNK(public.st_mode)
            parent = runtime
            if private:
                require(public.st_uid == public.st_gid == 0 and public.st_nlink == 1 and
                        os.readlink('quartermaster-radiod', dir_fd=runtime) == 'private/quartermaster-radiod',
                        'Radio recovery state is redirected.')
                link = (runtime, file_identity(public))
                parent, info = open_directory('private', runtime)
                require(info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o700, reason)
            service, info = open_directory('quartermaster-radiod', parent)
            require(service_owner(info, private), reason)
            if not private:
                require(directory_identity(public) == directory_identity(info),
                        'Radio recovery layout changed during inspection.')
                no_private_radio()
            owner = (info.st_uid, info.st_gid)
            if missing('state.json', service):
                return None
            before = os.stat('state.json', dir_fd=service, follow_symlinks=False)
            require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and not before.st_mode & 0o7022
                    and (before.st_uid, before.st_gid) == owner and before.st_size <= 1 << 20, reason)
            fd = os.open('state.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=service)
            stack.callback(os.close, fd)
            require(file_identity(before) == file_identity(os.fstat(fd)),
                    'Radio recovery state changed during inspection.')
            data = bytearray()
            while len(data) <= 1 << 20:
                chunk = os.read(fd, (1 << 20) + 1 - len(data))
                if not chunk:
                    break
                data.extend(chunk)
            require(len(data) <= 1 << 20 and file_identity(before) == file_identity(os.fstat(fd))
                    == file_identity(os.stat('state.json', dir_fd=service, follow_symlinks=False)),
                    'Radio recovery state changed during inspection.')
            unchanged()
            return bytes(data)
    except OSError:
        raise Refused(reason) from None


def journals(root=Path('/')):
    records = {
        '/run/quartermaster/cap-runtime/receipt.json': ('phase', {'active'}),
        '/var/lib/quartermaster/cap-profile-switch/receipt.json': ('state', {'prepared'}),
        '/var/lib/quartermaster/scout-companion-migration/receipt.json': ('state', {'verified', 'rolled-back'}),
        '/var/lib/quartermaster/scout-gpio-setup/receipt.json': ('state', {'enabled', 'disabled', 'rolled-back'}),
        CAP_PREFERENCE + '/preference.json': ('phase', {'selected'}),
    }
    for name, (field, terminal) in records.items():
        path = root / name.lstrip('/')
        if os.path.lexists(path):
            value = json.loads(read(path), object_pairs_hook=unique)
            require(type(value) is dict and value.get(field) in terminal,
                    'An unfinished cap or setup operation must be resolved before updating.')
    marker = root / 'run/quartermaster/cap-runtime/status.json'
    receipt = root / 'run/quartermaster/cap-runtime/receipt.json'
    if os.path.lexists(marker) or os.path.lexists(receipt):
        require(os.path.lexists(marker) and os.path.lexists(receipt), 'Runtime cap ownership is incomplete.')
        current = json.loads(read(marker), object_pairs_hook=unique)
        owner = json.loads(read(receipt), object_pairs_hook=unique)
        require(current.get('runtime_pending') is False and current.get('hardware_verified') is False
                and current.get('runtime_profile') == owner.get('target_profile') in ('scout', 'lora')
                and current.get('boot_id') == owner.get('boot_id') ==
                    (root / 'proc/sys/kernel/random/boot_id').read_text().strip(),
                'Runtime cap publication is unfinished or belongs to another boot.')
    radio = radio_journal(root)
    if radio is not None:
        require(json.loads(radio) == [], 'The radio helper still owns recovery work; close radio activity first.')


def active_users(root=Path('/')):
    for process in (root / 'proc').iterdir():
        if not process.name.isdecimal() or int(process.name) == os.getpid():
            continue
        try:
            args = (process / 'cmdline').read_bytes().split(b'\0')
        except (FileNotFoundError, ProcessLookupError):
            continue
        args = [arg.decode(errors='replace') for arg in args if arg]
        if not args:
            continue
        command_name = Path(args[0]).name
        app = any(arg == 'quartermaster' or arg.startswith('quartermaster.') or
                  arg.endswith(('/quartermaster/__main__.py', '/quartermaster/ui/app.py')) for arg in args)
        # A waiting launcher shell and linked HAT/GPS services are not the app.
        app = app and command_name not in ('sh', 'dash', 'bash')
        worker = command_name in CAPTURES or any(Path(arg).name in CAPTURES for arg in args)
        require(not app and not worker, 'Quartermaster, a capture or a firmware worker is still active. Close it before updating.')
        if '/usr/lib/quartermaster/radiod.py' in args:
            try:
                require(len(list((process / 'task').iterdir())) == 1,
                        'The radio helper still has a client or worker; wait for it to close.')
                packet_rows = (process / 'net/packet').read_text().splitlines()[1:]
                packet_sockets = {row.split()[-1] for row in packet_rows if row.split()}
                for descriptor in (process / 'fd').iterdir():
                    try:
                        target = os.readlink(descriptor)
                    except FileNotFoundError:
                        continue
                    require(not target.startswith('/dev/bus/usb/') and not
                            (target.startswith('socket:[') and target[8:-1] in packet_sockets),
                            'The radio helper still owns a radio or USB operation.')
            except (FileNotFoundError, ProcessLookupError):
                require(not process.exists(), 'The live radio helper could not be fully inspected.')
    journals(root)


def protected(root=Path('/')):
    names = [root / name for name in ('boot/config.txt', 'boot/cmdline.txt', 'boot/firmware/config.txt',
             'boot/firmware/cmdline.txt', 'etc/quartermaster/display',
             'var/lib/quartermaster/.config/quartermaster/config.json', AUTHORIZATION.lstrip('/'),
             CAP_PREFERENCE.lstrip('/') + '/preference.json')]
    homes = root / 'home'
    if homes.is_dir():
        names += [home / '.config/quartermaster/config.json' for home in homes.iterdir() if home.is_dir() and not home.is_symlink()]
    value = {}
    for path in names:
        if not os.path.lexists(path):
            value[str(path)] = None
            continue
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 1 << 20,
                'A protected settings or boot file needs manual review.')
        raw = read_stable(path)
        after = path.stat()
        require((info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode, info.st_mtime_ns, info.st_ctime_ns) ==
                (after.st_dev, after.st_ino, after.st_uid, after.st_gid, after.st_mode, after.st_mtime_ns, after.st_ctime_ns),
                'A protected file changed during inspection.')
        value[str(path)] = (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode), hashlib.sha256(raw).hexdigest())
    return value


def journal(path):
    """The one durable record of an installation, finished or not."""
    value = json.loads(read(path), object_pairs_hook=unique)
    require(type(value) is dict and set(value) == {'schema', 'transaction', 'platform', 'package',
            'previous_version', 'version', 'sha256', 'phase'} and all(type(value[key]) is str for key in value if key != 'schema')
            and type(value['schema']) is int and value['schema'] == 1 and value['phase'] in ('installing', 'completed')
            and value['platform'] in ROOTS and value['package'] == PACKAGES[value['platform']]
            and re.fullmatch('[0-9a-f]{32}', value['transaction'])
            and re.fullmatch('[0-9a-f]{64}', value['sha256'])
            and re.fullmatch(r'[0-9]{1,6}(?:[.][0-9]{1,6}){2}', value['version'])
            and 0 < len(value['previous_version']) <= 80, 'The earlier update record is not recognized.')
    return value


def owner_locks(root, locks):
    for name in ('/var/lib/quartermaster/scout-gpio-setup/lock',
                 '/var/lib/quartermaster/cap-profile-switch/lock', '/run/quartermaster/cap-runtime/lock',
                 CAP_PREFERENCE + '/lock'):
        owned = root / name.lstrip('/')
        record_name = 'preference.json' if name.startswith(CAP_PREFERENCE + '/') else 'receipt.json'
        require(not os.path.lexists(owned.parent / record_name) or os.path.lexists(owned),
                'An existing cap operation is missing its owner lock; review it before updating.')
        if os.path.lexists(owned):
            expected = PREFERENCE_TOOL if name.startswith(CAP_PREFERENCE + '/') else (
                'quartermaster-cap-runtime-v1' if name.startswith('/run/') else 'quartermaster-scout-gpio-setup-v1')
            require(read(owned, maximum=128) == (expected + '\n').encode(),
                    'An existing cap owner lock has changed; review it before updating.')
            locks.enter_context(lock(owned, flock=True))


def expected_protection(root, platform, saved):
    """Only the package's own fixed permission may appear during installation."""
    expected, policy = dict(saved), str(root / AUTHORIZATION.lstrip('/'))
    if platform == 'pi' and saved.get(policy) is None:
        expected[policy] = (0, 0, 0o440, hashlib.sha256(PI_AUTHORIZATION).hexdigest())
    return expected


def resume(root=Path('/'), run=command):
    """Finish an interrupted installation at system start, before the app opens.

    The user confirmed this version and its archive passed every check before
    dpkg first started. Nothing is downloaded or chosen here: only the retained
    archive with the journaled digest is accepted. The cap owner artifacts were
    required to be identical in both versions, so a half-replaced tree cannot
    change that earlier result. A packaged file may still have dpkg's backup
    link, so installed files are deliberately not inspected.
    """
    state, cache = root / STATE.lstrip('/'), root / CACHE.lstrip('/')
    marker = state / 'resume'
    with ExitStack() as locks:
        locks.enter_context(lock(state / 'lock', create=True))
        locks.enter_context(lock(root / 'var/lib/dpkg/lock-frontend'))
        wanted = json.loads(read(marker), object_pairs_hook=unique)
        require(type(wanted) is dict and set(wanted) == {'attempts', 'transaction'} and type(wanted['attempts']) is int
                and 0 <= wanted['attempts'] < RESUME_ATTEMPTS, 'The earlier update record is not recognized.')
        record = journal(state / 'journal.json') if os.path.lexists(state / 'journal.json') else None
        if record is None or record['phase'] == 'completed' or record['transaction'] != wanted['transaction']:
            marker.unlink()  # Power failed before this installation began or after it was recorded.
            return 'No unfinished update remains.'
        package, target = record['package'], record['version']
        rows = packages(run)
        # Someone may have installed another version by hand since. Never replace that choice.
        if (any(row[0] and compare(row[0], 'gt', target, run) for row in rows.get(package, [])) or
                any(row[0] not in (target, record['previous_version']) for row in installed(rows, package))):
            marker.unlink()
            return 'Another version was installed after the interrupted update. Nothing was changed.'
        # Counted before any other check, and the last attempt leaves no marker, so the app can then ask for a manual install.
        if wanted['attempts'] + 1 < RESUME_ATTEMPTS:
            publish(marker, dict(wanted, attempts=wanted['attempts'] + 1))
        else:
            marker.unlink()
        owner_locks(root, locks)
        active_users(root)
        stage = cache / record['transaction']
        archive = stage / (package + '_' + target + '_all.deb')
        def finished():
            rows = installed(packages(run), package)
            return len(rows) == 1 and rows[0][:3] == (target, 'all', 'install ok installed')
        if not finished():
            require(hashlib.sha256(read(archive, maximum=256 << 20)).hexdigest() == record['sha256'],
                    'The retained update package has changed. Install the package by hand.')
            saved = protected(root)
            code, _ = run(['/usr/bin/dpkg', '--force-confold', '--refuse-downgrade', '--install', str(archive)],
                          timeout=INSTALL_SECONDS, frontend_locked=True)
            require(code == 0 and finished(), 'The interrupted update did not complete.')
            # dpkg also respects an administrator who removed the package's permission file.
            require(protected(root) in (saved, expected_protection(root, record['platform'], saved)),
                    'A protected file changed during installation; review it before restarting.')
        publish(state / 'journal.json', dict(record, phase='completed'))
        marker.unlink(missing_ok=True)
        archive.unlink(missing_ok=True)
        if stage.is_dir():
            stage.rmdir()
    return 'The interrupted update to %s is complete.' % target


class Installer:
    def __init__(self, platform, target, release, *, root=Path('/'), run=command, network=download_offer):
        self.platform, self.target, self.release, self.root, self.run = platform, target, release, root, run
        self.package = release.identity(platform, target)[0]
        self.started = False
        self.completed = False
        self.previous_uncertain = False
        self.network = network
        self.deadline = time.monotonic() + 420
        original_run = self.install = self.run  # Installation has its own limit, not the preparation budget.
        def bounded(args, **kwargs):
            remaining = self.deadline - time.monotonic()
            require(remaining > 1, 'The update exceeded its time budget; check its retained result.')
            kwargs['timeout'] = min(kwargs.get('timeout', 20), remaining)
            return original_run(args, **kwargs)
        self.run = bounded

    def configured(self):
        records = installed(packages(self.run), self.package)
        require(len(records) == 1 and records[0][1] == 'all', 'The correct platform package is not fully installed.')
        return records[0]

    def execute(self):
        state, cache = self.root / STATE.lstrip('/'), self.root / CACHE.lstrip('/')
        app = self.root / ROOTS[self.platform].lstrip('/')
        for path in (app / 'quartermaster/__init__.py', app / 'quartermaster/__main__.py',
                     app / 'quartermaster/online/update_release.py', self.root / HELPER.lstrip('/')):
            secure(path)
        for path in (ROOTS[self.platform] + '/quartermaster/__init__.py', HELPER):
            code, output = self.run(['/usr/bin/dpkg-query', '-S', path])
            require(code == 0 and output.decode().strip() == self.package + ': ' + path,
                    'The installed application or helper is not owned by the selected platform package.')
        if not os.path.lexists(state.parent):
            secure(state.parent.parent, directory=True)
            state.parent.mkdir(mode=0o755)
            sync(state.parent.parent)
        mkdir(state)
        mkdir(cache)
        with ExitStack() as locks:
            locks.enter_context(lock(state / 'lock', create=True))
            locks.enter_context(lock(self.root / 'var/lib/dpkg/lock-frontend'))
            owner_locks(self.root, locks)
            if os.path.lexists(state / 'journal.json'):
                self.previous_uncertain = True
                if journal(state / 'journal.json')['phase'] != 'completed':
                    # A package manager may have repaired the interrupted package since.
                    rows = installed(packages(self.run), self.package)
                    require(len(rows) == 1 and rows[0][2] == 'install ok installed', 'An earlier update did not finish. ' +
                            ('Reinstall Quartermaster from the AppStore, then check again.' if self.platform != 'pi' else
                             'Restart the Pi to finish it, then check again.' if os.path.lexists(state / 'resume') else
                             'Install the Pi package by hand, then check again.'))
                self.previous_uncertain = False
            before = self.configured()
            require(before[2] == 'install ok installed', 'This package is held; review that choice in the system package manager.')
            require(compare(self.target, 'gt', before[0], self.run), 'The selected version is not newer than the installed package.')
            opposite = 'quartermaster' if self.platform == 'pi' else 'quartermaster-pi'
            require(not installed(packages(self.run), opposite), 'Both platform packages are present; resolve the package layout first.')
            active_users(self.root)
            saved = protected(self.root)
            expected_after = expected_protection(self.root, self.platform, saved)
            code, audit = self.run(['/usr/bin/dpkg', '--audit'])
            require(code == 0 and not audit.strip(), 'The package database needs attention before an app update.')
            transaction = uuid.uuid4().hex
            stage = cache / transaction
            mkdir(stage)
            package_path = stage / self.release.identity(self.platform, self.target)[2]
            try:
                offer = self.network(self.platform, self.target, stage, self.release, self.run)
                fields = metadata(package_path, self.platform, self.target, self.release, self.run)
                require(shutil.disk_usage(stage).free > int(fields['Installed-Size']) * 3072 + (16 << 20),
                        'There is not enough free space to inspect and install this update.')
                payload = contents(package_path, self.platform, stage, int(fields['Installed-Size']), self.run)
                display_preflight(self.root, self.platform, payload, self.run)
                runtime_compatibility(self.root, self.platform, payload)
                preference_compatibility(self.root, self.platform, payload)
                rows = packages(self.run)
                code, raw_arch = self.run(['/usr/bin/dpkg', '--print-architecture'])
                require(code == 0 and re.fullmatch(rb'[a-z0-9-]+\n?', raw_arch), 'The host package architecture is unavailable.')
                dependencies(fields, rows, raw_arch.decode().strip(), self.package, self.run)
                with lock(self.root / 'var/lib/dpkg/lock'):
                    require(packages(self.run) == rows, 'The package database changed during dependency preflight.')
                    require(self.configured() == before, 'The installed package changed during download.')
                    active_users(self.root)
                    runtime_compatibility(self.root, self.platform, payload)
                    preference_compatibility(self.root, self.platform, payload)
                    require(protected(self.root) == saved, 'Settings or boot files changed before installation.')
                code, _ = self.run(['/usr/bin/dpkg', '--no-act', '--install', str(package_path)],
                                   timeout=25, frontend_locked=True)
                require(code == 0, 'The package manager refused this update; no installation was started.')
                active_users(self.root)
                require(protected(self.root) == saved and self.configured() == before,
                        'Host inputs changed before installation.')
                require(self.deadline - time.monotonic() >= 130,
                        'Download and inspection used the update time budget. No installation was started; try again later.')
                record = dict(schema=1, transaction=transaction, platform=self.platform, package=self.package,
                              previous_version=before[0], version=self.target, sha256=offer['sha256'], phase='installing')
                self.started = True
                if self.platform == 'pi':  # Only the DIY package has the system-start unit that reads this.
                    publish(state / 'resume', {'attempts': 0, 'transaction': transaction})
                publish(state / 'journal.json', record)
                code, _ = self.install(['/usr/bin/dpkg', '--force-confold', '--refuse-downgrade', '--install', str(package_path)],
                                       timeout=INSTALL_SECONDS, frontend_locked=True)
                self.deadline = time.monotonic() + 60  # For the final checks of a slow but finished installation.
                require(code == 0, 'The package installation did not complete. Review the retained update journal.')
                require(self.configured()[0] == self.target, 'The requested version did not reach configured state.')
                require(protected(self.root) == expected_after,
                        'A protected file changed during installation; review it before restarting.')
                publish(state / 'journal.json', dict(record, phase='completed'))
                (state / 'resume').unlink(missing_ok=True)
                self.completed = True
                return dict(schema=1, success=True, outcome_uncertain=False, restart_safe=True,
                            version=self.target, reason='Quartermaster %s is installed. Settings and logs were kept.' % self.target)
            finally:
                # Retain the verified archive with an uncertain transaction.
                if not self.started or self.completed:
                    package_path.unlink(missing_ok=True)
                    stage.rmdir()

    def outcome(self):
        try:
            return self.execute()
        except (Refused, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            # This attempt changed nothing, and the next start opens the same files anyway.
            safe = self.previous_uncertain
            try:
                self.configured()
                safe = not self.started
            except (Refused, OSError, ValueError, KeyError, subprocess.SubprocessError):
                pass
            return dict(schema=1, success=False, outcome_uncertain=self.started or self.previous_uncertain, restart_safe=safe,
                        reason=str(exc)[:220] or 'The update could not be completed.')


def own_limits():
    """The caller's umask and limits can pass through sudo and must not make the installation fail."""
    os.umask(0o022)
    for limit in (resource.RLIMIT_FSIZE, resource.RLIMIT_CPU, resource.RLIMIT_AS):
        resource.setrlimit(limit, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))


def interruptible():
    def interrupted(*_):
        raise Refused('Update interrupted. Check the installed package and retained journal.')
    for name in ('SIGTERM', 'SIGINT', 'SIGHUP'):
        signal.signal(getattr(signal, name), interrupted)


def resume_main():
    interruptible()
    try:
        require(os.geteuid() == 0 and Path(__file__).absolute() == Path(HELPER), 'Use the installed administrator update helper.')
        own_limits()
        print(resume())
        return 0
    except (Refused, OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        print(str(exc)[:220], file=sys.stderr)
        return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--platform', required=True, choices=tuple(ROOTS))
    parser.add_argument('--version', required=True)
    values = list(sys.argv[1:] if argv is None else argv)
    if values == ['--resume']:
        return resume_main()
    if len(values) != 4 or values[0] != '--platform' or values[2] != '--version':
        parser.error('Use exactly --platform PLATFORM --version VERSION.')
    args = parser.parse_args(values)
    interruptible()
    try:
        require(os.geteuid() == 0 and Path(__file__).absolute() == Path(HELPER), 'Use the installed administrator update helper.')
        own_limits()
        root = Path(ROOTS[args.platform])
        trusted_release_tree(root)
        sys.path.insert(0, str(root))
        from quartermaster.online import update_release
        update_release.identity(args.platform, args.version)
        value = Installer(args.platform, args.version, update_release).outcome()
    except (Refused, OSError, ValueError) as exc:
        value = dict(schema=1, success=False, outcome_uncertain=False, restart_safe=False, reason=str(exc)[:220])
    print(json.dumps(value, sort_keys=True))
    return 0 if value['success'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
