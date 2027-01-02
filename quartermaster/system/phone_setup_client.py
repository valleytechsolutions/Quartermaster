"""Ask the OS to run one fixed setup helper; its pipes never contain account keys."""

import ipaddress
import json
import math
import os
from pathlib import Path
import queue
import re
import select
import subprocess
import threading
import time

ROOTS = (Path('/usr/share/APPLaunch/apps/quartermaster'), Path('/usr/lib/quartermaster/app'))
CLOSE_SECONDS, SECONDS = 45, 900
PROTOCOL = 2
_launch_lock = threading.Lock()

# Executed by the trusted OS interpreter before ANY installed helper code. Keep
# this standalone: importing the application here would cross the trust boundary.
BOOTSTRAP = '''"Quartermaster phone setup Wi-Fi";
import os, stat, sys
def fail():
    raise SystemExit(78)
if os.geteuid() != 0:
    fail()
try:
    with open('/proc/self/uid_map', 'r') as mapping:
        if mapping.read().split() != ['0', '0', '4294967295']:
            fail()
except OSError:
    fail()
path = HELPER_PATH
def snapshot(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
opened = []
try:
    parent = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    opened.append(parent)
    for component in path.split('/')[1:-1]:
        info = os.fstat(parent)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            fail()
        parent = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        opened.append(parent)
    info = os.fstat(parent)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        fail()
    fd = os.open(path.rsplit('/', 1)[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    opened.append(fd)
    before = os.fstat(fd)
    if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_mode & 0o022
            or before.st_nlink != 1 or not 1 <= before.st_size <= 131072):
        fail()
    source = b''
    while len(source) <= 131072:
        chunk = os.read(fd, min(8192, 131073 - len(source)))
        if not chunk:
            break
        source += chunk
    if len(source) != before.st_size or snapshot(before) != snapshot(os.fstat(fd)):
        fail()
except OSError:
    fail()
finally:
    for fd in reversed(opened):
        os.close(fd)
sys.argv = [path]
exec(compile(source, path, 'exec'), {'__name__': '__main__', '__file__': path})
'''


class Refused(RuntimeError):
    pass


def clock():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def installed_root():
    here = Path(__file__).absolute()
    return next((root for root in ROOTS if here == root / 'quartermaster/system/phone_setup_client.py'), None)


def command(root):
    if root not in ROOTS:
        raise Refused('The installed phone setup helper is unavailable. Use the same-network page.')
    helper = str(root / 'tools/phone_setup_network.py')
    source = BOOTSTRAP.replace('HELPER_PATH', repr(helper))
    return ['/usr/bin/sudo', '-n', '/usr/bin/python3', '-I', '-B', '-c', source]


class Network:
    """Finite trusted/start/ready/serving/closing/closed exchange with bounded pipes."""
    def __init__(self, launcher=subprocess.Popen, root=installed_root, now=clock):
        self.launcher, self.root, self.clock = launcher, root, now
        self.proc = None
        self.address = self.ssid = self.password = ''
        self.expires = 0
        self.outcome, self.error = 'unchanged', ''
        self.events = queue.Queue(maxsize=8)
        self.bad = threading.Event()
        self.read_done = threading.Event()
        self.withdrawn = threading.Event()
        self.on_withdraw = lambda: None
        self.finished = threading.Event()
        self.start_sent = self.ready = self.serving = self.terminal = False
        self.pending_cleanup = False
        self.last_keep = 0
        self._owns_launch = False
        self.readers = []

    def _read(self):
        buffer = b''
        phase = 'trusted'
        try:
            while True:
                data = self.proc.stdout.read(128)
                if not data:
                    if buffer:
                        raise ValueError('truncated frame')
                    return
                buffer += data
                if len(buffer) > 2048:
                    raise ValueError('frame')
                while b'\n' in buffer:
                    line, buffer = buffer.split(b'\n', 1)
                    if len(line) > 1024:
                        raise ValueError('frame')
                    frame = json.loads(line)
                    if type(frame) is not dict or type(frame.get('protocol')) is not int or frame['protocol'] != PROTOCOL:
                        raise ValueError('protocol')
                    state = frame.get('state')
                    allowed = {'trusted': ('trusted',), 'ready': ('ready', 'closing'),
                               'serving': ('serving', 'closing'), 'closing': ('closing',),
                               'closed': ('closed',), 'done': ()}
                    if state not in allowed[phase]:
                        raise ValueError('phase')
                    phase = {'trusted': 'ready', 'ready': 'serving', 'serving': 'closing',
                             'closing': 'closed', 'closed': 'done'}[state]
                    if state == 'closing':
                        if (set(frame) != {'protocol', 'state', 'error'} or type(frame['error']) is not str
                                or len(frame['error']) > 220 or any(not c.isprintable() for c in frame['error'])):
                            raise ValueError('closing')
                        self.error = frame['error']
                        self._withdraw()
                    self.events.put_nowait(frame)
        except Exception:
            self.bad.set()
        finally:
            self._withdraw()
            self.read_done.set()

    def _withdraw(self):
        self.ready = self.serving = False
        if not self.withdrawn.is_set():
            self.withdrawn.set()
            try:
                self.on_withdraw()
            except Exception:
                self.bad.set()

    def _stderr(self):
        count = 0
        try:
            while data := self.proc.stderr.read(1024):
                count += len(data)
                if count > 65536:
                    self.bad.set()
        except Exception:
            self.bad.set()

    def _send(self, word):
        data = (word + '\n').encode('ascii')
        deadline = self.clock() + 1
        fd = self.proc.stdin.fileno()
        os.set_blocking(fd, False)
        while data and self.clock() < deadline:
            if select.select([], [fd], [], 0.1)[1]:
                try:
                    data = data[os.write(fd, data):]
                except BlockingIOError:
                    pass
        if data:
            raise Refused('The setup helper stopped responding. Close setup and check Home Wi-Fi.')

    def _next(self, timeout=0.1):
        if self.bad.is_set():
            raise Refused('The setup helper returned an invalid response. Close setup and check Home Wi-Fi.')
        try:
            frame = self.events.get(timeout=timeout)
        except queue.Empty:
            return None
        if frame.get('state') == 'closed':
            if (set(frame) != {'protocol', 'state', 'outcome', 'error'} or self.terminal or
                    frame['outcome'] not in ('unchanged', 'restored', 'disconnected', 'superseded', 'unconfirmed') or
                    type(frame['error']) is not str or len(frame['error']) > 220 or
                    any(not char.isprintable() for char in frame['error'])):
                raise Refused('The setup helper returned an invalid completion result.')
            self.outcome, self.error, self.terminal = frame['outcome'], frame['error'], True
        return frame

    def _failure(self):
        self.read_done.wait(1)  # An exited child can still have buffered replies.
        if self.bad.is_set():
            return Refused('The setup helper returned an invalid response. Close setup and check Home Wi-Fi.')
        if self.proc.returncode == 78:
            return Refused('The installed setup helper is not trusted. Reinstall the package.')
        if self.proc.returncode == 75:
            return Refused('Another phone setup session is already active. Close it first.')
        if self.proc.returncode == 2:
            return Refused('The setup helper could not initialize. Use the same-network page.')
        return Refused('System authorization was denied or is unavailable. Use the same-network page.')

    def _drain(self):
        while self._next(timeout=0) is not None:
            pass

    def _reap(self):
        try:
            self.proc.wait()
        finally:
            for reader in self.readers:
                if reader.ident is not None:
                    reader.join(1)
            if self.start_sent:
                try:
                    self._drain()
                except Exception:
                    self.bad.set()
                if self.bad.is_set() or not self.terminal or not self.read_done.is_set():
                    self.outcome = 'unconfirmed'
            for pipe in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                try:
                    pipe.close()
                except Exception:
                    pass
            self.finished.set()
            if self._owns_launch:
                self._owns_launch = False
                _launch_lock.release()

    def start(self, cancelled):
        if cancelled.is_set():
            return
        args = command(self.root())
        if not _launch_lock.acquire(blocking=False):
            raise Refused('Wait for the previous system authorization or setup cleanup to finish.')
        self._owns_launch = True
        try:
            self.proc = self.launcher(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     bufsize=0, close_fds=True, cwd='/',
                                     env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'})
            self.readers = [threading.Thread(target=self._read, daemon=True, name='setup-replies'),
                            threading.Thread(target=self._stderr, daemon=True, name='setup-errors')]
            for reader in self.readers:
                reader.start()
            # Consent may freeze the app for several per-answer timeouts. No
            # activation is queued until a validated helper asks for fresh start.
            while not cancelled.is_set():
                frame = self._next()
                if frame is not None:
                    if frame != {'protocol': PROTOCOL, 'state': 'trusted'}:
                        raise Refused('The setup helper protocol is incompatible. Reinstall the package.')
                    break
                if self.proc.poll() is not None:
                    raise self._failure()
            if cancelled.is_set():
                return
            if self.withdrawn.is_set():
                if self.bad.is_set():
                    raise Refused('The setup helper returned an invalid response. Close setup and check Home Wi-Fi.')
                raise Refused(self.error or 'The setup helper stopped before Wi-Fi startup.')
            self._send('start')
            self.start_sent = True
            deadline = self.clock() + 60
            while not cancelled.is_set() and self.clock() < deadline:
                self._keep()
                frame = self._next()
                if frame is None:
                    if self.proc.poll() is not None:
                        raise Refused('The setup helper stopped during Wi-Fi startup. Check Home Wi-Fi.')
                    continue
                if self.terminal or frame['state'] == 'closing':
                    raise Refused(self.error or 'Setup Wi-Fi did not start. Use the same-network page.')
                if (set(frame) != {'protocol', 'state', 'ssid', 'password', 'address', 'expires'} or
                        frame['state'] != 'ready' or not isinstance(frame['ssid'], str) or
                        not re.fullmatch(r'Quartermaster-[0-9A-F]{4}', frame['ssid']) or
                        not isinstance(frame['password'], str) or not re.fullmatch(r'[0-9a-f]{12}', frame['password']) or
                        type(frame['address']) is not str or
                        type(frame['expires']) not in (int, float) or not math.isfinite(frame['expires']) or
                        not self.clock() < frame['expires'] <= self.clock() + SECONDS + 1):
                    raise Refused('The setup helper returned invalid network details.')
                address = ipaddress.IPv4Address(frame['address'])
                if address.is_unspecified or address.is_loopback or address.is_link_local or address.is_multicast:
                    raise Refused('The setup helper returned an invalid address.')
                self.ssid, self.password, self.address, self.expires = frame['ssid'], frame['password'], str(address), frame['expires']
                self.ready = True
                return
            if not cancelled.is_set():
                raise Refused('Setup Wi-Fi activation or DHCP timed out. Check Home Wi-Fi.')
        except BaseException:
            if self.proc is None and self._owns_launch:
                self._owns_launch = False
                _launch_lock.release()
            raise

    def _keep(self):
        if self.clock() - self.last_keep >= 1:
            self._send('keep')
            self.last_keep = self.clock()

    def confirm_ready(self):
        if self.withdrawn.is_set():
            raise Refused(self.error or 'The setup network changed before the page was ready.')
        self._send('serve')
        deadline = min(self.expires, self.clock() + 5)
        while self.clock() < deadline:
            self._keep()
            frame = self._next()
            if frame is None:
                continue
            if frame != {'protocol': PROTOCOL, 'state': 'serving'} or self.withdrawn.is_set():
                raise Refused(self.error or 'The setup network changed before the page was ready.')
            self.serving = True
            return True
        raise Refused('Setup Wi-Fi did not confirm the page. Check Home Wi-Fi.')

    def intact(self):
        try:
            self._drain()
            if self.withdrawn.is_set() or not self.serving or self.clock() >= self.expires or self.proc.poll() is not None:
                return False
            self._keep()
            return True
        except Exception:
            self._withdraw()
            return False

    def close(self):
        self._withdraw()
        if self.proc is None:
            self.finished.set()
            return True
        try:
            if self.start_sent:
                deadline = self.clock() + CLOSE_SECONDS + 5
                self._drain()
                if not self.terminal and not self.read_done.is_set() and self.proc.poll() is None:
                    try:
                        self._send('close')
                    except Exception:
                        pass  # A broken final write must not discard queued completion.
                while not self.terminal and self.clock() < deadline:
                    self._next(timeout=min(.1, max(0, deadline - self.clock())))
                    if self.read_done.is_set() and self.events.empty():
                        break
                if not self.terminal:
                    self.outcome = 'unconfirmed'
            # Keep the sudo shim/control connection alive until the terminal
            # record. Closing stdin is distinct from killing that broker client.
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.pending_cleanup = self.start_sent
                threading.Thread(target=self._reap, daemon=True, name='setup-reaper').start()
                return not self.start_sent
            self._reap()
            return self.outcome != 'unconfirmed'
        except Exception:
            self.outcome = 'unconfirmed' if self.start_sent else 'unchanged'
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            self.pending_cleanup = self.start_sent
            threading.Thread(target=self._reap, daemon=True, name='setup-reaper').start()
            return not self.start_sent
