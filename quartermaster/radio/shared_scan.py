"""Exact frequency ownership with mode-specific visits inside each assigned share.

Receipts establish operational scheduling, not RF reception. Priority visits
cannot qualify a full share, and channel handoffs always expand before reducing.
Internal NetworkManager radios keep ordinary application scans and their
connection. Their independently controlled scans may overlap these shares and
never reserve frequencies or qualify a controlled ownership handoff.
"""
from dataclasses import dataclass
import math
import re
import statistics
import threading
import time

from quartermaster.radio import autoconnect, channel_priority, helper_client, managed_scan, selected_scan, work_plan
from quartermaster.system.scan_policy import visit_mode
from quartermaster.system.scan_status import SCAN_FAILURE_PHASES
from quartermaster.system.radio_choices import BANDS, frequency_band

MAX_PARTICIPANTS = 32
MAX_USB_SHARES = 6
FRESH_SECONDS = 45.0
TRANSITION_SECONDS = 120.0
MAX_RETIRED = 64
MAX_INCARNATIONS = 128
MAX_PHYSICAL_FAILURES = 3
MAX_TICKET_FAILURES = 3
RETRY_SECONDS = 5.0
RECOVERY_LIMIT = 3
RECOVERY_STABLE_SECONDS = 5.0
RECOVERY_BACKOFF = (10.0, 20.0, 40.0)
LATE_RETRY_SECONDS = 300.0      # after the quick attempts: rare enough not to disturb the other radios
MAX_LATE_RETRY_SECONDS = 1800.0
HEALTHY_SECONDS = 600.0         # sustained sharing ends an earlier fault's retry count
SERVICE_RETRY_SECONDS = 30.0    # NetworkManager did not answer: every radio waits for it, none is at fault
SERVICE_HEALTHY_SECONDS = 60.0  # clears a failure that other radios had within SERVICE_TOGETHER_SECONDS
SERVICE_TOGETHER_SECONDS = 30.0
STALL_FAILURES = 2
STALL_RECOVERY_LIMIT = 2
STALL_RECOVERY_SECONDS = 60.0
BALANCE_SAMPLES = 16
BALANCE_MIN_SAMPLES = 8
BALANCE_SAMPLE_SECONDS = 180.0
BALANCE_STABLE_SECONDS = 120.0
BALANCE_CHECK_SECONDS = 30.0
BALANCE_INTERVAL = 180.0
BALANCE_LIMIT = 3
BALANCE_SPREAD = 0.20
BALANCE_GAIN = 0.10
BALANCE_MIN_GAIN_MS = 200.0
BALANCE_HORIZON = 180.0
_RETIREMENTS = {
    "Shared channels are no longer enabled; restoring ordinary scans": ("scope-changed", True),
    "Channel sharing did not complete; restoring ordinary scans": ("handoff-timeout", True),
    "Node channel ownership expired during handoff; restoring ordinary scans": ("node-expired", True),
    "Node channel handoff expired; restoring ordinary scans": ("node-expired", True),
    "USB channel receipt expired during handoff; restoring ordinary scans": ("scan-failed", True),
    "Node channel handoff was refused; restoring ordinary scans": ("plan-rejected", False),
    "Node channel plan was rejected; restoring ordinary scans": ("plan-rejected", False),
    "Node channel status was invalid; restoring ordinary scans": ("invalid-receipt", False),
    "Adapter inventory is unavailable; restoring ordinary scans": ("inventory-unavailable", False),
    "Channel assignments could not be validated; restoring ordinary scans": ("invalid-plan", False),
    "Invalid shared scan receipt; restoring ordinary scans": ("invalid-receipt", False),
    "The recording owner changed; restoring ordinary scans": ("owner-changed", False),
    "Node channel ownership repeatedly expired; restoring ordinary scans": ("retry-exhausted", False),
}
_NODE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,96}\Z")


def _frequencies(value):
    if not isinstance(value, (list, tuple, set, frozenset)) or len(value) > work_plan.MAX_FREQUENCIES:
        return None
    if any(type(f) is not int or not frequency_band(f) for f in value):
        return None
    return tuple(sorted(set(value)))


def _finite(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _fingerprint(adapter):
    if any(type(adapter.get(k)) not in (str, int, type(None)) for k in
           ("radio_id", "interface", "phy", "ifindex", "usb_id", "driver", "mac")):
        return None
    bands = adapter.get("bands")
    if not isinstance(bands, (list, tuple, set, frozenset)) or len(bands) > len(BANDS) or \
            any(type(b) is not str or b not in BANDS for b in bands):
        return None
    physical = _frequencies(adapter.get("freqs"))
    if physical is None:
        return None
    selected = adapter.get("scan_selection") if "scan_selection" in adapter else None
    if selected is not None and (not isinstance(selected, (list, tuple)) or not selected or
            any(type(b) is not str or b not in bands for b in selected) or len(set(selected)) != len(selected)):
        return None
    if "scan_selection" in adapter and selected is None:
        return None
    enabled = tuple(sorted(selected if selected is not None else bands))
    freqs = tuple(f for f in physical if frequency_band(f) in enabled)
    return (adapter.get("radio_id"), adapter.get("interface"), adapter.get("phy"), adapter.get("ifindex"),
            enabled, freqs, adapter.get("usb_id"), adapter.get("driver"), adapter.get("mac"),
            tuple(sorted(bands)), physical, None if selected is None else tuple(sorted(selected)))


def _incarnation(fingerprint):
    # Capability and saved-choice changes do not replenish a failed device's budget.
    return fingerprint[:4] + fingerprint[6:9]


def _attachment(fingerprint):
    """Only a confirmed kernel attachment can renew ordinary sharing admission."""
    phy, index = fingerprint[2:4]
    if isinstance(phy, str) and managed_scan.PHY.fullmatch(phy) and type(index) is int and index > 0:
        return phy, index
    return None


def _ordinary(adapter):
    out = dict(adapter)
    for key in ("scan_plan", "scan_observer", "shared_scan", "shared_generation", "shared_revision",
                "shared_request", "shared_request_kind", "shared_assigned_freqs", "scan_result_bands",
                "scan_execution_seconds"):
        out.pop(key, None)
    return out


class _Transition(managed_scan.Pending):
    """A known handoff boundary, not a failed physical scan."""
    shared_scan_pending = True


class _Paused:
    shared_scan_owner = True

    def prepare(self, adapter, halt):
        raise _Transition("This radio is paused until its scan ownership is safe")

    def close(self):
        pass

    def release(self, interface):
        pass

    def failed(self, adapter, exc):
        pass


@dataclass
class _Member:
    identity: str
    fingerprint: tuple
    original: dict
    plan: object = None
    current: tuple | None = None
    desired: tuple = ()
    revision: int = 0
    ready: bool = False
    cost_ms: float = 100.0
    receipt: tuple | None = None
    schedule: object = None
    schedule_epoch: tuple | None = None
    pending_request: tuple | None = None
    request_sequence: int = 0
    last_success: float | None = None
    recovery_required: bool = False
    pending_steady: bool = False
    cost_samples: tuple = ()
    ready_since: float | None = None


@dataclass
class _Stall:
    # The budget belongs to the recording's physical identity, not an iface or
    # lease. Incarnation fences evidence without replenishing that budget.
    incarnation: tuple
    failures: int = 0
    attempts: int = 0
    last_attempt: float | None = None
    state: str = "suspected"
    last_failure: str = ""
    last_failure_phase: str = ""


class _Share(selected_scan.Selection):
    shared_scan_owner = True

    def __init__(self, controller, member):
        self.controller, self.member = controller, member
        adapter = dict(member.original, scan_selection=list(member.fingerprint[4]))
        super().__init__(adapter, connect=controller.connect, proxy=controller.proxy_class,
                         clock=controller.clock, held=controller.held)

    def _ordinary_full(self, requested, capabilities):
        return False

    def _retry_admission(self, adapter, halt):
        controller, identity = self.controller, self.member.identity
        with controller.lock:
            # Preserve one preparatory lease at a time. Neither connection
            # waits on the helper while holding the controller lock.
            if controller._preparing_usb_locked():
                raise selected_scan.WaitingForHelper(managed_scan.Capacity.message)
            controller.retrying = self.member
        try:
            super().prepare(adapter, halt)
            with controller.lock:
                if (controller.waiting.get(identity) is self.member and not self.closed and
                        not controller.closed and not controller.retired and
                        not halt.is_set() and not controller._activity_stopped() and self.held(adapter["interface"])):
                    controller.members[identity] = controller.waiting.pop(identity)
                    controller._request_topology_locked()
                else:
                    self.close()
        finally:
            with controller.lock:
                controller.retrying = None
        # Re-enter through the normal full sweep and receipt boundary.
        raise _Transition("Preparing the selected adapter's shared channels")

    def prepare(self, adapter, halt):
        controller = self.controller
        if halt.is_set() or controller._activity_stopped():
            raise _Transition("Wi-Fi scans are stopping")
        if any(plan.proxy is not None and plan.proxy.state not in ("fallback", "restored")
               for plan in adapter.get("shared_selection_barriers", ())):
            raise _Transition("Previous selected scan ownership restoration pending")
        controller._tick()
        with controller.lock:
            if controller.closed or halt.is_set() or controller._activity_stopped():
                raise _Transition("Wi-Fi scans are stopping")
            if controller.retired:
                if self.proxy is not None and self.proxy.state not in ("fallback", "restored"):
                    raise _Transition("Shared scan ownership restoration pending")
                original = _ordinary(adapter)
                if "scan_selection" not in original:
                    return original
                raise _Transition("Selected adapter paused after channel sharing stopped")
            if _fingerprint(adapter) == self.member.fingerprint and controller._ordinary_fallback_locked(adapter):
                if self.proxy is not None and self.proxy.state not in ("fallback", "restored"):
                    raise _Transition("Shared scan ownership restoration pending")
                return _ordinary(adapter)
            waiting = controller.waiting.get(self.member.identity) is self.member
            if not waiting and controller.members.get(self.member.identity) is not self.member:
                raise _Transition("Shared scan ownership restoration pending")
            if _fingerprint(adapter) != self.member.fingerprint or self.closed:
                controller._request_topology_locked()
                raise _Transition("Shared scan ownership restoration pending")
            generation, revision, frequencies = controller.generation, self.member.revision, self.member.current
        if frequencies is None:
            if "scan_selection" in adapter:
                raise _Transition("Preparing the selected adapter's shared channels")
            return _ordinary(adapter)
        if not frequencies:
            # An existing lease can become idle after another receiver takes
            # this whole band. Power guard's undo must still reach its owner
            # at this boundary, without starting a lease or another scan.
            if controller.tuning_enabled and self.proxy is not None and not controller.tuning_wanted(self.member):
                self.proxy.set_tuning(False)
                self.proxy.apply_tuning_undo()
            return dict(adapter, scan_policy="shared-idle", scan_freqs=(), scan_bands=[])
        if self.proxy is None and not self.held(adapter["interface"]):
            if waiting or "scan_selection" in adapter:
                raise _Transition("Waiting for USB automatic connection protection")
            return _ordinary(adapter)
        selected = dict(adapter, scan_selection=list(self.requested))
        try:
            if waiting:
                return self._retry_admission(selected, halt)
            prepared = super().prepare(selected, halt)
        except selected_scan.WaitingForGuard as exc:
            raise _Transition(str(exc)) from None
        except selected_scan.WaitingForHelper:
            # Keep the scanner and its retry deadline, but exclude it from
            # staging and receipt timeouts. Repeated refusals must not keep
            # restarting the healthy radios' assignments.
            with controller.lock:
                if (not controller.closed and not controller.retired and
                        controller.members.get(self.member.identity) is self.member):
                    controller.waiting[self.member.identity] = controller.members.pop(self.member.identity)
                    controller._request_topology_locked()
                # An ordinary Auto sweep carries no shared receipt. Retry
                # through this same plan at the next eligible boundary.
                if not halt.is_set() and controller._waiting_auto_locked(self.member):
                    return _ordinary(adapter)
            raise
        controller._recover_link(self.member, halt)
        if controller.tuning_enabled and self.proxy is not None:
            self.proxy.set_tuning(controller.tuning_wanted(self.member))
        if "scan_selection" not in self.member.original:
            prepared.pop("scan_selection", None)
        controller._tick()
        with controller.lock:
            if controller.closed or controller.retired or halt.is_set() or controller._activity_stopped() or \
                    generation != controller.generation or \
                    revision != self.member.revision or frequencies != self.member.current:
                raise _Transition("Shared channel assignment is changing")
            if not set(frequencies).issubset(self.assignment["freqs"]):
                controller._retire_locked("Shared channels are no longer enabled; restoring ordinary scans")
                raise _Transition("Shared scan ownership restoration pending")
            requested, kind, request = controller._request_locked(self.member)
        return dict(prepared, scan_freqs=list(requested),
                    scan_bands=[b for b in BANDS if any(frequency_band(f) == b for f in requested)],
                    shared_scan=True, shared_generation=generation, shared_revision=revision,
                    shared_request=request, shared_request_kind=kind, shared_assigned_freqs=tuple(frequencies),
                    scan_result_bands=tuple(self.member.fingerprint[4]))

    def failed(self, adapter, exc):
        if isinstance(exc, (_Transition, selected_scan.WaitingForHelper)):
            return
        with self.controller.lock:
            failure = managed_scan.checked_failure(getattr(self.proxy, "last_failure", None))
            if failure.get("phase") in SCAN_FAILURE_PHASES and failure.get("category") in ("timeout", "busy", "buffers", "aborted"):
                self.controller._stall_failure_locked(self.member, adapter, failure["category"], failure["phase"])
            self.controller._quarantine_locked(self.member, service=failure.get("category") in ("network-manager", "guard"))
        self.close()

    def release(self, interface):
        with self.controller.lock:
            if not self.controller.closed and not self.controller._activity_stopped() and \
                    self.controller.members.get(self.member.identity) is self.member:
                self.controller._request_topology_locked()
        self.close()

    def close(self):
        if self.closed and self.cleanup is not None and (self.cleanup.is_alive() or
                self.proxy is None or self.proxy.state in ("fallback", "restored")):
            return
        super().close()


class Shared:
    """Own preparatory sweeps, expand replacement work, then commit exact shares."""

    def __init__(self, cfg, logs=None, *, active=None, held=None, nodes=None, owner=None,
                 connect=helper_client.connect, proxy=managed_scan.Proxy, clock=time.monotonic,
                 guard_factory=autoconnect.Guard, history_factory=channel_priority.History, wall_clock=time.time,
                 stopping=None):
        self.clock, self.connect, self.proxy_class = clock, connect, proxy
        self.stopping = stopping or (lambda: False)
        self.nodes, self.owner, self.ticket = nodes, owner, None
        self.guard_factory, self.guard, self.own_guard = guard_factory, None, held is None
        self.held = held if held is not None else self._held
        self.lock, self.operations = threading.RLock(), threading.RLock()
        self.visit_mode = visit_mode(cfg.get("wifi_channel_priority", "auto"))
        self.enabled = True
        self.incompatible = any(cfg.get(k) for k in ("deep_scan", "direct_scan"))
        self.tuning_enabled = bool(cfg.get("radio_tuning"))
        self.tuning_eased = set()
        self.closed = self.retired = False
        self.generation = 0
        self.members, self.node_rows, self.node_expected, self.node_targets = {}, {}, {}, {}
        self.waiting = {}
        self.retrying = None
        self.node_signatures = {}
        self.node_receipts = {}
        self.node_transition = {}
        self.node_prior = {}
        self.usb_transition = {}
        self.internal, self.internal_receipts, self.fixed = {}, {}, ()
        self.internal_tokens, self.next_internal_token = {}, 0
        self.required, self.uncovered = (), ()
        self.target_sources = {}
        self.state = "incompatible" if self.enabled and self.incompatible else "pending" if self.enabled else "off"
        self.phase, self.reason = "", "Turn off monitor mode and direct scans" if self.incompatible else ""
        self.deadline, self.node_staged = None, False
        self.ordinary_restored = False
        self.independent_participant_count = 0
        self.independent_node_count = 0
        self.independent_count_known = True
        self.internal_inventory = ()
        self.retiring, self.quarantined, self.physical_failures = {}, {}, {}
        self.failure_attachments, self.late_retries = {}, {}
        self.service_failures, self.service_events = {}, {}
        self.stalls = {}
        self.inventory, self.fallback_inventory = {}, {}
        self.suspended_nodes = set()
        self.node_recording_generation = None
        self.ticket_failures = {}
        self.topology_dirty = False
        self.topology_epoch = 0
        self.popular_channel_count = 0
        self.popular_history_ready = False
        self.popular = ()
        self.priority_identity = None
        self.reason_code, self.recovery_state = "", ""
        self.recovery_attempts = 0
        self.recovery_due = self.recovery_stable_at = self.recovery_topology = None
        self.recovery_restore_deadline = None
        self.recoverable = False
        self.shared_since = None
        self.history, self.wall_clock = None, wall_clock
        self.logs, self.history_factory = logs, history_factory
        self.history_active = active or (lambda _: False)
        self.paused = _Paused()
        self.balance_attempts = 0
        self.balance_last = self.balance_stable_since = None
        self.balance_next_check = 0.0
        self.balance_candidate = self.balance_plan = None

    def _ensure_history(self, nodes):
        # Stock Auto and Auto USB-only need no historical file reads. Native
        # coexistence can use learned USB ownership preferences; priority
        # visit modes need history only after an eligible USB appears.
        if self.history is None and self.logs is not None and self.inventory and \
                (self.visit_mode != "auto" or nodes) and not self.closed and not self.retired and \
                not self._activity_stopped():
            self.history = self.history_factory(self.logs, active=self.history_active)
            self.history.start()

    def _held(self, interface):
        return self.guard is not None and self.guard.status.get(interface) in ("held", "already-blocked")

    def reserve(self, adapters):
        if not self.enabled or self.incompatible or self.closed or self._activity_stopped() or not self.own_guard:
            return
        selected = [a for a in adapters if a.get("shared_scan") and a.get("external") is True]
        with self.operations:
            if self.closed or self._activity_stopped():
                return
            if self.guard is None and selected:
                self.guard = self.guard_factory()
            if self.guard is not None:
                self.guard.sync(selected)

    @staticmethod
    def _eligible(adapters, *, internal=False, allow_connected=False):
        found = []
        if len(adapters) > MAX_PARTICIPANTS:
            return found
        for adapter in adapters:
            fp = _fingerprint(adapter)
            identity, interface, phy = adapter.get("radio_id"), adapter.get("interface"), adapter.get("phy")
            if not fp or not fp[5] or not interface or not phy or adapter.get("external") is not (not internal) or \
                    adapter.get("scan_error") or adapter.get("identity_ambiguous") or str(adapter.get("type")) == "803" or \
                    any(k in adapter for k in ("scan_plan", "scan_freqs")) or \
                    adapter.get("scan_policy") not in (None, "", "auto"):
                continue
            if sum(a.get("interface") == interface for a in adapters) != 1 or \
                    sum(a.get("phy") == phy for a in adapters) != 1:
                continue
            if internal:
                if "scan_selection" in adapter:
                    continue
            elif not isinstance(identity, str) or not selected_scan.IDENTITY.fullmatch(identity) or \
                    sum(a.get("radio_id") == identity for a in adapters) != 1 or \
                    not allow_connected and (adapter.get("connected") is True or adapter.get("default_route") is True):
                continue
            found.append((fp, adapter))
        return found

    def _nodes(self, *, validate=False):
        if self.nodes is None or self.owner is None:
            return ({}, True) if validate else {}
        try:
            rows = self.nodes.channel_participants(self.owner)
        except Exception:
            return ({}, False) if validate else {}
        if not isinstance(rows, tuple) or len(rows) > MAX_PARTICIPANTS:
            return ({}, False) if validate else {}
        result, duplicates, valid = {}, set(), True
        for row in rows:
            if not isinstance(row, dict):
                valid = False
                continue
            name, generation = row.get("participant_id"), row.get("recording_generation")
            legal, frequencies = _frequencies(row.get("legal_frequencies")), _frequencies(row.get("frequencies"))
            if not isinstance(name, str) or not _NODE_ID.fullmatch(name) or type(generation) is not int or \
                    generation < 0 or not legal or any(frequency_band(f) not in ("2.4", "5") for f in legal) or \
                    frequencies is None or not set(frequencies).issubset(legal):
                valid = False
                continue
            if name in result:
                duplicates.add(name)
            result[name] = dict(row, legal_frequencies=legal, frequencies=frequencies)
        result = {k: v for k, v in result.items() if k not in duplicates}
        return (result, valid and not duplicates) if validate else result

    def _node_call(self, method, *args, **kwargs):
        try:
            return getattr(self.nodes, method)(*args, **kwargs)
        except Exception:
            return None

    def _node_fresh(self, row, *, phase=None, frequencies=None):
        stamp, ttl = row.get("status_at"), row.get("max_age_seconds")
        return row.get("acknowledged") is True and row.get("operational_claim") is True and \
            _finite(stamp) and _finite(ttl) and 0 < ttl <= 10 and 0 <= self.clock() - stamp < ttl and \
            (phase is None or row.get("share_generation") == self.generation and row.get("share_phase") == phase) and \
            (frequencies is None or row["frequencies"] == frequencies)

    def _committed_rows_locked(self, rows):
        """Keep the original receipt deadline across a duplicate ACK/status gap."""
        out = dict(rows)
        for key, frequencies in self.node_targets.items():
            row = rows.get(key, {})
            if self._node_fresh(row, phase="committed", frequencies=frequencies):
                self.node_receipts[key] = dict(row)
                continue
            prior = self.node_receipts.get(key, {})
            # A delayed duplicate ACK can be newer than the last STATUS for
            # the same running plan. It does not erase a still-fresh committed
            # receipt, but cannot renew it either. Changes, explicit failures,
            # missing inventory and ownership expiry never receive this grace.
            if (not self.retired and self.ticket is not None and key not in self.suspended_nodes and
                    row.get("committed_ack_gap") is True and
                    row.get("acknowledged") is False and row.get("operational_claim") is False and
                    row.get("status_valid") is True and row.get("reported_state") == "run" and
                    row.get("plan_refused") is not True and
                    all(row.get(field) == prior.get(field) for field in
                        ("source_id", "recording_generation", "legal_frequencies", "frequencies", "plan_version",
                         "share_generation", "share_phase")) and
                    self._node_fresh(prior, phase="committed", frequencies=frequencies)):
                out[key] = prior
            else:
                self.node_receipts.pop(key, None)
        return out

    def _retire_locked(self, reason):
        code, recoverable = _RETIREMENTS.get(reason, (
            "capacity-limit" if reason.startswith("Too many ") else "invalid-plan", False))
        if self.retired and (not self.recoverable or recoverable):
            return
        if not self.retired:
            self.generation += 1
        self.retired, self.state, self.phase, self.reason = True, "failed", "restoring", reason
        self.balance_stable_since = self.balance_candidate = self.balance_plan = None
        for member in self.members.values():
            member.cost_samples, member.pending_steady = (), False
        self.deadline = self.shared_since = None
        self.reason_code, self.recoverable = code, recoverable
        self.recovery_topology = self.recovery_stable_at = None
        self.recovery_restore_deadline = self.clock() + TRANSITION_SECONDS
        if not recoverable:
            self.recovery_state, self.recovery_due = "terminal", None
        else:
            self.recovery_state = "restoring"
            self.recovery_due = self.clock() + (RECOVERY_BACKOFF[self.recovery_attempts]
                if self.recovery_attempts < RECOVERY_LIMIT else LATE_RETRY_SECONDS)

    def _activity_stopped(self):
        return self.stopping()

    def _recover(self):
        """Requalify only after cleanup, ordinary node receipts and a quiet topology."""
        rows, inventory_valid = self._nodes(validate=True)
        with self.lock:
            if self.closed or self._activity_stopped() or not self.retired or not self.recoverable:
                return
            if self.node_recording_generation is not None and hasattr(self.nodes, "owner") and \
                    self.nodes.owner is not self.owner:
                self._retire_locked("The recording owner changed; restoring ordinary scans")
                return
            if not inventory_valid:
                self._retire_locked("Node channel status was invalid; restoring ordinary scans")
                return
            now = self.clock()
            topology = (tuple(sorted((key, fp) for key, (fp, _) in self.inventory.items())),
                        tuple(sorted((fp[1], fp[2], fp[5]) for fp in self.internal)),
                        tuple(sorted((key, row["recording_generation"], row["legal_frequencies"])
                                     for key, row in rows.items())))
            if topology != self.recovery_topology:
                self.recovery_topology, self.recovery_stable_at = topology, now
            stuck = [] if self.ordinary_restored else self._unrestored_locked()
            if not self.ordinary_restored and (self.ticket is not None or now < self.recovery_restore_deadline):
                self.recovery_state = "restoring"
                return
            if any(row.get("plan_refused") is True for row in rows.values()):
                self._retire_locked("Node channel plan was rejected; restoring ordinary scans")
                return
            if any(row.get("status_valid") is False and _finite(row.get("status_at")) for row in rows.values()):
                self._retire_locked("Node channel status was invalid; restoring ordinary scans")
                return
            if any(not self._node_fresh(row) or row.get("share_phase") != "" or
                   row.get("share_generation") is not None for row in rows.values()):
                self.recovery_state = "restoring"
                return
            # One radio that cannot confirm its release stays out alone. It
            # keeps its cleanup, and the others stop scanning every channel.
            available = bool(rows or self.internal and not stuck or any(
                not self._resting_locked(key) and not any(self._collides(adapter, member) for member in stuck)
                for key, (_, adapter) in self.inventory.items()))
            if not available or now - self.recovery_stable_at < RECOVERY_STABLE_SECONDS:
                self.recovery_state = "stabilizing"
                return
            if now < self.recovery_due:
                self.recovery_state = "backoff"
                return
            # Every pinned pre-recovery plan stays closed and fails its member
            # identity check. New helpers are reached only through attach and
            # its Selections ownership barriers, never from this timer.
            self.recovery_attempts = min(RECOVERY_LIMIT, self.recovery_attempts + 1)
            self.recovery_state, self.recovery_due = "retrying", None
            self.retired, self.recoverable, self.ordinary_restored = False, False, False
            self.members.clear()
            self.waiting.clear()
            self.retiring = {id(member): (member, now) for member in stuck}
            self.node_rows, self.node_signatures = {}, {}
            self.node_targets, self.node_expected = {}, {}
            self.node_prior, self.node_transition, self.usb_transition = {}, {}, {}
            self.node_staged = False
            self.fixed, self.internal_receipts = (), {}
            for fingerprint in self.internal:
                self.next_internal_token += 1
                self.internal_tokens[fingerprint] = self.next_internal_token
            self.generation += 1
            self.topology_dirty = False
            self._request_topology_locked()

    def _unrestored_locked(self):
        return [member for member in (*self.members.values(), *self.waiting.values(),
                                      *(member for member, _ in self.retiring.values()))
                if member.plan.proxy is not None and member.plan.proxy.state not in ("fallback", "restored")]

    def _resting_locked(self, identity):
        """A radio that keeps failing scans on its own until its next late attempt."""
        return self.physical_failures.get(identity, 0) >= MAX_PHYSICAL_FAILURES and \
            self.clock() < self.late_retries.get(identity, math.inf)

    def _request_topology_locked(self):
        if self.closed or self.retired or self._activity_stopped():
            return
        self.shared_since = None
        self.balance_stable_since = self.balance_candidate = self.balance_plan = None
        if not self.topology_dirty:
            self.generation += 1
            self.topology_epoch += 1
            self.deadline = self.clock() + TRANSITION_SECONDS
        self.topology_dirty = True
        self.state, self.phase, self.reason = "pending", "recovering", "Rebalancing connected radios"
        for member in self.members.values():
            member.receipt = None
            member.cost_samples = ()
            member.pending_steady = False
            if member.ready:
                self._set_current(member, member.fingerprint[5])

    def _target_locked(self, key, frequencies):
        if key not in self.target_sources and len(self.target_sources) >= MAX_INCARNATIONS:
            self._retire_locked("Too many changed channel sources; restoring ordinary scans")
            return
        # An observed legal/user scope replaces that same source's old scope.
        # An absent physical source remains remembered as missing coverage.
        self.target_sources[key] = frequencies
        self.required = tuple(sorted({f for values in self.target_sources.values() for f in values}))

    def _timeout_locked(self, rows):
        if self.phase not in ("preparing", "expanding"):
            self._retire_locked("Channel sharing did not complete; restoring ordinary scans")
            return
        missing = [member for member in self.members.values()
                   if not member.ready and (member.current is not None or
                       not self.held(member.original["interface"])) or
                       self.phase == "expanding" and not self._fresh(member)]
        missing_nodes = {key for key, frequencies in self.node_expected.items()
                         if not self._node_fresh(rows.get(key, {}), phase="expanded", frequencies=frequencies)}
        for member in missing:
            self._quarantine_locked(member)
        self.suspended_nodes.update(missing_nodes)
        if missing or missing_nodes:
            self._request_topology_locked()
        else:
            self._retire_locked("Channel sharing did not complete; restoring ordinary scans")

    def _quarantine_locked(self, member, service=False):
        if self.closed or self.retired or self._activity_stopped() or \
                self._member_locked(member.identity) is not member:
            return
        # Keep the cooldown with its failure count. A transient unknown
        # ifindex changes the fingerprint but cannot prove a replacement.
        if member.identity not in self.quarantined:
            if len(self.quarantined) >= MAX_INCARNATIONS or len(self.physical_failures) >= MAX_INCARNATIONS and \
                    member.identity not in self.physical_failures:
                self._retire_locked("Too many changed radio identities; restoring ordinary scans")
                return
            # Scattered failures on a long drive are not one failing radio.
            shared = 0. if member.ready_since is None else self.clock() - member.ready_since
            common = self.service_events.get(member.identity, (0., False))[1]
            outages = 0 if shared >= (SERVICE_HEALTHY_SECONDS if common else HEALTHY_SECONDS) else \
                self.service_failures.get(member.identity, 0)
            faults = 0 if shared >= HEALTHY_SECONDS else \
                self.physical_failures.get(member.identity, 0) - self.service_failures.get(member.identity, 0)
            outages, faults = outages + bool(service), faults + (not service)
            failures = outages + faults
            self.service_failures[member.identity] = outages
            if service:
                now = self.clock()
                together = [key for key, (at, _) in self.service_events.items()
                            if key != member.identity and now - at <= SERVICE_TOGETHER_SECONDS]
                self.service_events[member.identity] = now, bool(together)
                self.service_events.update((key, (self.service_events[key][0], True)) for key in together)
            self.physical_failures[member.identity] = failures
            self.failure_attachments[member.identity] = _attachment(member.fingerprint)
            self.quarantined[member.identity] = self.clock() + RETRY_SECONDS * failures
            if failures >= MAX_PHYSICAL_FAILURES:
                own = not service and faults >= MAX_PHYSICAL_FAILURES
                first, longest = (LATE_RETRY_SECONDS, MAX_LATE_RETRY_SECONDS) if own else \
                    (SERVICE_RETRY_SECONDS, LATE_RETRY_SECONDS)
                late = (faults if own else failures) - MAX_PHYSICAL_FAILURES
                self.late_retries[member.identity] = self.clock() + min(longest, first * 2 ** min(late, 8))
        self._remove_locked(member)
        self._request_topology_locked()

    def _stall_failure_locked(self, member, adapter, category, phase="scan"):
        """Count only a current owned request, never acquisition or cleanup."""
        if self.closed or self.retired or self._activity_stopped() or \
                self.members.get(member.identity) is not member or \
                _fingerprint(adapter) != member.fingerprint or adapter.get("scan_policy") != "selected-bands" or \
                any(type(adapter.get(key)) is not int for key in
                    ("shared_generation", "shared_revision", "shared_request")) or \
                adapter.get("scan_result_bands") != member.fingerprint[4]:
            return
        request = member.pending_request
        if request is None or request != (adapter.get("shared_generation"), adapter.get("shared_revision"),
                adapter.get("shared_request"), adapter.get("shared_request_kind"),
                _frequencies(adapter.get("scan_freqs")), _frequencies(adapter.get("shared_assigned_freqs"))) or \
                request[:2] != (self.generation, member.revision):
            return
        record = self.stalls.get(member.identity)
        incarnation = _incarnation(member.fingerprint)
        if record is None:
            if len(self.stalls) >= MAX_INCARNATIONS:
                return
            record = self.stalls[member.identity] = _Stall(incarnation)
        elif record.incarnation != incarnation:
            # No old incarnation's failure may authorize a newly appeared link.
            record.incarnation, record.failures = incarnation, 0
        record.failures = min(255, record.failures + 1)
        record.last_failure = category
        record.last_failure_phase = phase if phase in SCAN_FAILURE_PHASES else "scan"
        if record.state == "unsupported":
            return
        record.state = ("exhausted" if record.attempts >= STALL_RECOVERY_LIMIT else "queued") \
            if record.failures >= STALL_FAILURES else "suspected"

    def _stall_pending_locked(self, identity, fingerprint):
        record = self.stalls.get(identity)
        return record is not None and record.incarnation == _incarnation(fingerprint) and \
            record.state == "queued" and record.failures >= STALL_FAILURES and \
            record.attempts < STALL_RECOVERY_LIMIT

    def _stall_due_locked(self, identity, fingerprint):
        if not self._stall_pending_locked(identity, fingerprint):
            return False
        record = self.stalls[identity]
        return record.last_attempt is None or self.clock() - record.last_attempt >= STALL_RECOVERY_SECONDS

    def _recover_link(self, member, halt):
        """Use the freshly acquired existing lease before its first scan."""
        with self.lock:
            if not member.recovery_required:
                return
            if self.closed or self.retired or self._activity_stopped() or halt.is_set() or member.plan.closed or \
                    self.members.get(member.identity) is not member:
                raise _Transition("Wi-Fi scans are stopping")
            if not self._stall_due_locked(member.identity, member.fingerprint):
                raise _Transition("Waiting for USB scan recovery")
            proxy = member.plan.proxy
            if proxy is None or proxy.state != "ready":
                raise _Transition("USB scan ownership restoration pending")
            record = self.stalls[member.identity]
            # Count before sending: an uncertain reply never replenishes a reset.
            record.attempts += 1
            record.last_attempt, record.state = self.clock(), "recovering"
            member.recovery_required = False
            incarnation, attempt = record.incarnation, record.attempts
        error = None
        try:
            result = proxy.recover_link()
            if not isinstance(result, dict) or result.get("state") not in ("recovered", "unsupported"):
                raise managed_scan.Pending("USB scan recovery confirmation unavailable")
        except Exception as exc:
            error = exc
        with self.lock:
            # The RPC releases this lock. Hotplug, a user connection or stop
            # may retire its owner before the reply arrives; that reply must
            # not revive the old attempt or overwrite a newer one's state.
            same_attempt = self.stalls.get(member.identity) is record and record.incarnation == incarnation and \
                record.attempts == attempt and record.state == "recovering"
            if not same_attempt or self.closed or self.retired or self._activity_stopped() or halt.is_set() or \
                    member.plan.closed or member.plan.proxy is not proxy or \
                    self.members.get(member.identity) is not member:
                if same_attempt:
                    record.state = "interrupted"
                raise _Transition("USB scan recovery ownership changed")
            if error is not None:
                record.state = "failed"
                raise error
            # This says only that the link operation completed. The normal
            # receipt path must verify every enabled frequency before rejoin.
            record.state = "verifying" if result["state"] == "recovered" else "unsupported"

    def _stall_completed_locked(self, member):
        record = self.stalls.get(member.identity)
        if record is None or record.incarnation != _incarnation(member.fingerprint):
            return
        record.failures = 0
        if record.state == "verifying":
            record.state = "verified"
            self.physical_failures.pop(member.identity, None)
            self.service_failures.pop(member.identity, None)
            self.service_events.pop(member.identity, None)
            self.failure_attachments.pop(member.identity, None)
        elif record.state not in ("unsupported", "failed", "exhausted"):
            record.state = "verified" if record.attempts else "clear"

    def _member_locked(self, identity):
        return self.members.get(identity) or self.waiting.get(identity)

    def _waiting_auto_locked(self, member):
        return (not self.closed and not self.retired and not self._activity_stopped() and
                self.waiting.get(member.identity) is member and "scan_selection" not in member.original and
                not member.plan.closed and member.plan.proxy is None and self.retrying is not member and
                not any(self._collides(member.original, m) for m, _ in self.retiring.values()))

    def _seats_full_locked(self):
        # A displaced worker still occupies its seat until restoration
        # is confirmed, even if the spare has a different interface. One that
        # is overdue must not keep a healthy spare out for the whole drive.
        pending = sum(self.clock() < deadline for _, deadline in self.retiring.values())
        return len(self.members) + len(self.waiting) + pending >= MAX_USB_SHARES

    def _remove_locked(self, member):
        if len(self.retiring) >= MAX_RETIRED:
            self._retire_locked("Too many pending radio restorations; restoring ordinary scans")
            return
        self.members.pop(member.identity, None)
        self.waiting.pop(member.identity, None)
        self.retiring[id(member)] = (member, self.clock() + TRANSITION_SECONDS)
        member.plan.close()

    @staticmethod
    def _collides(adapter, member):
        return any(adapter.get(k) and adapter.get(k) == member.original.get(k)
                   for k in ("interface", "phy", "radio_id"))

    def _ordinary_fallback_locked(self, adapter):
        """An exhausted optional share may resume Auto after all owners leave."""
        identity = adapter.get("radio_id")
        candidate = self.fallback_inventory.get(identity)
        if "scan_selection" in adapter or candidate is None or _fingerprint(adapter) != candidate[0] or \
                self.physical_failures.get(identity, 0) < MAX_PHYSICAL_FAILURES:
            return False
        # Use the current incarnation, not a reused interface or an old scan
        # plan. A colliding new owner must fence old callbacks too.
        return not any(self._collides(adapter, member) for member in self.members.values()) and \
            not any(self._collides(adapter, member) for member in self.waiting.values()) and \
            not any(self._collides(adapter, member) for member, _ in self.retiring.values())

    def _restore_retiring(self):
        with self.lock:
            pending = tuple(self.retiring.items())
        changed = False
        for key, (member, _) in pending:
            member.plan.close()
            with self.lock:
                if member.plan.proxy is None or member.plan.proxy.state in ("fallback", "restored"):
                    self.retiring.pop(key, None)
                    changed = True
        if changed:
            with self.lock:
                self._request_topology_locked()

    def _replacement_locked(self, identity, fingerprint):
        previous = self.failure_attachments.get(identity)
        current = _attachment(fingerprint)
        return previous is not None and current is not None and current != previous

    def _reconcile_locked(self):
        changed = False
        for identity, member in tuple(self.members.items()) + tuple(self.waiting.items()):
            candidate = self.inventory.get(identity)
            if candidate is None or candidate[0] != member.fingerprint or member.plan.closed:
                self._remove_locked(member)
                changed = True
        for identity, (fp, adapter) in sorted(self.inventory.items()):
            if self._replacement_locked(identity, fp):
                # A removed USB attachment may finish its old request with an
                # abort before inventory catches up. That must not permanently
                # exclude its replacement after several unplug/replug cycles.
                # Only admission failures are renewed: physical link-reset
                # budgets stay in self.stalls, and the cleanup barrier and new
                # full-sweep receipt still gate the replacement's ownership.
                self.physical_failures.pop(identity, None)
                self.service_failures.pop(identity, None)
                self.service_events.pop(identity, None)
                self.failure_attachments.pop(identity, None)
                self.quarantined.pop(identity, None)
            pending_recovery = self._stall_pending_locked(identity, fp)
            if self._member_locked(identity) or self.clock() < self.quarantined.get(identity, 0.) or \
                    pending_recovery and not self._stall_due_locked(identity, fp) or \
                    self._resting_locked(identity) and not pending_recovery or \
                    any(self._collides(adapter, m) for m, _ in self.retiring.values()):
                continue
            if self._seats_full_locked():
                continue
            self.quarantined.pop(identity, None)
            if len(self.members) + len(self.waiting) + len(self.node_rows) >= MAX_PARTICIPANTS:
                self._retire_locked("Too many scan participants; restoring ordinary scans")
                break
            member = _Member(identity, fp, _ordinary(adapter))
            member.recovery_required = pending_recovery
            member.plan = _Share(self, member)
            self.members[identity] = member
            changed = True
        if changed:
            self._request_topology_locked()

    def _cleanup(self):
        # No coordinator state lock across lease cleanup or node callbacks.
        with self.lock:
            owners = tuple(self.members.values()) + tuple(self.waiting.values()) + tuple(m for m, _ in self.retiring.values())
        for member in owners:
            member.plan.close()
        if self.ticket is not None:
            try:
                self.nodes.release_channel_shares(self.ticket)
                self.ticket = None
            except Exception:
                # Retry on the next tick; do not report restoration early.
                pass
        with self.lock:
            restored = self.ticket is None and all(m.plan.proxy is None or m.plan.proxy.state in ("fallback", "restored")
                                                   for m in owners)
            self.ordinary_restored = restored
            self.phase = "ordinary" if restored and not self.closed else "restoring"

    def _set_current(self, member, frequencies):
        if member.current != frequencies:
            member.current = frequencies
            member.revision += 1
            member.receipt = None
            member.schedule, member.schedule_epoch, member.pending_request = None, None, None
            member.last_success = None
            member.cost_samples = ()
            member.pending_steady = False

    def _priority_members_locked(self, profile):
        if self.visit_mode == "auto" or self.state != "active" or self.phase != "shared" or \
                self.closed or self.retired or profile is None:
            return ()
        candidates = tuple(key for key, member in sorted(self.members.items())
                           if member.current and member.ready and self._fresh(member) and
                           profile.usable(member.current, self.wall_clock()))
        if self.visit_mode == "popular":
            return candidates
        if len(self.members) < 2 or not candidates:
            return ()
        if self.priority_identity not in candidates:
            self.priority_identity = candidates[0]
        return (self.priority_identity,)

    def _request_locked(self, member):
        """Choose a fenced request within one owned share, without another lease."""
        profile = self.history.snapshot() if self.history is not None else None
        priority = member.identity in self._priority_members_locked(profile)
        epoch = (self.generation, member.revision)
        if member.schedule is None or member.schedule_epoch != epoch:
            member.schedule = channel_priority.Scheduler(member.current,
                profile if priority else None, clock=self.clock, wall_clock=self.wall_clock)
            member.schedule_epoch = epoch
        else:
            member.schedule.update(member.current, profile if priority else None)
        requested, kind = member.schedule.next()
        if not requested or not set(requested).issubset(member.current) or \
                kind == "full" and requested != member.current:
            self._retire_locked("Invalid shared scan receipt; restoring ordinary scans")
            raise _Transition("Shared scan ownership restoration pending")
        member.request_sequence += 1
        token = member.request_sequence
        member.pending_request = (self.generation, member.revision, token, kind, requested, member.current)
        member.pending_steady = self.state == "active" and self.phase == "shared" and member.ready
        return requested, kind, token

    def _fresh(self, member):
        if member.current == ():
            return True
        receipt = member.receipt
        return receipt is not None and receipt[:3] == (self.generation, member.revision, member.current) and \
            0 <= self.clock() - receipt[3] < FRESH_SECONDS

    def _restart_locked(self):
        # A previously shared node still owns work while the new plan is being
        # acknowledged. Retain its last confirmed operation only for its TTL.
        prior = {}
        for key in self.node_targets.keys() & self.node_rows.keys():
            row = self.node_rows.get(key, {})
            if self._node_fresh(row) and row["frequencies"]:
                prior[key] = dict(row)
            elif key in self.node_prior:
                prior[key] = self.node_prior[key]
        self.node_prior = prior
        self.node_receipts = {}
        self.topology_dirty = False
        self.balance_stable_since = self.balance_candidate = None
        self.generation += 1
        self.state, self.phase, self.reason = "pending", "preparing", "Preparing exact channel assignments"
        self.deadline = self.clock() + TRANSITION_SECONDS
        self.node_staged = False
        self.node_transition = {}
        self.usb_transition = {}
        for member in self.members.values():
            member.receipt = None
            member.schedule, member.schedule_epoch, member.pending_request = None, None, None
            member.last_success = None
            member.cost_samples = ()
            member.pending_steady = False
        self._stage_usb_locked()

    def _preparing_usb_locked(self):
        return self.retrying is not None or any(not m.ready and m.current is not None for m in self.members.values())

    def _stage_usb_locked(self):
        if self._preparing_usb_locked():
            return  # Finish one preparatory sweep before starting another lease.
        for identity in sorted(self.members):
            member = self.members[identity]
            if not member.ready and self.held(member.original["interface"]):
                self._set_current(member, member.fingerprint[5])
                return

    def _workers_locked(self, costs=None):
        workers = [dict(radio_id=k, freqs=m.fingerprint[5], kind="usb",
                        channel_ms=(costs or {}).get(k, m.cost_ms), overhead_ms=20.)
                   for k, m in sorted(self.members.items())]
        workers += [dict(radio_id="node:" + k, freqs=r["legal_frequencies"], kind="node", channel_ms=100., overhead_ms=20.)
                    for k, r in sorted(self.node_rows.items())]
        return workers

    def _balance_scope_locked(self, popular):
        return (tuple(sorted((k, m.fingerprint) for k, m in self.members.items())),
                tuple(sorted(self.node_signatures.items())), self.required, popular)

    def _steady_cost_locked(self, member, now):
        samples = [cost for stamp, cost in member.cost_samples if 0 <= now - stamp <= BALANCE_SAMPLE_SECONDS]
        if len(samples) < BALANCE_MIN_SAMPLES or now - member.cost_samples[-1][0] >= FRESH_SECONDS:
            return None
        samples.sort()
        median = statistics.median(samples)
        trim = len(samples) // BALANCE_MIN_SAMPLES
        middle = samples[trim:-trim]
        if middle[-1] - middle[0] > median * BALANCE_SPREAD:
            return None
        return median

    def _maybe_balance_locked(self, rows):
        """Propose a bounded coverage handoff only after persistent net benefit."""
        now = self.clock()
        if self.closed or self.retired or self._activity_stopped() or self.state != "active" or \
                self.phase != "shared" or self.topology_dirty or self.retiring or self.uncovered or \
                self.recovery_state or self.suspended_nodes or self.balance_attempts >= BALANCE_LIMIT or \
                len(self.members) < 2 or self.balance_stable_since is None or \
                now - self.balance_stable_since < BALANCE_STABLE_SECONDS or \
                self.balance_last is not None and now - self.balance_last < BALANCE_INTERVAL:
            self.balance_candidate = None
            return
        if now < self.balance_next_check:
            return
        self.balance_next_check = now + BALANCE_CHECK_SECONDS
        # An idle member has no measured steady work. Do not invent a cost or
        # dispatch a new scan merely to enable this optional optimization.
        if any(not m.current or not m.ready or not self._fresh(m) or m.plan.closed or
               m.plan.proxy is None or m.plan.proxy.state != "ready" or m.recovery_required or
               self.stalls.get(k) is not None and self.stalls[k].state not in ("clear", "verified")
               for k, m in self.members.items()) or any(
                not self._node_fresh(rows.get(k, {}), phase="committed", frequencies=f)
                for k, f in self.node_targets.items()):
            self.balance_candidate = None
            return
        costs = {k: self._steady_cost_locked(m, now) for k, m in self.members.items()}
        if any(value is None for value in costs.values()):
            self.balance_candidate = None
            return
        workers = self._workers_locked(costs)
        previous = {k: m.current for k, m in self.members.items()}
        previous.update({"node:" + k: f for k, f in self.node_targets.items()})
        popular = self._popular()
        try:
            plan = work_plan.allocate(workers, required=self.required, previous=previous,
                                      popular=popular, now=now)
        except ValueError:
            self.balance_candidate = None
            return
        if not plan.complete or all(tuple(previous.get(k, ())) == f for k, f in plan.assignments.items()):
            self.balance_candidate = None
            return
        def elapsed(worker, frequencies):
            return worker["channel_ms"] * len(frequencies) + (worker["overhead_ms"] if frequencies else 0.)
        old = max(elapsed(worker, previous.get(worker["radio_id"], ())) for worker in workers)
        proposed = max(plan.estimated_ms.values())
        gain = old - proposed
        # Charge twice the full-expansion plus narrowed-sweep critical path.
        # A short-lived modeled gain must not pay for a real coverage handoff.
        handoff = max(elapsed(worker, worker["freqs"]) for worker in workers) + proposed
        saved = gain * math.floor(BALANCE_HORIZON * 1000. / old)
        if gain < max(BALANCE_MIN_GAIN_MS, old * BALANCE_GAIN) or saved < 2. * handoff:
            self.balance_candidate = None
            return
        signature = tuple(sorted(plan.assignments.items()))
        scope = self._balance_scope_locked(popular)
        if self.balance_candidate is None or self.balance_candidate[:2] != (scope, signature):
            self.balance_candidate = (scope, signature, now)
            return
        if now - self.balance_candidate[2] < BALANCE_CHECK_SECONDS:
            return
        self.balance_attempts += 1
        self.balance_last = now
        self._request_topology_locked()
        # Expanded/settling scans must not replace the proposal's steady costs.
        self.balance_plan = (scope, plan)

    def _layout_locked(self):
        workers = self._workers_locked()
        target = set(self.required)
        for worker in workers:
            target.update(worker["freqs"])
        if len(target) > work_plan.MAX_FREQUENCIES:
            self._retire_locked("Too many enabled channels; restoring ordinary scans")
            return
        self.required = tuple(sorted(target))
        previous = {k: m.current or () for k, m in self.members.items()}
        previous.update({"node:" + k: r["frequencies"] for k, r in self.node_rows.items()})
        popular = self._popular()
        self.popular = popular
        self.popular_history_ready, self.popular_channel_count = bool(popular), len(popular)
        try:
            plan = self.balance_plan[1] if self.balance_plan is not None and \
                self.balance_plan[0] == self._balance_scope_locked(popular) else work_plan.allocate(
                    workers, required=self.required, previous=previous, popular=popular, now=self.clock())
        except ValueError:
            self._retire_locked("Channel assignments could not be validated; restoring ordinary scans")
            return
        self.balance_plan = None
        self.uncovered = plan.uncovered
        for identity, member in self.members.items():
            member.desired = plan.assignments[identity]
            self._set_current(member, tuple(sorted(set(member.current or ()) | set(member.desired))))
        self.node_expected = {k: tuple(sorted(set(r["frequencies"]) | set(plan.assignments["node:" + k])))
                              for k, r in self.node_rows.items()}
        self.node_targets = {k: plan.assignments["node:" + k] for k in self.node_rows}
        self.state, self.phase, self.reason = "pending", "expanding", "Expanding replacement channel coverage"
        self.deadline = self.clock() + TRANSITION_SECONDS
        self.node_staged = not self.node_rows

    def _popular(self):
        # History owns bounded file IO in its background reader. Here only an
        # immutable cached profile is consulted at a sweep/handoff boundary.
        profile = self.history.snapshot() if self.history is not None else None
        return profile.preferred(self.required, self.wall_clock()) if profile is not None else ()

    def _tick(self):
        with self.operations:
            if not self.enabled or self.incompatible or self.closed or self._activity_stopped():
                return
            self._restore_retiring()
            with self.lock:
                if not self.retired:
                    self._reconcile_locked()
            rows, inventory_known = self._nodes(validate=True)
            self._ensure_history(rows)
            generations = {row["recording_generation"] for row in rows.values()}
            with self.lock:
                for key, row in rows.items():
                    source = row.get("source_id")
                    if not isinstance(source, str) or not _NODE_ID.fullmatch(source):
                        source = key
                    # Stable saved-source identity revises the target only.
                    # Receipts and tickets continue to use link incarnations.
                    self._target_locked(("node", source), row["legal_frequencies"])
                if len(generations) > 1 or self.node_recording_generation is not None and (
                        generations and generations != {self.node_recording_generation} or
                        hasattr(self.nodes, "owner") and self.nodes.owner is not self.owner):
                    self._retire_locked("The recording owner changed; restoring ordinary scans")
                elif generations:
                    self.node_recording_generation = next(iter(generations))
                if self.phase == "shared" or self.phase == "recovering" and \
                        not self.topology_dirty and not self.retired:
                    rows = self._committed_rows_locked(rows)
                    missing = {key for key, frequencies in self.node_targets.items() if key in rows and
                        not self._node_fresh(rows[key], phase="committed", frequencies=frequencies)}
                    if missing:
                        self.suspended_nodes.update(missing)
                        self._request_topology_locked()
                self.suspended_nodes.intersection_update(rows)
                self.suspended_nodes.difference_update(key for key, row in rows.items()
                    if row.get("share_phase") == "" and self._node_fresh(row))
                rows = {key: row for key, row in rows.items() if key not in self.suspended_nodes}
            signatures = {k: (r["recording_generation"], r["legal_frequencies"]) for k, r in rows.items()}
            count = self._node_call("channel_independent_count", self.owner) if self.nodes is not None else 0
            self.independent_count_known = inventory_known and type(count) is int and 0 <= count <= MAX_PARTICIPANTS
            self.independent_node_count = count if self.independent_count_known else MAX_PARTICIPANTS
            action = None
            topology_changed = signatures != self.node_signatures
            expired = self.ticket is not None and not topology_changed and not self.retired and \
                not self._node_call("renew_channel_shares", self.ticket)
            if expired:
                context = tuple(sorted(signatures.items()))
                with self.lock:
                    if len(self.ticket_failures) >= MAX_INCARNATIONS and context not in self.ticket_failures:
                        self._retire_locked("Too many changed node ownership contexts; restoring ordinary scans")
                    else:
                        self.ticket_failures[context] = self.ticket_failures.get(context, 0) + 1
                        if self.ticket_failures[context] >= MAX_TICKET_FAILURES:
                            self._retire_locked("Node channel ownership repeatedly expired; restoring ordinary scans")
            if self.ticket is not None and not self.retired and (topology_changed or expired):
                self._node_call("release_channel_shares", self.ticket)
                self.ticket = None
                rows = {key: row for key, row in self._nodes().items() if key not in self.suspended_nodes}
                signatures = {k: (r["recording_generation"], r["legal_frequencies"]) for k, r in rows.items()}
                with self.lock:
                    self._request_topology_locked()
            with self.lock:
                if self.retired:
                    action = "cleanup"
                elif not self.members and not rows and not self.required:
                    self.state, self.phase, self.reason = ("active", "independent", "Internal scans remain independent") \
                        if self.internal_inventory else ("pending", "", "Waiting for eligible scan radios")
                    self.deadline = None
                elif self.members or rows or self.required:
                    changed = signatures != self.node_signatures or self.topology_dirty
                    if self.phase == "shared" and self._popular() != self.popular:
                        self._request_topology_locked()
                        changed = True
                    self.node_rows, self.node_signatures = rows, signatures
                    if len(self.members) + len(rows) > MAX_PARTICIPANTS:
                        self._retire_locked("Too many scan participants; restoring ordinary scans")
                    # Internal NetworkManager scans remain independent. Their
                    # capability or receipts never remove controlled work.
                    if changed and not self.retired:
                        self._restart_locked()
                    if self.deadline is not None and self.clock() >= self.deadline:
                        self._timeout_locked(rows)
                    elif self.phase == "preparing":
                        self._stage_usb_locked()
                        if all(m.ready for m in self.members.values()):
                            self._layout_locked()
                    if self.phase in ("preparing", "expanding"):
                        for key, prior in self.node_prior.items():
                            row = rows.get(key, {})
                            if self._node_fresh(row) and set(prior["frequencies"]).issubset(row["frequencies"]):
                                self.node_prior[key] = dict(row)
                            elif row.get("plan_refused") is True or row.get("status_valid") is True and \
                                    row.get("reported_state") != "run":
                                self._retire_locked("Node channel plan was rejected; restoring ordinary scans")
                                break
                            elif row.get("status_valid") is False and _finite(row.get("status_at")) and \
                                    row["status_at"] > prior.get("status_at", self.clock()):
                                self._retire_locked("Node channel status was invalid; restoring ordinary scans")
                                break
                            elif not self._node_fresh(prior):
                                self._retire_locked("Node channel ownership expired during handoff; restoring ordinary scans")
                                break
                    if self.retired:
                        action = "cleanup"
                    elif self.phase == "expanding":
                        if not self.node_staged:
                            action = "stage"
                        elif all(self._fresh(m) for m in self.members.values()) and all(
                                self._node_fresh(rows[k], phase="expanded", frequencies=f)
                                for k, f in self.node_expected.items()):
                            action = "commit"
                    elif self.phase == "settling" or self.phase == "recovering" and not self.topology_dirty:
                        node_ready = all(
                                self._node_fresh(rows[k], phase="committed", frequencies=f)
                                for k, f in self.node_targets.items())
                        transition_alive = all(self._node_fresh(row, phase="expanded",
                            frequencies=self.node_expected[k]) for k, row in self.node_transition.items())
                        refused = any(r.get("plan_refused") is True or r.get("status_valid") is True and
                                      r.get("reported_state") not in (None, "run")
                                      for r in rows.values())
                        malformed = any(r.get("status_valid") is False and _finite(r.get("status_at")) and
                            r["status_at"] > self.node_transition.get(k, {}).get("status_at", self.clock())
                            for k, r in rows.items())
                        usb_alive = all(self._fresh(m) or k in self.usb_transition and
                            0 <= self.clock() - self.usb_transition[k] < FRESH_SECONDS
                            for k, m in self.members.items())
                        if not node_ready and (refused or malformed):
                            self._retire_locked("Node channel plan was rejected; restoring ordinary scans" if refused else
                                                "Node channel status was invalid; restoring ordinary scans")
                            action = "cleanup"
                        elif not usb_alive and self.phase == "settling":
                            self._retire_locked("USB channel receipt expired during handoff; restoring ordinary scans")
                            action = "cleanup"
                        elif not node_ready and not transition_alive:
                            self._retire_locked("Node channel handoff expired; restoring ordinary scans")
                            action = "cleanup"
                        elif all(self._fresh(m) for m in self.members.values()) and node_ready:
                            waiting = [deadline for _, deadline in self.retiring.values() if self.clock() < deadline]
                            if waiting:
                                # The exact shares already run. After a bounded
                                # wait they stand without the unreleased radio.
                                if self.phase == "settling":
                                    self.node_receipts = {key: dict(rows[key]) for key in self.node_targets}
                                self.state, self.phase, self.reason = "pending", "recovering", \
                                    "Waiting for previous radio ownership to restore"
                                self.deadline = max(waiting) + FRESH_SECONDS
                            else:
                                self.state, self.phase, self.reason, self.deadline = "active", "shared", \
                                    "Some enabled channels have no available radio" if self.uncovered else "", None
                                self.node_receipts = {key: dict(rows[key]) for key in self.node_targets}
                                self.recovery_state = ""
                                self.shared_since = self.clock()
                                self.balance_stable_since = self.clock()
                                self.balance_next_check = self.clock() + BALANCE_STABLE_SECONDS
                    elif self.phase == "shared":
                        for member in tuple(self.members.values()):
                            if not self._fresh(member):
                                self._quarantine_locked(member)
                        if any(not self._node_fresh(rows[k], phase="committed", frequencies=f)
                               for k, f in self.node_targets.items()):
                            self._request_topology_locked()
                        if self.shared_since is not None and self.clock() - self.shared_since >= HEALTHY_SECONDS:
                            self.recovery_attempts = 0
                        self._maybe_balance_locked(rows)
                generation = self.generation
            if action == "cleanup":
                self._cleanup()
                self._recover()
            elif action == "stage":
                if self._activity_stopped():
                    return
                if self.ticket is None:
                    self.ticket = self._node_call("begin_channel_shares", self.owner)
                ok = self.ticket is not None and self._node_call("stage_channel_shares",
                    self.ticket, dict(self.node_targets), generation)
                # A disappearing/replaced receiver can invalidate a ticket
                # between the snapshot and staging. That is distinct from a
                # native PLAN refusal or an invalid unchanged assignment.
                latest, inventory_valid = self._nodes(validate=True) if not ok else ({}, True)
                with self.lock:
                    if self.closed or self._activity_stopped():
                        return
                    if not ok:
                        if hasattr(self.nodes, "owner") and self.nodes.owner is not self.owner:
                            reason = "The recording owner changed; restoring ordinary scans"
                        elif not inventory_valid:
                            reason = "Node channel status was invalid; restoring ordinary scans"
                        elif self.node_recording_generation is not None and any(
                                row["recording_generation"] != self.node_recording_generation
                                for row in latest.values()):
                            reason = "The recording owner changed; restoring ordinary scans"
                        elif any(row.get("plan_refused") is True for row in latest.values()):
                            reason = "Node channel plan was rejected; restoring ordinary scans"
                        elif any(row.get("status_valid") is False and _finite(row.get("status_at"))
                                 for row in latest.values()):
                            reason = "Node channel status was invalid; restoring ordinary scans"
                        elif {key: (row["recording_generation"], row["legal_frequencies"])
                              for key, row in latest.items() if key not in self.suspended_nodes} != signatures:
                            reason = "Node channel ownership expired during handoff; restoring ordinary scans"
                        else:
                            reason = "Node channel handoff was refused; restoring ordinary scans"
                        self._retire_locked(reason)
                    elif generation == self.generation and not self.closed:
                        self.node_staged = True
            elif action == "commit":
                if self._activity_stopped():
                    return
                with self.lock:
                    replacement = set(f for m in self.members.values() if self._fresh(m) for f in m.current or ())
                ok = not self.node_rows or self._node_call("commit_channel_shares",
                    self.ticket, generation, replacement_frequencies=tuple(sorted(replacement)))
                with self.lock:
                    if ok and generation == self.generation and not self.retired and not self.closed:
                        self.node_transition = {k: dict(v) for k, v in self.node_rows.items()}
                        self.usb_transition = {k: m.receipt[3] for k, m in self.members.items() if m.receipt is not None}
                        for member in self.members.values():
                            self._set_current(member, member.desired)
                        self.state, self.phase, self.reason = "pending", "settling", "Applying exact channel shares"
                        self.deadline = self.clock() + TRANSITION_SECONDS

    def _observer(self, member):
        def completed(adapter, outcome, duration):
            with self.lock:
                generation = adapter.get("shared_generation")
                if self.closed or self.retired or self._activity_stopped() or type(generation) is not int or \
                        generation != self.generation or \
                        self.members.get(member.identity) is not member or _fingerprint(adapter) != member.fingerprint:
                    return
                actual = _frequencies(adapter.get("scan_freqs"))
                assigned = _frequencies(adapter.get("shared_assigned_freqs"))
                kind, token = adapter.get("shared_request_kind"), adapter.get("shared_request")
                expected = (generation, member.revision, token, kind, actual, assigned)
                if adapter.get("shared_generation") != generation or adapter.get("shared_revision") != member.revision or \
                        type(adapter.get("shared_revision")) is not int or \
                        adapter.get("scan_policy") != "selected-bands" or assigned != member.current or \
                        adapter.get("scan_result_bands") != member.fingerprint[4] or \
                        type(token) is not int or token <= 0 or member.pending_request != expected or \
                        kind not in ("full", "priority") or not actual or not set(actual).issubset(assigned) or \
                        member.plan.proxy is None or member.plan.proxy.state != "ready":
                    return
                if not _finite(duration) or duration < 0:
                    member.pending_request = None
                    member.receipt = None
                    self._retire_locked("Invalid shared scan receipt; restoring ordinary scans")
                    return
                if outcome != "completed":
                    if outcome in ("aborted", "deadline"):
                        self._stall_failure_locked(member, adapter, "aborted" if outcome == "aborted" else "timeout")
                    member.pending_request = None
                    member.receipt = None
                    self._quarantine_locked(member)
                    return
                steady = member.pending_steady
                member.pending_request = None
                member.pending_steady = False
                if member.schedule is None or not member.schedule.succeeded(kind, actual):
                    self._retire_locked("Invalid shared scan receipt; restoring ordinary scans")
                    return
                member.last_success = self.clock()
                if kind == "priority":
                    # A preferred subset proves only that request. It cannot
                    # renew full coverage or distort the full-share cost.
                    return
                if actual != member.current:
                    self._retire_locked("Invalid shared scan receipt; restoring ordinary scans")
                    return
                member.receipt = (generation, member.revision, actual, self.clock())
                if actual:
                    measured = adapter.get("scan_execution_seconds")
                    reliable = _finite(measured) and 0 < measured <= managed_scan.RPC_TIMEOUT + 15.
                    member.cost_ms = max(.1, min(60000., (measured if reliable else duration) * 1000 / len(actual)))
                    if reliable and steady and self.state == "active" and self.phase == "shared":
                        member.cost_samples = (member.cost_samples + ((self.clock(), member.cost_ms),))[-BALANCE_SAMPLES:]
                if not member.ready and actual == member.fingerprint[5]:
                    self._stall_completed_locked(member)
                    member.ready, member.ready_since = True, self.clock()
                    self.deadline = self.clock() + TRANSITION_SECONDS
                    self._stage_usb_locked()
        return completed

    def _internal_observer(self, fingerprint, token):
        # Observational evidence only; it cannot qualify or reduce a share.
        def completed(adapter, outcome, duration):
            with self.lock:
                if self.closed or self.retired or self._activity_stopped() or \
                        self.internal_tokens.get(fingerprint) != token or \
                        fingerprint not in self.internal or _fingerprint(adapter) != fingerprint:
                    return
                if outcome == "completed" and _finite(duration) and duration >= 0 and \
                        "scan_freqs" not in adapter and "scan_selection" not in adapter and \
                        adapter.get("scan_policy") in (None, "", "auto"):
                    self.internal_receipts[fingerprint] = self.clock()
                else:
                    self.internal_receipts.pop(fingerprint, None)
        return completed

    def _seats_locked(self, eligible):
        """Keep the working inventory separate from healthy spares that must wait for a seat.

        The connection guard keeps its separate capacity; adapters it already holds come first."""
        if len(eligible) <= MAX_USB_SHARES:
            return eligible, {}
        # Keep exhausted attachments in inventory for ordinary fallback and
        # status, but rank only radios that can still take or retain a lease.
        overdue = {member.identity for member, deadline in self.retiring.values() if self.clock() >= deadline}
        candidates = [identity for identity, (fp, _) in eligible.items()
                      if self._member_locked(identity) is not None or identity not in overdue and (
                          not self._resting_locked(identity) or self._stall_pending_locked(identity, fp) or
                          self._replacement_locked(identity, fp))]
        order = sorted(candidates, key=lambda identity: (
            not self.held(eligible[identity][1]["interface"]), self._member_locked(identity) is None,
            -len(eligible[identity][0][5]), identity))
        spares = set(order[MAX_USB_SHARES:])
        return ({identity: item for identity, item in eligible.items() if identity not in spares},
                {identity: item for identity, item in eligible.items() if identity in spares})

    def attach(self, adapters):
        if not self.enabled or self.incompatible or self.closed or self._activity_stopped():
            return adapters
        if not isinstance(adapters, (list, tuple)) or len(adapters) > MAX_PARTICIPANTS or \
                any(not isinstance(a, dict) for a in adapters):
            with self.lock:
                self._retire_locked("Adapter inventory is unavailable; restoring ordinary scans")
            self._tick()
            return adapters
        with self.operations:
            if self.closed or self._activity_stopped():
                return adapters
            eligible = dict((fp[0], (fp, a)) for fp, a in self._eligible(adapters))
            fallback = dict((fp[0], (fp, a)) for fp, a in self._eligible(adapters, allow_connected=True))
            internal = dict(self._eligible(adapters, internal=True))
            with self.lock:
                eligible, spare = self._seats_locked(eligible)
                self.internal = internal
                self.internal_inventory = tuple(_fingerprint(a) for a in adapters
                                                if a.get("external") is False and not a.get("disabled"))
                # Turning a radio off invalidates its observational evidence,
                # without changing its independent scan policy or plan targets.
                observable = {fp for fp, adapter in internal.items() if not adapter.get("disabled")}
                self.internal_receipts = {fp: stamp for fp, stamp in self.internal_receipts.items() if fp in observable}
                self.internal_tokens = {fp: token for fp, token in self.internal_tokens.items() if fp in observable}
                for fp in observable:
                    if fp not in self.internal_tokens:
                        self.next_internal_token += 1
                        self.internal_tokens[fp] = self.next_internal_token
                self.independent_participant_count = sum(a.get("external") is True and a.get("radio_id") not in eligible
                                                         for a in adapters)
                self.inventory = eligible
                self.fallback_inventory = fallback
                for identity, record in self.stalls.items():
                    candidate = eligible.get(identity)
                    if candidate is None or _incarnation(candidate[0]) != record.incarnation:
                        # Hotplug, identity drift, and connectivity are not scan
                        # failures and cannot carry a queued reset onto a link.
                        if record.state in ("queued", "recovering", "verifying", "verified"):
                            record.state = "interrupted"
                # Temporary ineligibility (for example an external connection)
                # is not an unplug. Keep Power guard's intent for the physical
                # device even while it is outside the shared scan inventory.
                present = [tuple(a.get(k) for k in ("radio_id", "interface", "phy", "ifindex",
                                                   "usb_id", "driver", "mac")) for a in adapters]
                self.tuning_eased = {identity for identity in self.tuning_eased if identity in present}
                for identity, (fp, _) in (*eligible.items(), *spare.items()):
                    self._target_locked(("usb", identity), fp[5])
                if not self.retired:
                    self._reconcile_locked()
            self._tick()
            with self.lock:
                out = []
                for adapter in adapters:
                    fp = _fingerprint(adapter)
                    member = self._member_locked(adapter.get("radio_id"))
                    if member is None and self.retired:
                        member = next((m for m in self.members.values() if any(adapter.get(k) and
                            adapter.get(k) == m.original.get(k) for k in ("interface", "phy"))), None)
                    if self.retired and self.ordinary_restored and "scan_selection" in adapter:
                        # The independent selected-band controller may resume
                        # only after every old Shared lease is confirmed gone.
                        # A late scanner using its pinned old plan stays paused.
                        out.append(_ordinary(adapter))
                    elif member is not None:
                        out.append(dict(adapter, scan_plan=member.plan, shared_scan=True,
                                        scan_observer=self._observer(member)))
                    elif self._ordinary_fallback_locked(adapter):
                        out.append(_ordinary(adapter))
                    elif adapter.get("radio_id") in spare and not self.retired:
                        out.append(dict(adapter, scan_plan=self.paused, shared_scan=True))
                    elif (not self.retired and adapter.get("radio_id") in eligible and self._seats_full_locked()) or \
                            any(self._collides(adapter, m) for m, _ in self.retiring.values()) or \
                            fp is not None and (not self.retired or "scan_selection" in adapter or
                                self.clock() < self.quarantined.get(fp[0], 0.)) and (fp[0] in self.quarantined or
                                self.physical_failures.get(adapter.get("radio_id"), 0) >= MAX_PHYSICAL_FAILURES):
                        out.append(dict(adapter, scan_plan=self.paused, shared_scan=True))
                    elif fp in self.internal_tokens:
                        out.append(dict(adapter, scan_observer=self._internal_observer(fp, self.internal_tokens[fp])))
                    else:
                        out.append(adapter)
                return out

    def observe(self, adapters):
        return None

    def tuning_wanted(self, member):
        with self.lock:
            return self.tuning_enabled and _incarnation(member.fingerprint) not in self.tuning_eased

    def ease_tuning(self, interface):
        """Power guard queues an undo on this physical radio's scan owner."""
        with self.lock:
            if self.closed or self.retired or not self.tuning_enabled:
                return False
            member = next((m for m in self.members.values() if m.original["interface"] == interface), None)
            if member is None or _incarnation(member.fingerprint) in self.tuning_eased:
                return False
            self.tuning_eased.add(_incarnation(member.fingerprint))
            if member.plan.proxy is not None:
                member.plan.proxy.set_tuning(False)
            return True

    def tuning_status(self):
        """A snapshot only: no helper calls, scans, or ownership changes."""
        with self.lock:
            if not self.tuning_enabled or self.incompatible:
                return {}
            result = {}
            for member in self.members.values():
                proxy = member.plan.proxy
                desired = _incarnation(member.fingerprint) not in self.tuning_eased
                status = dict(getattr(proxy, "tuning_status", {}) or {})
                if self.closed or self.retired or member.plan.closed or proxy is None or proxy.state != "ready":
                    status = {"state": "pending"}
                elif getattr(proxy, "tuning_applied", None) is not desired:
                    status = {"state": "pending"}
                if status.get("state") == "eased":
                    status["eased"] = True
                elif status.get("state") != "applied":
                    status["error"] = status.get("state", "pending")
                result[member.original["interface"]] = status
            return result

    def _coverage_status_locked(self):
        """Explain residual work without treating independent scans as ownership.

        A recent ordinary scan only shows that an internal radio is operating
        and can visit its enabled frequencies. It does not prove per-channel
        reception or permit reducing a controlled share or its remembered target.
        """
        now, independent, fresh_count = self.clock(), set(), 0
        residual = set(self.uncovered)
        if not self.closed and not self.retired and not self._activity_stopped() and _finite(now):
            for fingerprint, adapter in self.internal.items():
                stamp = self.internal_receipts.get(fingerprint)
                if adapter.get("disabled") or not _finite(stamp) or not 0 <= now - stamp < FRESH_SECONDS:
                    continue
                fresh_count += 1
                if residual:
                    independent.update(residual.intersection(fingerprint[5]))
        unserved = residual - independent
        return {"uncovered_independent_channels": len(independent),
                "uncovered_unserved_channels": len(unserved),
                "uncovered_independent_bands": tuple(b for b in BANDS
                    if any(frequency_band(f) == b for f in independent)),
                "uncovered_unserved_bands": tuple(b for b in BANDS
                    if any(frequency_band(f) == b for f in unserved)),
                "internal_scan_fresh_count": fresh_count}

    @property
    def status(self):
        with self.lock:
            profile = self.history.snapshot() if self.history is not None else None
            priority = self._priority_members_locked(profile)
            full_count = (sum(bool(member.current) for member in self.members.values()) - len(priority)
                          if not self.closed and not self.retired and self.state == "active" and self.phase == "shared"
                          else 0)
            remaining = None
            if self.retired and self.recovery_state in ("stabilizing", "backoff"):
                now = self.clock()
                until = max(now if self.recovery_due is None else self.recovery_due,
                            (now if self.recovery_stable_at is None else self.recovery_stable_at) +
                            RECOVERY_STABLE_SECONDS)
                remaining = min(300., max(0., until - now))
            ordinary = {identity for identity, (_, adapter) in self.inventory.items()
                        if self._ordinary_fallback_locked(adapter)}
            ordinary.update(k for k, member in self.waiting.items() if self._waiting_auto_locked(member))
            waiting = bool(self.waiting) and not (self.retired or self.closed)
            state = "pending" if waiting and not self.members and not self.node_rows else self.state
            return {"policy": "shared", "state": "stopped" if self.closed else state,
                    "visit_mode": self.visit_mode, "priority_usb_participant_count": len(priority),
                    "full_usb_participant_count": full_count,
                    "phase": self.phase, "generation": self.generation,
                    "reason": managed_scan.Capacity.message if waiting else self.reason,
                    "ordinary_restored": self.ordinary_restored,
                    "reason_code": self.reason_code, "recovery_state": self.recovery_state,
                    "recovery_attempts": self.recovery_attempts, "recovery_max_attempts": RECOVERY_LIMIT,
                    "recovery_remaining_seconds": remaining,
                    "usb_stall_recovery": [{"interface": self.fallback_inventory[identity][1]["interface"],
                        "state": record.state, "failure_streak": record.failures, "attempts": record.attempts,
                        "max_attempts": STALL_RECOVERY_LIMIT, "last_failure": record.last_failure,
                        "last_failure_phase": record.last_failure_phase,
                        "remaining_seconds": max(0., STALL_RECOVERY_SECONDS - (self.clock() - record.last_attempt))
                            if record.state == "queued" and record.last_attempt is not None else 0.}
                        for identity, record in self.stalls.items() if identity in self.fallback_inventory],
                    "topology_epoch": self.topology_epoch,
                    "quarantined_participant_count": min(MAX_PARTICIPANTS, len(self.suspended_nodes) + sum(
                        k not in ordinary and self._member_locked(k) is None and (k in self.quarantined or
                            self.physical_failures.get(k, 0) >= MAX_PHYSICAL_FAILURES)
                        for k in self.inventory)),
                    "recovering_participant_count": len(self.retiring),
                    "popular_history_ready": self.popular_history_ready,
                    "popular_channel_count": self.popular_channel_count,
                    "independent_participant_count": min(64, self.independent_participant_count + self.independent_node_count +
                        len(self.suspended_nodes) + len(self.internal_inventory) + len(ordinary)),
                    "independent_count_known": self.independent_count_known,
                    "internal_scan_independent_count": len(self.internal_inventory),
                    "internal_background_uncontrolled": bool(self.internal_inventory),
                    "participant_count": len(self.members) + len(self.node_rows),
                    "usb_participant_count": len(self.members), "node_participant_count": len(self.node_rows),
                    "fixed_participant_count": len(self.fixed), "uncovered_channels": len(self.uncovered),
                    **self._coverage_status_locked(),
                    "assignments": [{"interface": m.original["interface"], "channels": len(m.current or ()),
                        "bands": tuple(b for b in BANDS if any(frequency_band(f) == b for f in m.current or ()))}
                        for m in list(self.members.values())[:MAX_PARTICIPANTS]]}

    def close(self):
        with self.operations:
            with self.lock:
                self.closed = True
                self.generation += 1
                self.deadline = None
                self.balance_stable_since = self.balance_candidate = self.balance_plan = None
                for member in self.members.values():
                    member.cost_samples, member.pending_steady = (), False
                self.recoverable, self.recovery_state, self.recovery_due = False, "", None
                for member in (*self.members.values(), *self.waiting.values(),
                               *(member for member, _ in self.retiring.values())):
                    member.plan.stopping = True
            self._cleanup()
            if self.guard is not None:
                self.guard.close()
            if self.history is not None:
                self.history.close()
