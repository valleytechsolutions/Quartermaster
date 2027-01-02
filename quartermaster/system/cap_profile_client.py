"""Bounded, opt-in access to the installed cap-profile owner.

Inspection never acquires hardware. Activation runs only after the main app
has closed, through a separate process with a fixed command and no shell.
"""
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import threading
import time

from quartermaster.system.language import message as ui_message

APP = Path('/usr/share/APPLaunch/apps/quartermaster')
HELPER = APP / 'tools/cap_profile_switch.py'
CLIENT = APP / 'tools/cap_profile_client.py'
CONFIG = Path('/home/pi/.config/quartermaster/config.json')
PYTHON = '/usr/bin/python3'
NOTICE = 'QUARTERMASTER_CAP_PROFILE_RESULT'
TARGETS = ('scout', 'lora')
CHECK_INTERVAL = 30.0
CHECK_TIMEOUT = 10
SELECT_TIMEOUT = 30
ACTIVATE_TIMEOUT = 30
UNAVAILABLE = ui_message('Cap profile check unavailable. No changes made.')
UNCERTAIN = ui_message('Preparation outcome unknown. Check the profile before trying again.')
ACTIVATION_UNCERTAIN = ui_message('Activation outcome unknown. Check the host status before trying again.')


class _OwnerUncertain(Exception):
    """The owner started, but its bounded reply could not be collected."""


def _run(args, *, mutation=False, **kwargs):
    """A timed-out owner keeps its lock and can finish; never terminate it.

    An anonymous output file lets the fixed helper finish its small JSON reply
    after the client has returned, without a closed pipe causing SIGPIPE. Only
    bounded output is read. Read-only status retains the ordinary timeout path.
    """
    if not mutation:
        return subprocess.run(args, **kwargs)
    options = dict(kwargs)
    timeout = options.pop('timeout')
    options.pop('check', None)
    options.pop('stdout', None)
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(args, stdout=output, start_new_session=True, **options)
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Reap naturally if this process stays alive. An immediate app exec
            # still leaves the privileged owner alive with its unchanged locks.
            try:
                threading.Thread(target=process.wait, daemon=True, name='cap-owner-wait').start()
            except RuntimeError:
                pass  # Failure to start a reaper is not permission to kill the owner.
            raise
        except OSError as exc:
            raise _OwnerUncertain() from exc
        try:
            output.seek(0)
            return subprocess.CompletedProcess(args, process.returncode, output.read(16385))
        except OSError as exc:
            raise _OwnerUncertain() from exc


def failure(reason=UNAVAILABLE, code='client_unavailable'):
    return dict(schema=1, active_profile='unknown', prepared_profile=None,
                pending=False, ready=False, blocked=True, can_prepare=False,
                reason=reason, code=code, busy=False, targets=list(TARGETS),
                settings_changed=False, reboot_requested=False, hardware_verified=False,
                runtime_supported=False, can_activate=False, runtime_profile=None, runtime_pending=False,
                preference_enabled=False, remembered_profile=None, startup_restore_needed=False,
                preference_pending=False, preference_reason='')


def safe_reason(value):
    """Keep bounded owner explanations, without control or bidi characters."""
    if type(value) is not str:
        return ''
    return ''.join(c for c in value if c.isprintable() and c not in
                   '\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069')[:240]


def trusted_file(path):
    """Only packaged, root-owned code below non-writable real directories."""
    path = Path(path)
    if not path.is_absolute():
        return False
    try:
        for item in (path, *path.parents):
            info = item.lstat()
            if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
                return False
            if item == path and not stat.S_ISREG(info.st_mode):
                return False
            if item != path and not stat.S_ISDIR(info.st_mode):
                return False
        return True
    except OSError:
        return False


def context_ready(config_path=None):
    """No source-checkout, custom-settings or sandboxed launch may prepare the host.

    Under an app sandbox's own sudo the helper would see only that app's
    processes, so it could not check who else holds the header. The sandbox also
    hides root's ownership of these files, and trusted_file refuses them.
    """
    from quartermaster.system import config
    return (os.name == 'posix' and Path(__file__).absolute() == APP / 'quartermaster/system/cap_profile_client.py'
            and Path(config_path if config_path is not None else config.PATH) == CONFIG
            and trusted_file(HELPER) and trusted_file(CLIENT)
            and trusted_file(APP / 'tools/cap_preference.py')
            and trusted_file(APP / 'quartermaster/system/cap_preference_state.py'))


def clean(value):
    """Never pass process output, paths, or control characters to the renderer."""
    if type(value) is not dict or type(value.get('schema')) is not int or value['schema'] != 1:
        return failure(code='invalid_reply')
    if value.get('active_profile') not in (*TARGETS, 'unknown') or value.get('prepared_profile') not in (*TARGETS, None):
        return failure(code='invalid_reply')
    booleans = ('pending', 'ready', 'blocked', 'can_prepare', 'busy', 'transaction_pending', 'outcome_uncertain',
                'runtime_supported', 'can_activate', 'runtime_pending', 'preference_enabled',
                'startup_restore_needed', 'preference_pending', 'preference_blocked', 'can_remember')
    if any(key in value and type(value[key]) is not bool for key in booleans):
        return failure(code='invalid_reply')
    profiles = ('requested_profile', 'intended_profile', 'runtime_profile', 'remembered_profile')
    if any(key in value and value[key] not in (*TARGETS, None) for key in profiles):
        return failure(code='invalid_reply')
    result = failure()
    result.update({key: value[key] for key in booleans if key in value})
    result.update({key: value[key] for key in profiles if key in value})
    action = value.get('requested_action')
    if action not in (None, 'activate', 'select', 'remember', 'restore'):
        return failure(code='invalid_reply')
    if action is not None:
        result['requested_action'] = action
    result.update(active_profile=value['active_profile'], prepared_profile=value.get('prepared_profile'))
    code = value.get('code', '')
    result['code'] = code if type(code) is str and len(code) <= 48 and code.replace('_', '').isalnum() else ''
    # Owner reasons contain no saved values. Strip non-printing/bidi characters
    # and bound the fallback; known status sentences use translated UI text.
    uncertain = ACTIVATION_UNCERTAIN if action in ('activate', 'remember', 'restore') else UNCERTAIN
    result['reason'] = safe_reason(value.get('reason')) or (uncertain if value.get('outcome_uncertain') else UNAVAILABLE)
    for key in ('busy_reason', 'runtime_reason', 'preference_reason'):
        if key in value:
            result[key] = safe_reason(value[key])
    messages = {
        'host_ready': ui_message('Host profile ready. Check the fitted cap separately.'),
        'boot_pending': ui_message('Prepared for next boot. Current pins are unchanged. No reboot now.'),
        'preparation_interrupted': ui_message('Preparation was interrupted. Select the intended cap again to finish or cancel it.')}
    if result['code'] in messages:
        result['reason'] = messages[result['code']]
    if value.get('reboot_requested') is not False or value.get('settings_changed') is not False:
        return failure(code='invalid_reply')
    return result


def invoke(target=None, *, action='activate'):
    """Run the fixed owner; sudo never prompts or accepts caller-supplied flags."""
    if target is not None and target not in TARGETS or action not in ('activate', 'select', 'remember', 'restore') \
            or action == 'restore' and target is not None:
        return failure()
    mutation = target is not None or action == 'restore'

    def returned(value):
        # The caller's validated intent survives refusals and unusable replies.
        if mutation:
            value['requested_action'] = action
            if target is not None:
                value['requested_profile'] = target
        return value

    def unknown(code='selection_uncertain'):
        if not mutation:
            return failure()
        reason = ACTIVATION_UNCERTAIN if action in ('activate', 'remember', 'restore') else UNCERTAIN
        return returned(dict(failure(reason, code), outcome_uncertain=True))

    if not trusted_file(HELPER):
        return returned(failure(ui_message('Installed cap helper is missing or not trusted. No changes made.')))
    args = ['/usr/bin/sudo', '-n', PYTHON, '-I', '-B', str(HELPER)]
    args += ['--restore'] if action == 'restore' else ['--status'] if target is None else ['--' + action, target]
    env = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'}
    try:
        run = _run(args, mutation=mutation, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=CHECK_TIMEOUT if not mutation else
                             ACTIVATE_TIMEOUT if action in ('activate', 'remember', 'restore') else SELECT_TIMEOUT,
                             env=env, close_fds=True, check=False)
        if len(run.stdout) > 16384:
            return unknown()
        reply = json.loads(run.stdout)
        value = clean(reply)
        if value['code'] == 'invalid_reply':
            return unknown()
        if mutation and not safe_reason(reply.get('reason')).strip():
            return unknown()
        if run.returncode and not value['blocked']:
            return unknown()
        return returned(value)
    except subprocess.TimeoutExpired:
        if mutation:
            return unknown('helper_timeout')
        return failure(ui_message('Cap helper timed out. Check the profile before trying again.'), 'helper_timeout')
    except (ValueError, TypeError):
        return unknown()
    except _OwnerUncertain:
        return unknown()
    except OSError:
        return returned(failure(ui_message('Cap helper unavailable. Administrator setup may be needed.'), 'helper_unavailable'))


class Watch:
    """One bounded inspection at a time, requested only by the cap screen."""
    def __init__(self, *, reader=invoke, clock=time.monotonic):
        self.reader, self.clock = reader, clock
        self.value = failure(ui_message('Checking cap host profile...'), 'checking')
        self.checked = float('-inf')
        self.worker = None
        self.lock = threading.Lock()
        self.closed = False

    def read(self, refresh=False):
        with self.lock:
            age = self.clock() - self.checked
            if not self.closed and not (self.worker and self.worker.is_alive()) and age >= (2.0 if refresh else CHECK_INTERVAL):
                self.checked = self.clock()
                self.worker = threading.Thread(target=self._read, name='cap-profile-check', daemon=True)
                self.worker.start()
            return dict(self.value)

    def _read(self):
        try:
            value = clean(self.reader())
        except Exception:
            value = failure()
        with self.lock:
            self.value = value

    def close(self):
        with self.lock:
            self.closed = True
            worker = self.worker
        if worker is not None:
            worker.join(CHECK_TIMEOUT + 1)
        return worker is None or not worker.is_alive()


def handoff(target=None, *, action='activate', probe=False):
    """Called after ExitStack closes GPS/display and the app's normal owners."""
    if action not in ('activate', 'select', 'remember', 'restore') or \
            (target is not None if action == 'restore' else target not in TARGETS) or \
            type(probe) is not bool or probe and action != 'restore' or not context_ready():
        return False
    from quartermaster.system import launcher
    arguments = ['--restore'] if action == 'restore' else ['--' + action, target]
    if probe:
        arguments.append('--probe')
    with launcher.across_exec():
        os.execv(PYTHON, [PYTHON, '-I', '-B', str(CLIENT), *arguments])
    return False


def pending_notice():
    """Inspect a handoff result before startup without consuming the UI notice."""
    raw = os.environ.get(NOTICE, '')
    if not raw:
        return None
    try:
        return clean(json.loads(raw)) if len(raw) <= 4096 else failure(code='invalid_reply')
    except (ValueError, TypeError):
        return failure(code='invalid_reply')


def notice():
    raw = os.environ.pop(NOTICE, '')
    if not raw:
        return None
    try:
        value = clean(json.loads(raw)) if len(raw) <= 4096 else failure(code='invalid_reply')
        if value['code'] != 'invalid_reply':
            return value
    except (ValueError, TypeError):
        pass
    return dict(failure(UNCERTAIN, 'selection_uncertain'), outcome_uncertain=True)
