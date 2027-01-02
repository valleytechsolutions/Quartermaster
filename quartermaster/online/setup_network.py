"""Coordinate the protected setup network and its unprivileged HTTP page."""

import threading

from quartermaster.system import ownership
from quartermaster.system.phone_setup_client import CLOSE_SECONDS, SECONDS, Network, Refused, clock

UNCONFIRMED = "Wi-Fi restoration is unconfirmed. Check Home Wi-Fi before continuing."


def wifi_qr(ssid, password):
    """Escape Wi-Fi QR delimiters separately from URL encoding."""
    def escape(value):
        return "".join("\\" + ch if ch in '\\;,:"' else ch for ch in value)
    return "WIFI:T:WPA;S:%s;P:%s;;" % (escape(ssid), escape(password))


class Session:
    def __init__(self, server_factory, network=None, now=clock, on_done=None):
        self.network = network or Network()
        self.server_factory, self.clock = server_factory, now
        self.on_done = on_done or (lambda error: None)
        self.server = None
        self._cleanup_unconfirmed = False
        self.state, self.error = "starting", ""
        self.cancelled = threading.Event()
        self.thread = None
        self.claimed = False
        self.network.on_withdraw = self._withdraw

    @property
    def error(self):
        if self._cleanup_unconfirmed:
            return (self._error + " " if self._error else "") + UNCONFIRMED
        return self._error

    @error.setter
    def error(self, value):
        self._error = value

    def _withdraw(self):
        # Called by the pipe reader: invalidate immediately, never wait for HTTP
        # shutdown here because the reader must keep consuming the cleanup ack.
        self.state = "closing"
        server = self.server
        if server is not None:
            with server.lock:
                server.closed = True

    def start(self):
        ownership.claim_exclusive("phone setup")
        self.claimed = True
        try:
            self.thread = threading.Thread(target=self._run, daemon=True, name="phone-setup")
            self.thread.start()
        except BaseException:
            self._release()
            raise
        return self

    def _release(self):
        if self.claimed:
            self.claimed = False
            ownership.release("phone setup")

    def _finished(self):
        self._release()
        self.state = "closed"
        self.on_done(self.error)

    def _wait_cleanup(self):
        self.network.finished.wait()
        if (getattr(self.network, "terminal", False) and
                self.network.outcome in ("unchanged", "restored", "disconnected", "superseded")):
            self._cleanup_unconfirmed = False
        self._finished()

    def _run(self):
        try:
            self.network.start(self.cancelled)
            if self.cancelled.is_set():
                return
            server = self.server_factory()
            server.host, server.local_only = self.network.address, True
            server.clock = self.clock
            server.expires = min(self.clock() + SECONDS, getattr(self.network, "expires", self.clock() + SECONDS))
            self.server = server
            server.start()
            if self.cancelled.is_set():
                return
            confirm = getattr(self.network, "confirm_ready", self.network.intact)
            if not confirm() or self.cancelled.is_set() or server.expired:
                raise Refused("The setup network changed before the page was ready.")
            self.state = "ready"
            while not self.cancelled.wait(0.25):
                if not self.network.intact() or server.expired:
                    self.error = getattr(self.network, "error", "") or (
                        "Setup expired. Reopen it for a new network and PIN." if self.clock() >= server.expires else
                        "Wi-Fi changed. Close setup and check Home Wi-Fi.")
                    break
        except Refused as exc:
            self.error = str(exc)
        except Exception:
            self.error = "Setup Wi-Fi could not start. Use the same-network page or try again."
        finally:
            self.state = "closing"
            try:
                server = self.server
                if server is not None:
                    try:
                        server.stop()
                    except Exception:
                        self.error = "The setup page could not close normally. Check Home Wi-Fi."
                    finally:
                        self.server = None
            finally:
                try:
                    if not self.network.close():
                        self._cleanup_unconfirmed = True
                except Exception:
                    self._cleanup_unconfirmed = True
                finally:
                    if getattr(self.network, "pending_cleanup", False):
                        threading.Thread(target=self._wait_cleanup, daemon=True, name="setup-cleanup").start()
                    else:
                        self._finished()

    def close(self):
        self.cancelled.set()
        server = self.server
        if server is not None:
            try:
                server.stop()
            except Exception:
                self.error = "The setup page could not close normally. Check Home Wi-Fi."

    def wait(self):
        if self.thread is not None:
            self.thread.join(CLOSE_SECONDS + 8)
        return self.state == "closed"
