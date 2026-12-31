"""Bounded Bluetooth health policy and shareable measurements, without radio operations."""

import math
from threading import Lock
import time


QUIET_SECONDS = 60.0
RESTART_COOLDOWN = 300.0
RESTART_LIMIT = 3
HEALTH_STATES = frozenset({"idle", "listening", "quiet", "restarting", "restart_failed", "limited", "stopped"})


def snapshot(found):
    """Allow only fixed health states and finite counters into support reports."""
    if (not isinstance(found, dict) or not isinstance(found.get("state"), str)
            or found["state"] not in HEALTH_STATES):
        return None
    out = {"state": found["state"]}
    for key in ("restarts", "failed_restarts"):
        value = found.get(key)
        if type(value) is not int or not 0 <= value <= RESTART_LIMIT:
            return None
        out[key] = value
    if out["failed_restarts"] > out["restarts"]:
        return None
    quiet = found.get("quiet_seconds")
    if type(quiet) not in (int, float) or not 0 <= quiet <= 1e9 or not math.isfinite(quiet):
        return None
    out["quiet_seconds"] = round(quiet, 3)
    if type(found.get("discovery_active")) is bool:
        out["discovery_active"] = found["discovery_active"]
    return out


class DiscoveryHealth:
    """Allow a few own-session renewals without retaining observations or resetting radios.

    The scanner starts one external session with begin() and ends it with close().
    Reopening its own discovery connection must not close this policy. Only the
    existing observation deduplicator may call observed(); cached snapshots and
    successful discovery calls are not evidence of reception.
    """

    def __init__(self, *, clock=time.monotonic, active=lambda: True):
        self._clock = clock
        self._active = active
        self._lock = Lock()
        self._identity = None
        self._opened = False
        self._closed = False
        self._quiet_since = None
        self._quiet_attempted = False
        self._last_restart = None
        self._pending = False
        self._failed = False
        self._restarts = 0
        self._failed_restarts = 0

    def begin(self, identity):
        """Begin once per scanner session; reconnects preserve the budget and cooldown."""
        with self._lock:
            if not self._active():
                return False
            now = self._clock()
            if not self._opened:
                self._opened = True
                self._closed = False
                self._quiet_since = now
                self._quiet_attempted = False
                self._last_restart = None
                self._pending = self._failed = False
                self._restarts = self._failed_restarts = 0
            elif identity != self._identity:
                # A changed selection needs its own observation baseline, but a
                # reconnect or hotplug must not replenish the session's budget.
                self._quiet_since = now
                self._quiet_attempted = False
                self._pending = self._failed = False
            self._identity = identity
            return True

    def observed(self):
        """Note fresh reception admitted by the caller's existing deduplicator."""
        with self._lock:
            if self._opened and self._active() and not self._pending:
                self._quiet_since = self._clock()
                self._quiet_attempted = False
                self._failed = False

    def quiet_due(self):
        """Consume one bounded renewal attempt for this quiet stretch, if eligible."""
        with self._lock:
            if (not self._opened or not self._active() or self._pending or self._quiet_attempted
                    or self._restarts >= RESTART_LIMIT):
                return False
            now = self._clock()
            if now - self._quiet_since < QUIET_SECONDS:
                return False
            if self._last_restart is not None and now - self._last_restart < RESTART_COOLDOWN:
                return False
            self._quiet_attempted = self._pending = True
            self._failed = False
            self._last_restart = now
            self._restarts += 1
            return True

    def restarted(self, success):
        """Record the result once; successful renewal does not establish reception."""
        with self._lock:
            if not self._opened or not self._pending:
                return
            self._pending = False
            self._failed = not bool(success)
            if self._failed:
                self._failed_restarts += 1

    def status(self):
        """Return fixed state names and numeric diagnostics without device details."""
        with self._lock:
            quiet = max(0.0, self._clock() - self._quiet_since) if self._opened else 0.0
            if not self._opened:
                state = "stopped" if self._closed else "idle"
            elif not self._active():
                state = "stopped"
            elif self._pending:
                state = "restarting"
            elif self._failed:
                state = "restart_failed"
            elif quiet >= QUIET_SECONDS:
                state = "limited" if self._restarts >= RESTART_LIMIT else "quiet"
            else:
                state = "listening"
            return {"state": state, "quiet_seconds": quiet, "restarts": self._restarts,
                    "failed_restarts": self._failed_restarts}

    def close(self):
        """End the external session while retaining its bounded diagnostic counts."""
        with self._lock:
            self._opened = False
            self._closed = True
            self._identity = self._quiet_since = None
            self._pending = False
