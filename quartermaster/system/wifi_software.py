"""Bounded, cached software facts for Wi-Fi support reports.

Only fixed read-only metadata commands and file reads are used. Package and
helper-file versions describe installed files, not firmware loaded into a radio
or a helper process that may still be running an older version.
"""

import hashlib
from pathlib import Path
import re
import subprocess
import threading
import time


PACKAGES = ('quartermaster', 'quartermaster-pi', 'iw', 'firmware-mediatek',
            'wireless-regdb', 'gh0st-wifi')
# Both Debian package targets install the helper in this shared namespace.
# Keep its report key independent of the installed application's platform.
HELPERS = ('quartermaster',)
CACHE_SECONDS = 300.0
QUERY_TIMEOUT = 2.0
MAX_OUTPUT = 16384
MAX_HELPER = 512 * 1024
VERSION = re.compile(r'[0-9][A-Za-z0-9.+:~_-]{0,95}\Z')
OS_ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,31}\Z')


def unknown():
    return {'state': 'unknown', 'os': {}, 'iw': {}, 'packages': {}, 'installed_helpers': {}}


def checked(value):
    """An export allowlist; malformed or extra fields cannot enter the report."""
    result = unknown()
    if not isinstance(value, dict):
        return result
    os_info = value.get('os')
    if isinstance(os_info, dict):
        for key, pattern in (('id', OS_ID), ('version', VERSION)):
            text = os_info.get(key)
            if isinstance(text, str) and pattern.fullmatch(text):
                result['os'][key] = text
    iw = value.get('iw')
    if isinstance(iw, dict) and isinstance(iw.get('version'), str) and VERSION.fullmatch(iw['version']):
        result['iw']['version'] = iw['version']
    packages = value.get('packages')
    if isinstance(packages, dict):
        for name in PACKAGES:
            version = packages.get(name)
            if isinstance(version, str) and VERSION.fullmatch(version):
                result['packages'][name] = version
    helpers = value.get('installed_helpers')
    if isinstance(helpers, dict):
        for name in HELPERS:
            helper = helpers.get(name)
            if not isinstance(helper, dict):
                continue
            protocol, digest = helper.get('protocol'), helper.get('sha256')
            if type(protocol) is int and 1 <= protocol <= 1000 and isinstance(digest, str) and re.fullmatch('[0-9a-f]{64}', digest):
                result['installed_helpers'][name] = {'protocol': protocol, 'sha256': digest}
    present = sum(bool(result[key]) for key in ('os', 'iw', 'packages', 'installed_helpers'))
    result['state'] = 'known' if present == 4 else 'partial' if present else 'unknown'
    return result


def _read(path, limit):
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('Oversized software metadata')
    return raw


def read(*, root=Path('/'), runner=subprocess.run):
    """Read a fixed metadata set; all failures leave that component unknown."""
    result = unknown()
    root = Path(root)
    try:
        entries = {}
        for line in _read(root / 'etc/os-release', MAX_OUTPUT).decode('utf-8').splitlines():
            if '=' in line:
                key, value = line.split('=', 1)
                if key in ('ID', 'VERSION_ID'):
                    if key in entries:
                        raise ValueError('Repeated OS field')
                    entries[key] = value.strip('"\'')
        result['os'] = {'id': entries.get('ID'), 'version': entries.get('VERSION_ID')}
    except (OSError, ValueError):
        pass
    commands = (
        ('iw', ['iw', '--version']),
        ('packages', ['dpkg-query', '-W', '-f=${binary:Package}\t${Version}\t${db:Status-Status}\n', *PACKAGES]),
    )
    for kind, command in commands:
        try:
            process = runner(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=QUERY_TIMEOUT, check=False,
                             env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'}, close_fds=True)
            if type(process.stdout) is not bytes or len(process.stdout) > MAX_OUTPUT:
                continue
            text = process.stdout.decode('utf-8')
            if kind == 'iw' and process.returncode == 0:
                match = re.fullmatch(r'iw version ([^\s]+)\s*', text)
                if match:
                    result['iw'] = {'version': match[1]}
            elif kind == 'packages' and process.returncode in (0, 1):
                # dpkg-query can return 1 for absent alternative packages while
                # still reporting the installed ones. Absence is not inferred.
                versions = {}
                for line in text.splitlines():
                    parts = line.split('\t')
                    if len(parts) != 3:
                        raise ValueError('Unexpected package metadata')
                    name, version, state = parts
                    name = name.split(':', 1)[0]
                    if name not in PACKAGES or name in versions:
                        raise ValueError('Unexpected package name')
                    if state == 'installed':
                        versions[name] = version
                result['packages'] = versions
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    for name in HELPERS:
        try:
            raw = _read(root / ('usr/lib/' + name + '/radiod.py'), MAX_HELPER)
            versions = re.findall(rb'^VERSION = ([0-9]+)\r?$', raw, flags=re.MULTILINE)
            if len(versions) == 1:
                result['installed_helpers'][name] = {'protocol': int(versions[0]), 'sha256': hashlib.sha256(raw).hexdigest()}
        except (OSError, ValueError):
            pass
    return checked(result)


class SoftwareCache:
    """One off-screen read at a time, with bounded calls and no stale success."""

    def __init__(self, *, reader=None, clock=time.monotonic, thread_factory=threading.Thread):
        self.reader, self.clock, self.thread_factory = reader, clock, thread_factory
        self.lock = threading.Lock()
        self.requested = self.completed = None
        self.running = False
        self.value = unknown()

    def _read(self):
        try:
            value = checked((self.reader or read)())
        except Exception:
            value = unknown()
        with self.lock:
            self.value, self.completed, self.running = value, self.clock(), False

    def snapshot(self):
        now = self.clock()
        with self.lock:
            if not self.running and (self.requested is None or now - self.requested >= CACHE_SECONDS):
                self.requested, self.running = now, True
                try:
                    self.thread_factory(target=self._read, daemon=True, name='wifi-software').start()
                except (RuntimeError, OSError):
                    self.value, self.completed, self.running = unknown(), None, False
            return checked(self.value) if self.completed is not None and 0 <= now - self.completed < CACHE_SECONDS else unknown()


_CACHE = SoftwareCache()


def snapshot():
    return _CACHE.snapshot()
