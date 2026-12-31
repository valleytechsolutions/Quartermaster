"""Read the protected cap choice before any application header owner starts.

A remembered choice is explicit user intent, not hardware detection. This reader
never changes a pin or starts a helper. Missing preferences retain legacy behavior;
unverified preferences block header use while independent USB services remain usable.
"""
import hashlib
import json
import os
from pathlib import Path
import re

from quartermaster.system import cap_runtime_state as runtime

TOOL = 'quartermaster-cap-preference-v1'
DIRECTORY = '/var/lib/quartermaster/cap-preference'
RECORD = DIRECTORY + '/preference.json'
FIELDS = {'schema', 'tool', 'policy', 'transaction', 'phase', 'target_profile',
          'selected_boot', 'migration_receipt_sha256', 'migration_transaction',
          'baseline_sha256', 'original_sha256', 'overlay_sha256'}
REASON = 'Remembered cap selection is not verified. Check Switch cap before connecting.'


def _require(value):
    if not value:
        raise ValueError(REASON)


def _read(root, path, owner, *, limit, mode=None):
    runtime._trusted(root, path, owner, mode=mode)
    before = path.stat()
    _require(before.st_size <= limit)
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)), 'rb') as stream:
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    identity = lambda value: (value.st_dev, value.st_ino, value.st_mode, value.st_uid,
                              value.st_size, value.st_mtime_ns, value.st_ctime_ns)
    _require(len(data) <= limit and identity(before) == identity(after) == identity(path.stat()))
    return data


def read(root=Path('/'), owner=0):
    """Return the exact trusted record, None when absent, or raise on uncertainty."""
    root = Path(root).absolute()
    for name in ('/var', '/var/lib', '/var/lib/quartermaster', DIRECTORY):
        path = runtime._at(root, name)
        try:
            path.lstat()
        except FileNotFoundError:
            return None
        runtime._trusted(root, path, owner, directory=True, mode=0o755 if name == DIRECTORY else None)
    directory = runtime._at(root, DIRECTORY)
    _require({path.name for path in directory.iterdir()} <= {'lock', 'preference.json'})
    path = runtime._at(root, RECORD)
    if not os.path.lexists(path):
        return None
    def unique(pairs):
        value = {}
        for key, item in pairs:
            _require(key not in value)
            value[key] = item
        return value
    value = json.loads(_read(root, path, owner, limit=4096, mode=0o644), object_pairs_hook=unique)
    _require(type(value) is dict and set(value) == FIELDS)
    _require(type(value['schema']) is int and value['schema'] == 1 and value['tool'] == TOOL)
    _require(type(value['policy']) is int and value['policy'] == 1)
    _require(value['phase'] in ('preparing', 'selected') and value['target_profile'] in ('scout', 'lora'))
    for key in ('transaction', 'migration_transaction'):
        _require(type(value[key]) is str and re.fullmatch('[0-9a-f]{32}', value[key]) is not None)
    for key in ('migration_receipt_sha256', 'baseline_sha256', 'original_sha256', 'overlay_sha256'):
        _require(type(value[key]) is str and re.fullmatch('[0-9a-f]{64}', value[key]) is not None)
    _require(value['overlay_sha256'] == runtime.OVERLAY_SHA256)
    _require(type(value['selected_boot']) is str and
             re.fullmatch('[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', value['selected_boot']) is not None)
    return value


def status(root=Path('/'), owner=0):
    """Report whether startup needs a fresh owned runtime transaction this boot."""
    result = dict(preference_enabled=True, remembered_profile=None, startup_restore_needed=False,
                  preference_pending=True, preference_reason=REASON, blocked=True)
    try:
        root = Path(root).absolute()
        value = read(root, owner)
        if value is None:
            return None
        result.update(remembered_profile=value['target_profile'], preference_pending=value['phase'] != 'selected')
        if value['phase'] != 'selected':
            result['preference_reason'] = 'Cap selection was interrupted. Use this cap again in Switch cap to finish it.'
            return result
        baseline = _read(root, runtime._at(root, '/boot/firmware/config.txt'), owner, limit=1024 * 1024)
        _require(hashlib.sha256(baseline).hexdigest() == value['baseline_sha256'])
        current = runtime.status(root, owner)
        if current is not None and current['blocked']:
            result.update(preference_pending=True, preference_reason=current['reason'])
            return result
        ready = current is not None and current['runtime_profile'] == value['target_profile']
        result.update(startup_restore_needed=not ready, blocked=not ready, preference_pending=False,
                      preference_reason=('Remembered cap host profile is ready; check the fitted cap separately.' if ready else
                                         'Confirm the fitted cap with Use this cap before using the header.'))
        return result
    except (OSError, ValueError, TypeError, KeyError):
        return result
