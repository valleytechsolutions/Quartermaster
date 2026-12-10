"""Keep Gh0st's foreground app awake while its radios work, through the launcher-owned socket.

Only the awake message is used. Without hello, Gh0st keeps its normal pause/resume behavior for a stock app.
The protocol is documented in CardPuterZeroOS/docs/apps.md; its shell accepts awake independently of hello.
"""

from contextlib import contextmanager
import os
import socket

ENV = "GH0ST_SHELL_FD"
FLAGS = getattr(socket, "MSG_NOSIGNAL", 0) | getattr(socket, "MSG_DONTWAIT", 0)


def inherited(environ):
    """The connected local packet socket the launcher handed us, or None. Invalid descriptors stay untouched."""
    value = environ.get(ENV, "")
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or len(value) > 10:
        return None
    fd = int(value)
    if fd < 3 or fd > 2 ** 31 - 1:
        return None
    sock = None
    try:
        sock = socket.socket(fileno=fd)
        if sock.family != socket.AF_UNIX or sock.type not in (socket.SOCK_SEQPACKET, socket.SOCK_DGRAM):
            sock.detach()
            return None
        sock.getpeername()
        return sock
    except OSError:
        if sock is not None:
            sock.detach()
        return None


class Awake:
    """One nonblocking packet per state change. A full socket is retried by the next UI step, never by a worker."""

    def __init__(self, environ=None):
        self.environ = os.environ if environ is None else environ
        self.sock = inherited(self.environ)
        self.sent = None
        if self.sock is not None:
            try:
                self.sock.set_inheritable(False)
                self.sock.setblocking(False)
            except OSError:
                self.close()
            else:
                # Children neither inherit the fd nor mistake its number for a descriptor of their own.
                self.environ.pop(ENV, None)

    def update(self, active):
        active = bool(active)
        if self.sock is None or self.sent == active:
            return
        try:
            # The shell's greeting and notices need no reply. Bound the drain even if the sender misbehaves.
            for _ in range(16):
                try:
                    message = self.sock.recv(8193)
                except BlockingIOError:
                    break
                if not message:
                    self.close()
                    return
            self.sock.send(b"awake\t1" if active else b"awake\t0", FLAGS)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self.close()
            return
        self.sent = active

    def close(self, preserve=False):
        """Release the hold. Only an in-place update keeps the fd for the next copy of Quartermaster."""
        sock, self.sock = self.sock, None
        if sock is None:
            return
        try:
            sock.send(b"awake\t0", FLAGS)
        except OSError:
            pass
        if preserve:
            fd = sock.detach()
            self.environ[ENV] = str(fd)
        else:
            fd = sock.fileno()
            sock.close()
            if self.environ.get(ENV) == str(fd):
                self.environ.pop(ENV, None)
        self.sent = None


@contextmanager
def across_exec(environ=None):
    """Let only the explicit self-update exec inherit the socket; a failed exec restores close-on-exec."""
    sock = inherited(os.environ if environ is None else environ)
    before = None
    if sock is not None:
        try:
            before = sock.get_inheritable()
            sock.set_inheritable(True)
        except OSError:
            sock.detach()
            sock = None
    try:
        yield
    finally:
        if sock is not None:
            try:
                sock.set_inheritable(before)
            finally:
                sock.detach()
