"""Session-owned, unprivileged Wardrive Go peripheral for host Wi-Fi sweeps."""
from collections import deque
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

MAC = re.compile(r'(?:[0-9A-F]{2}:){5}[0-9A-F]{2}')
MAX_ROWS = 256
BACKLOG_LIMIT = 512
MAX_AGE = 25
LIVE_PATH_ENV = 'QUARTERMASTER_WARDIVEGO_LIVE'
OWNER_PID_ENV = 'QUARTERMASTER_WARDIVEGO_PARENT'


def write_snapshot(path, data):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            tmp = Path(stream.name)
            json.dump(data, stream, allow_nan=False)
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def relay_rows(networks, bands, min_rssi, hidden, ignore_macs, ignore_names):
    rows = []
    seen = set()
    for net in networks:
        try:
            mac = net['bssid'].upper()
            name = net['ssid']
            band = net['band']
            frequency, channel = net['frequency'], net['channel']
            signal = float(net['rssi'])
            caps = net['capabilities']
            if not isinstance(name, str) or len(name) > 32 or not isinstance(caps, str) or len(caps) > 256 or not MAC.fullmatch(mac):
                continue
            if not (2400 <= frequency < 2500 if band == '2.4' else band == '5' and 4900 <= frequency < 5925):
                continue
            if (bands and band not in bands) or not (max(-127, min_rssi) <= signal <= 0):
                continue
            if not isinstance(channel, int) or not 1 <= channel <= 196:
                continue
            if (not name and not hidden) or mac in ignore_macs or name in ignore_names or (mac, frequency) in seen:
                continue
            if name.lower().endswith('_nomap'):
                continue
            seen.add((mac, frequency))
            rows.append(dict(MAC=mac, SSID=name, Frequency=frequency, Channel=channel,
                             RSSI=round(signal), AuthMode=caps, Type='WIFI'))
            if len(rows) == MAX_ROWS:
                break
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            continue
    return rows


class Relay:
    """Serialize worker lifetimes without waiting for Bluetooth on the caller's thread."""

    def __init__(self):
        self._changed = threading.Condition()
        self._writer = threading.Lock()
        self._backlog = deque(maxlen=BACKLOG_LIMIT)
        self._backlog_path = None
        self._next_row = 0
        self._thread = None
        self._enabled = False
        self._revision = 0
        self._status = 'Off'
        self._snapshot = None

    @property
    def status(self):
        with self._changed:
            return self._status

    @property
    def snapshot(self):
        with self._changed:
            return self._snapshot

    @property
    def running(self):
        return self.snapshot is not None

    def command(self):
        return [sys.executable, '-I', str(Path(__file__).with_name('wardrivego_ble.py'))]

    def set_enabled(self, enabled):
        with self._changed:
            if enabled == self._enabled and self._status != 'Unavailable':
                return
            self._enabled = enabled
            self._revision += 1
            self._snapshot = None  # Stop accepting sweeps before asynchronous teardown.
            self._status = 'Starting' if enabled else 'Stopping' if self._thread else 'Off'
            if enabled and self._thread is None:
                self._thread = threading.Thread(target=self._supervise, name='wardrive-go', daemon=True)
                try:
                    self._thread.start()
                except RuntimeError:
                    self._thread, self._status = None, 'Unavailable'
            self._changed.notify_all()

    def stop(self):
        self.set_enabled(False)

    def wait(self, timeout=None):
        with self._changed:
            return self._changed.wait_for(lambda: self._thread is None, timeout)

    def _supervise(self):
        while True:
            with self._changed:
                revision = self._revision
                if not self._enabled:
                    self._finish('Off')
                    return
            try:
                self._run(revision)
            except (OSError, ValueError):
                # Relay failure must not stop or block the wardrive.
                pass
            with self._changed:
                if self._revision == revision:
                    self._finish('Unavailable')
                    return
                # A menu toggle occurred during startup or teardown. Start only after
                # the previous process and its private runtime have been cleaned up.

    def _finish(self, status):
        self._snapshot, self._thread, self._status = None, None, status
        self._changed.notify_all()

    def _run(self, revision):
        with tempfile.TemporaryDirectory(prefix='quartermaster-wardrivego-',
                                         dir=os.environ.get('XDG_RUNTIME_DIR') or None) as directory:
            snapshot = Path(directory) / 'live.json'
            ready = snapshot.with_name('ready')
            env = dict(os.environ, **{LIVE_PATH_ENV: str(snapshot), OWNER_PID_ENV: str(os.getpid())})
            with snapshot.with_name('worker.log').open('wb') as log:
                process = subprocess.Popen(self.command(), env=env, stdin=subprocess.DEVNULL,
                                           stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 3
                started = False
                while process.poll() is None:
                    started = started or ready.is_file()
                    with self._changed:
                        if revision != self._revision:
                            break
                        if started:
                            self._snapshot, self._status = snapshot, 'On'
                        elif time.monotonic() >= deadline:
                            break
                        self._changed.wait(.2 if started else .05)
            finally:
                with self._changed:
                    self._snapshot = None
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()

    def publish(self, networks, **filters):
        snapshot = self.snapshot
        if snapshot is None:
            return
        rows = relay_rows(networks, **filters)
        if not rows:
            return
        with self._writer:
            if snapshot != self.snapshot:
                return
            if snapshot != self._backlog_path:
                self._backlog.clear()
                self._backlog_path, self._next_row = snapshot, 0
            now = time.monotonic()
            while self._backlog and now - self._backlog[0][0] > MAX_AGE:
                self._backlog.popleft()
            self._backlog.extend((now, row) for row in rows)
            self._next_row += len(rows)
            try:
                write_snapshot(snapshot, {'first': self._next_row - len(self._backlog),
                                          'rows': list(self._backlog)})
            except OSError:
                if snapshot == self.snapshot:
                    raise
