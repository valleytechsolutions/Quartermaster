"""User-confirmed installed-package update, after normal app shutdown."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from quartermaster.system import launcher

ROOTS = {'cardputer': Path('/usr/share/APPLaunch/apps/quartermaster'),
         'pi': Path('/usr/lib/quartermaster/app')}
HELPER = Path('/usr/lib/quartermaster/update_install.py')
PYTHON = '/usr/bin/python3'
NOTICE = 'QUARTERMASTER_UPDATE_RESULT'
TIMEOUT = 840  # Above the helper's own preparation and installation limits together.
UNKNOWN = 'Update outcome is unknown. Check the installed package before trying again.'
STABLE_VERSION = re.compile(r'(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}')


def version(value):
    """Validate the fixed helper argument without importing the network layer."""
    return isinstance(value, str) and len(value) <= 32 and STABLE_VERSION.fullmatch(value) is not None


def trusted(path):
    path = Path(path)
    try:
        if not path.is_absolute():
            return False
        for item in (path, *path.parents):
            info = item.lstat()
            if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
                return False
            if item == path and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                return False
            if item != path and not stat.S_ISDIR(info.st_mode):
                return False
        return True
    except OSError:
        return False


def installed_platform():
    """The package layout, never a display selection, chooses the install target."""
    if os.name != 'posix':
        return None
    here = Path(__file__).absolute()
    for platform, root in ROOTS.items():
        if here == root / 'quartermaster/system/update_client.py' and all(trusted(p) for p in (
                here, root / 'tools/update_client.py', root / 'quartermaster/online/update_release.py', HELPER)):
            return platform
    return None


def reason(value):
    return ''.join(c for c in value if c.isprintable() and c not in
                   '\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069')[:220] if type(value) is str else ''


def failure(text=UNKNOWN, *, uncertain=True, restart_safe=False):
    return dict(schema=1, success=False, outcome_uncertain=uncertain, restart_safe=restart_safe, reason=text)


def clean(value):
    if (type(value) is not dict or type(value.get('schema')) is not int or value['schema'] != 1
            or type(value.get('success')) is not bool or type(value.get('outcome_uncertain')) is not bool
            or type(value.get('restart_safe')) is not bool
            or not reason(value.get('reason')).strip()):
        return failure()
    if value['success'] and (value['outcome_uncertain'] or not value['restart_safe']
                             or not version(value.get('version'))):
        return failure()
    result = dict(schema=1, success=value['success'], outcome_uncertain=value['outcome_uncertain'],
                  restart_safe=value['restart_safe'], reason=reason(value['reason']))
    if version(value.get('version')):
        result['version'] = value['version']
    return result


def invoke(platform, target):
    if platform != installed_platform() or not version(target):
        return failure('The installed update helper is unavailable.', uncertain=False, restart_safe=True)
    args = ['/usr/bin/sudo', '-n', PYTHON, '-I', '-B', str(HELPER), '--platform', platform, '--version', target]
    try:
        run = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=TIMEOUT, close_fds=True, check=False,
            env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'})
        if len(run.stdout) > 16384:
            return failure()
        if not run.stdout.strip() and run.returncode and any(message in run.stderr for message in (
                b'sudo: a password is required', b'is not allowed to execute', b'is not in the sudoers file')):
            return failure('This account has no permission to install updates. ' +
                           ('Install the Pi package by hand.' if platform == 'pi' else 'Use the AppStore or the GitHub package.'), uncertain=False, restart_safe=True)
        result = clean(json.loads(run.stdout))
        if result['success'] and (run.returncode or result.get('version') != target):
            return failure()
        return result
    except (subprocess.TimeoutExpired, ValueError, TypeError):
        return failure()
    except OSError:
        return failure('The update helper could not be started.', uncertain=False, restart_safe=True)


def restart_arguments(display, aio=None, *, platform=None):
    if display not in ('cardputer', 'st7735-128', 'st7789-240'):
        raise ValueError('This display is outside the updater scope.')
    if platform is not None and ((platform == 'cardputer') != (display == 'cardputer')):
        raise ValueError('The display does not match the installed platform package.')
    args = ['--display', display, '--no-splash']
    if aio is not None:
        if display == 'cardputer' or type(aio) is not str or not aio.startswith('/') or len(aio) > 4096 or '\0' in aio:
            raise ValueError('The display profile cannot be preserved.')
        args += ['--pi-aio-config', aio]
    return args


@contextmanager
def across_exec():
    """Preserve only the launcher's existing hold and linked DIY HAT socket."""
    value = os.environ.get('QUARTERMASTER_HAT_FD', '')
    descriptor = int(value) if value.isdecimal() else None
    prior = None
    if descriptor is not None:
        info = os.fstat(descriptor)
        if not stat.S_ISSOCK(info.st_mode):
            raise OSError('The linked display descriptor is not a socket.')
        prior = os.get_inheritable(descriptor)
        os.set_inheritable(descriptor, True)
    try:
        with launcher.across_exec():
            yield
    finally:
        if descriptor is not None:
            os.set_inheritable(descriptor, prior)


def handoff(platform, target, display, aio=None):
    if platform != installed_platform() or not version(target):
        return False
    restart_arguments(display, aio, platform=platform)
    args = [PYTHON, '-I', '-B', str(ROOTS[platform] / 'tools/update_client.py'),
            '--version', target, '--display', display]
    if aio is not None:
        args += ['--pi-aio-config', aio]
    with across_exec():
        os.execv(PYTHON, args)
    return False


def notice():
    raw = os.environ.pop(NOTICE, '')
    if not raw:
        return None
    try:
        return clean(json.loads(raw)) if len(raw) <= 4096 else failure()
    except (ValueError, TypeError):
        return failure()
