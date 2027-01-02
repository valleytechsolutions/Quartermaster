"""Small, bounded drive counters. No network names, addresses, coordinates or keys are kept here."""

import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time

from quartermaster import __version__
from quartermaster.system.bluetooth_health import snapshot as bluetooth_snapshot
from quartermaster.system.process_health import ProcessHealth
from quartermaster.system.scan_status import SCAN_OUTCOMES, FAILURE_CATEGORIES, SCAN_FAILURE_PHASES, checked_failure

MAX_RADIOS = 16
MAX_BYTES = 64 * 1024
MAX_DEPTH = 12
MAX_FREQUENCIES = 512
COUNTERS = ("observations", "new", "with_fix", "without_fix", "filtered", "waiting", "late", "errors")
CHANNEL_PRIORITY_STATES = ("no-history", "incompatible", "no-adapter", "pending", "active", "failed", "stopped")
SHARED_REASON_CODES = frozenset(("handoff-timeout", "node-expired", "scope-changed", "ownership-timeout",
                                "inventory-unavailable", "scan-failed", "plan-rejected", "invalid-receipt",
                                "invalid-plan", "capacity-limit", "owner-changed", "retry-exhausted"))
SHARED_RECOVERY_STATES = frozenset(("restoring", "stabilizing", "backoff", "retrying", "exhausted", "terminal"))
USB_STALL_STATES = frozenset(("suspected", "queued", "recovering", "verifying", "verified", "unsupported",
                              "exhausted", "failed", "clear", "interrupted"))
STORAGE_PRESSURE_COUNTS = ("skipped_wifi", "skipped_ble", "skipped_bt", "skipped", "pauses", "resumes")
ALERT_DETECTION_COUNTS = ("sweep_pending_observations", "sweep_dropped", "sweep_observations_dropped",
                          "sweep_unknown_dropped")


def alert_detection_snapshot(status):
    """Only bounded numeric compound-check facts, never observation payloads."""
    if not isinstance(status, dict):
        return {}
    return {key: status[key] for key in ALERT_DETECTION_COUNTS
            if type(status.get(key)) is int and 0 <= status[key] < 2 ** 63}


def storage_pressure_snapshot(status):
    """Keep recording-gap counters without filesystem paths or raw errors."""
    if not isinstance(status, dict) or type(status.get("paused")) is not bool:
        return None
    reason = status.get("reason")
    if not isinstance(reason, str) or reason not in ("", "full", "readonly", "failed", "restart"):
        return None
    if any(type(status.get(key)) is not int or not 0 <= status[key] < 2 ** 63
           for key in STORAGE_PRESSURE_COUNTS):
        return None
    if status["skipped"] != sum(status[key] for key in ("skipped_wifi", "skipped_ble", "skipped_bt")) or \
            status["resumes"] > status["pauses"]:
        return None
    return {"paused": status["paused"], "reason": reason,
            **{key: status[key] for key in STORAGE_PRESSURE_COUNTS}}


def usb_stall_snapshot(status):
    """Keep bounded recovery outcomes without interface names or identity fields."""
    rows = status.get("usb_stall_recovery") if isinstance(status, dict) else None
    if not isinstance(rows, list) or len(rows) > 128:
        return []
    out = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("state"), str) or row["state"] not in USB_STALL_STATES:
            continue
        item = {"state": row["state"]}
        attempts, limit = row.get("attempts"), row.get("max_attempts")
        if type(attempts) is int and type(limit) is int and 0 <= attempts <= limit <= 2:
            item.update(attempts=attempts, max_attempts=limit)
        streak = row.get("failure_streak")
        if type(streak) is int and 0 <= streak <= 255:
            item["failure_streak"] = streak
        remaining = row.get("remaining_seconds")
        if type(remaining) in (int, float) and 0 <= remaining <= 60 and math.isfinite(remaining):
            item["remaining_seconds"] = round(remaining, 1)
        cause = row.get("last_failure")
        if isinstance(cause, str) and cause in FAILURE_CATEGORIES:
            item["last_failure"] = cause
        phase = row.get("last_failure_phase")
        if isinstance(phase, str) and phase in SCAN_FAILURE_PHASES:
            item["last_failure_phase"] = phase
        out.append(item)
    return out


def shared_recovery_snapshot(status):
    """Retain only fixed recovery codes and bounded counts, never exception text."""
    if not isinstance(status, dict) or status.get("policy") != "shared":
        return {}
    out = {}
    for key, allowed in (("reason_code", SHARED_REASON_CODES), ("recovery_state", SHARED_RECOVERY_STATES)):
        value = status.get(key)
        if isinstance(value, str) and value in allowed:
            out[key] = value
    attempts, limit = status.get("recovery_attempts"), status.get("recovery_max_attempts")
    if type(attempts) is int and type(limit) is int and 0 <= attempts <= limit <= 3:
        out.update(recovery_attempts=attempts, recovery_max_attempts=limit)
    remaining = status.get("recovery_remaining_seconds")
    if type(remaining) in (int, float) and 0 <= remaining <= 300 and math.isfinite(remaining):
        out["recovery_remaining_seconds"] = round(remaining, 1)
    return out


def shared_coverage_snapshot(status):
    """Keep complete residual classifications, never infer exact internal airtime."""
    if not isinstance(status, dict) or status.get("policy") != "shared":
        return {}
    keys = ("uncovered_channels", "uncovered_independent_channels", "uncovered_unserved_channels")
    counts = [status.get(key) for key in keys]
    if not all(type(value) is int and 0 <= value <= MAX_FREQUENCIES for value in counts):
        return {}
    if counts[1] + counts[2] != counts[0]:
        return {}
    fresh = status.get("internal_scan_fresh_count")
    if type(fresh) is not int or not 0 <= fresh <= 32:
        return {}
    internal, independent = status.get("internal_scan_independent_count"), status.get("independent_participant_count")
    if fresh and (type(internal) is not int or not fresh <= internal <= 32 or
                  type(independent) is not int or not fresh <= independent <= 64 or
                  status.get("independent_count_known", True) is not True):
        return {}
    if counts[1] and not fresh:
        return {}
    out = {keys[1]: counts[1], keys[2]: counts[2], "internal_scan_fresh_count": fresh}
    for key, count in (("uncovered_independent_bands", counts[1]), ("uncovered_unserved_bands", counts[2])):
        bands = status.get(key)
        if not isinstance(bands, (tuple, list)) or len(bands) > 3 or \
                any(type(band) is not str or band not in ("2.4", "5", "6") for band in bands):
            return {}
        if tuple(bands) != tuple(band for band in ("2.4", "5", "6") if band in bands) or \
                bool(bands) != bool(count) or len(bands) > count:
            return {}
        out[key] = tuple(bands)
    return out


def channel_priority_snapshot(status):
    """Keep bounded optional scheduling evidence, never radio or observation identities."""
    if not isinstance(status, dict) or status.get("state") not in CHANNEL_PRIORITY_STATES:
        return None
    out = {"state": status["state"]}
    if status.get("policy") == "coordinated":
        out["policy"] = "coordinated"
        age = status.get("anchor_age_seconds")
        if type(age) in (int, float) and 0 <= age <= 31_536_000 and math.isfinite(age):
            out["anchor_age_seconds"] = round(age, 1)
    if status.get("policy") == "shared":
        out["policy"] = "shared"
        mode = status.get("visit_mode")
        if isinstance(mode, str) and mode in ("auto", "popular", "coordinated"):
            out["visit_mode"] = mode
        priority, full = status.get("priority_usb_participant_count"), status.get("full_usb_participant_count")
        if (type(priority) is int and type(full) is int and 0 <= priority <= 32 and 0 <= full <= 32
                and priority + full <= 32 and (priority + full == 0 or
                    status.get("state") == "active" and status.get("phase") == "shared")):
            out.update(priority_usb_participant_count=priority, full_usb_participant_count=full)
        out.update(shared_recovery_snapshot(status))
        stalls = usb_stall_snapshot(status)
        if stalls:
            out["usb_stall_recovery"] = stalls
        if status.get("phase") in ("preparing", "expanding", "settling", "shared", "recovering", "restoring", "ordinary", "independent"):
            out["phase"] = status["phase"]
        # Counts describe the plan, not RF coverage. Never copy assignment
        # interfaces, node identifiers, frequency lists or free-form reasons.
        for key in ("participant_count", "fixed_participant_count", "usb_participant_count", "node_participant_count",
                    "internal_scan_independent_count"):
            value = status.get(key)
            if type(value) is int and 0 <= value <= 32:
                out[key] = value
        for key, limit in (("uncovered_channels", MAX_FREQUENCIES), ("generation", 2_147_483_647),
                           ("independent_participant_count", 64), ("quarantined_participant_count", 32),
                           ("recovering_participant_count", 64), ("topology_epoch", 2_147_483_647),
                           ("popular_channel_count", 9)):
            value = status.get(key)
            if type(value) is int and 0 <= value <= limit:
                out[key] = value
        if type(status.get("popular_history_ready")) is bool:
            out["popular_history_ready"] = status["popular_history_ready"]
        if type(status.get("internal_background_uncontrolled")) is bool:
            out["internal_background_uncontrolled"] = status["internal_background_uncontrolled"]
        if status.get("independent_count_known", True) is not True:
            out["independent_count_known"] = False
            out.pop("independent_participant_count", None)
        out.update(shared_coverage_snapshot(status))
    if status.get("phase") in ("full", "priority"):
        out["phase"] = status["phase"]
    for key in ("full_sweeps", "priority_sweeps", "priority_passes", "history_channels"):
        value = status.get(key)
        if type(value) is int and 0 <= value <= 1_000_000:
            out[key] = value
    age = status.get("full_age_seconds")
    if type(age) in (int, float) and 0 <= age <= 31_536_000 and math.isfinite(age):
        out["full_age_seconds"] = round(age, 1)
    if type(status.get("history_truncated")) is bool:
        out["history_truncated"] = status["history_truncated"]
    failure = checked_failure({"phase": status.get("failure_phase"), "category": status.get("failure_category")})
    if failure:
        out["failure_phase"], out["failure_category"] = failure["phase"], failure["category"]
    restored = (status.get("ordinary_restored") is True or status.get("reason") ==
                "Popular channels unavailable; ordinary scans restored")
    if status.get("policy") == "shared":
        restored = (status.get("ordinary_restored") is True and status.get("state") == "failed" and
                    status.get("phase") == "ordinary")
    if restored:
        out["ordinary_restored"] = True
    return out


def radio_info(adapter):
    """Allow only hardware facts, not free-form device labels or USB serial numbers."""
    driver, usb = adapter.get("driver", ""), adapter.get("usb_id", "")
    return {"driver": driver if isinstance(driver, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", driver) else "",
            "usb_id": usb if isinstance(usb, str) and re.fullmatch(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{4}", usb) else "",
            "external": bool(adapter.get("external")),
            "bands": [b for b in ("2.4", "5", "6") if b in (adapter.get("bands") or ())]}


def path_for(log):
    log = Path(log)
    return log.with_name(log.name.replace(".wigle.csv", ".performance.json"))


def write(path, data):
    """Replace one small report atomically; never truncate the last complete copy."""
    path = Path(path)
    raw = (json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise ValueError("Performance report is too large")
    fd, name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    finally:
        tmp.unlink(missing_ok=True)


def _numbers(source, target, counts=(), measures=(), nullable=()):
    for key in counts + measures + nullable:
        if key not in source:
            continue
        value = source[key]
        if value is None and key in nullable:
            target[key] = None
            continue
        if type(value) not in ((int,) if key in counts else (int, float)) or value < 0 or not math.isfinite(value):
            raise ValueError("Invalid performance measurement")
        target[key] = value


# Stop + save in order: ending the scans, log parts still being finished, the last part, and the summary.
SAVE_STEPS = ("radios_seconds", "earlier_parts_seconds", "last_part_seconds", "summary_seconds")
SOURCE_STOP = ("receiver_requested_at_seconds", "fleet_stop_at_seconds", "fleet_stop_seconds",
               "receiver_stop_at_seconds", "receiver_stop_seconds")


def _report(found):
    """Validate every displayed shape and copy only known, non-identifying report fields."""
    if not isinstance(found, dict) or type(found.get("schema")) is not int or found["schema"] != 1:
        raise ValueError("Invalid performance schema")
    clean = {"schema": 1}
    _numbers(found, clean, ("gps_losses", "syncs", "rows", "parts", "skipped_no_fix"),
             ("seconds", "gps_missing_seconds", "gps_longest_gap_seconds", "sync_seconds",
              "sync_max_seconds", "save_seconds"))
    for key in ("complete", "monitor_enabled"):
        if key in found:
            if type(found[key]) is not bool:
                raise ValueError("Invalid performance flag")
            clean[key] = found[key]
    if "version" in found:
        if not isinstance(found["version"], str) or len(found["version"]) > 64:
            raise ValueError("Invalid performance version")
        clean["version"] = found["version"]
    if "channel_priority" in found:
        priority = channel_priority_snapshot(found["channel_priority"])
        if priority is not None:
            clean["channel_priority"] = priority
    if "bluetooth_recovery" in found:
        status = bluetooth_snapshot(found["bluetooth_recovery"])
        if status is not None:
            clean["bluetooth_recovery"] = status
    if "storage_pressure" in found:
        status = storage_pressure_snapshot(found["storage_pressure"])
        if status is not None:
            clean["storage_pressure"] = status
    if "alert_detection" in found:
        status = alert_detection_snapshot(found["alert_detection"])
        if status:
            clean["alert_detection"] = status
    if "save_steps" in found:
        if not isinstance(found["save_steps"], dict):
            raise ValueError("Invalid save measurements")
        clean["save_steps"] = {}
        _numbers(found["save_steps"], clean["save_steps"], measures=SAVE_STEPS)
    if "source_stop" in found:
        if not isinstance(found["source_stop"], dict):
            raise ValueError("Invalid source stop measurements")
        clean["source_stop"] = {}
        _numbers(found["source_stop"], clean["source_stop"], measures=SOURCE_STOP)
    if "process" in found:
        if not isinstance(found["process"], dict):
            raise ValueError("Invalid process measurements")
        clean["process"] = {}
        _numbers(found["process"], clean["process"],
                 ("samples", "rss_bytes", "peak_rss_bytes", "swap_bytes", "peak_sampled_swap_bytes", "major_faults"),
                 ("cpu_seconds",))
    if "radios" in found:
        radios = found["radios"]
        if not isinstance(radios, list) or len(radios) > MAX_RADIOS + 1:
            raise ValueError("Invalid performance radios")
        clean["radios"] = []
        for radio in radios:
            if not isinstance(radio, dict):
                raise ValueError("Invalid performance radio")
            item = {}
            _numbers(radio, item, COUNTERS + ("sweeps", "scan_errors"),
                     ("sweep_seconds", "sweep_max", "processing_seconds"))
            if "scan_outcomes" in radio:
                outcomes = radio["scan_outcomes"]
                if not isinstance(outcomes, dict) or any(key not in SCAN_OUTCOMES for key in outcomes):
                    raise ValueError("Invalid scan outcomes")
                item["scan_outcomes"] = {}
                _numbers(outcomes, item["scan_outcomes"], SCAN_OUTCOMES)
            for key, pattern in (("name", r"(?:Radio [0-9]{1,2}|Monitor pool)"),
                                 ("driver", r"[A-Za-z0-9_-]{0,32}"),
                                 ("usb_id", r"(?:[0-9a-fA-F]{4}:[0-9a-fA-F]{4})?")):
                if key in radio:
                    if not isinstance(radio[key], str) or not re.fullmatch(pattern, radio[key]):
                        raise ValueError("Invalid performance radio label")
                    item[key] = radio[key]
            if "external" in radio:
                if type(radio["external"]) is not bool:
                    raise ValueError("Invalid performance radio flag")
                item["external"] = radio["external"]
            if "bands" in radio:
                bands = radio["bands"]
                if not isinstance(bands, list) or len(bands) > 3 or any(b not in ("2.4", "5", "6") for b in bands):
                    raise ValueError("Invalid performance radio bands")
                item["bands"] = list(bands)
            clean["radios"].append(item)
    if "monitor" in found:
        monitor = found["monitor"]
        if not isinstance(monitor, dict):
            raise ValueError("Invalid performance monitor")
        clean["monitor"] = item = {}
        if "debug" in monitor:
            if type(monitor["debug"]) is not bool:
                raise ValueError("Invalid monitor debug flag")
            item["debug"] = monitor["debug"]
        _numbers(monitor, item, ("queue_dropped",), nullable=("cpu", "parse_us", "switch_gap_ms", "coverage_age"))
        if "dwell_policy" in monitor:
            if monitor["dwell_policy"] not in ("unchanged", "independent-popular"):
                raise ValueError("Invalid monitor dwell policy")
            item["dwell_policy"] = monitor["dwell_policy"]
        for key, maximum in (("dwell_weighted_channels", 384), ("dwell_cycle_budget_ms", 12000)):
            if key in monitor:
                if type(monitor[key]) is not int or not 0 <= monitor[key] <= maximum:
                    raise ValueError("Invalid monitor dwell measurement")
                item[key] = monitor[key]
        if "coverage" in monitor:
            coverage = monitor["coverage"]
            if not isinstance(coverage, list) or len(coverage) > MAX_RADIOS:
                raise ValueError("Invalid performance coverage")
            item["coverage"] = []
            for entry in coverage:
                if not isinstance(entry, dict):
                    raise ValueError("Invalid performance coverage entry")
                measured = {}
                _numbers(entry, measured, ("tune_failures", "received", "dropped", "lost_batches"))
                for key in ("enabled_frequencies", "planned_frequencies"):
                    if key in entry:
                        frequencies = entry[key]
                        if not isinstance(frequencies, list) or len(frequencies) > MAX_FREQUENCIES or any(
                                type(f) is not int or not (2412 <= f <= 2484 or 4900 <= f <= 7125)
                                for f in frequencies):
                            raise ValueError("Invalid monitor debug frequencies")
                        measured[key] = list(frequencies)
                bands = entry.get("bands", {})
                if not isinstance(bands, dict) or any(b not in ("2.4", "5", "6") for b in bands):
                    raise ValueError("Invalid performance coverage bands")
                if "bands" in entry:
                    measured["bands"] = {}
                for band, stats in bands.items():
                    if not isinstance(stats, dict):
                        raise ValueError("Invalid performance band measurements")
                    values = {}
                    _numbers(stats, values, ("visits",), nullable=("oldest_seconds",))
                    if "frequencies" in stats:
                        frequencies = stats["frequencies"]
                        if not isinstance(frequencies, list) or len(frequencies) > MAX_FREQUENCIES or any(
                                type(f) is not int or not 2400 <= f < 7126 for f in frequencies):
                            raise ValueError("Invalid performance frequencies")
                        values["frequencies"] = list(frequencies)
                    measured["bands"][band] = values
                item["coverage"].append(measured)
    return clean


def monitor_snapshot(status):
    """Copy only shareable measurements from DeepScan.status; omit malformed optional metrics."""
    if not isinstance(status, dict):
        return None
    stats = status.get("stats") or {}
    if not isinstance(stats, dict):
        return None
    monitor = {key: stats.get(key) for key in ("cpu", "parse_us", "switch_gap_ms")}
    monitor.update(coverage=status.get("coverage", []), coverage_age=status.get("coverage_age"),
                   queue_dropped=status.get("queue_dropped", 0))
    if status.get("dwell_policy") in ("unchanged", "independent-popular"):
        monitor["dwell_policy"] = status["dwell_policy"]
    for key, maximum in (("dwell_weighted_channels", 384), ("dwell_cycle_budget_ms", 12000)):
        if type(status.get(key)) is int and 0 <= status[key] <= maximum:
            monitor[key] = status[key]
    if status.get("debug") is True:
        listeners = status.get("listeners") or []
        if not isinstance(listeners, list) or not isinstance(monitor["coverage"], list) or \
                len(listeners) > MAX_RADIOS or len(monitor["coverage"]) > MAX_RADIOS:
            return None
        measured = {item["interface"]: item for item in monitor["coverage"]
                    if isinstance(item, dict) and isinstance(item.get("interface"), str)}
        coverage = []
        for item in listeners:
            if not isinstance(item, dict) or not isinstance(item.get("interface"), str):
                return None
            coverage.append(dict(measured.get(item["interface"], {}),
                                 enabled_frequencies=item.get("enabled_frequencies", []),
                                 planned_frequencies=item.get("planned_frequencies", [])))
        monitor.update(debug=True, coverage=coverage)
    try:
        return _report({"schema": 1, "monitor": monitor})["monitor"]
    except (ValueError, OverflowError):
        return None


def _check_depth(raw):
    """Bound parser nesting before decoding, while ignoring braces inside JSON strings."""
    depth, quoted, escaped = 0, False, False
    for char in raw:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise ValueError("Performance report is too deeply nested")
        elif char in "]}":
            depth -= 1


def read(log):
    try:
        with path_for(log).open("rb") as source:
            raw = source.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return None
        raw = raw.decode("utf-8-sig")
        _check_depth(raw)
        return _report(json.loads(raw))
    except (OSError, ValueError, UnicodeError, OverflowError, RecursionError):
        return None


class DrivePerformance:
    def __init__(self, clock=time.monotonic, *, health=None):
        self.clock = clock
        self.health = health if health is not None else ProcessHealth()
        self.lock = threading.Lock()
        self.radios = {}
        self.started = self.ended = None
        self.gps_at = None
        self.gps_ok = False
        self.gps_missing = self.gps_longest = self.gps_gap = 0.0
        self.gps_losses = 0
        self.had_fix = False
        self.syncs = self.sync_seconds = self.sync_max = 0

    def _radio(self, adapter):
        # Interface names stay in memory only. Some Linux interface names contain a MAC address.
        key = adapter.get("interface") or "unattributed"
        if key not in self.radios and len(self.radios) >= MAX_RADIOS:
            key = "other"
        if key not in self.radios:
            info = radio_info(adapter) if key != "other" else radio_info({})
            label = "Monitor pool" if adapter.get("monitor_pool") else "Radio %d" % (len(self.radios) + 1)
            self.radios[key] = dict(info, name=label, **{k: 0 for k in COUNTERS}, sweeps=0,
                                    sweep_seconds=0.0, sweep_max=0.0, scan_errors=0, processing_seconds=0.0)
        return self.radios[key]

    def batch(self, adapter, counts, seconds):
        # Proc reads are rate-limited and never hold the scan/GPS counters lock.
        self.health.snapshot()
        with self.lock:
            if self.ended is not None:
                return
            radio = self._radio(adapter)
            for key in COUNTERS:
                radio[key] += counts.get(key, 0)
            radio["processing_seconds"] += max(0.0, seconds)

    def sweep(self, adapter, seconds, success, *, outcome=None):
        with self.lock:
            if self.ended is not None:
                return
            radio = self._radio(adapter)
            if outcome in SCAN_OUTCOMES:
                measured = radio.setdefault("scan_outcomes", {key: 0 for key in SCAN_OUTCOMES})
                if success:
                    measured[outcome] += 1
            if success:
                radio["sweeps"] += 1
                radio["sweep_seconds"] += max(0.0, seconds)
                radio["sweep_max"] = max(radio["sweep_max"], seconds)
            else:
                radio["scan_errors"] += 1

    def gps(self, usable):
        with self.lock:
            if self.ended is not None:
                return
            now = self.clock()
            if self.started is None:
                self.started = now
            self._gps_elapsed(now)
            if usable:
                self.had_fix = True
                self.gps_gap = 0.0
            elif self.gps_ok and self.had_fix:
                self.gps_losses += 1
            self.gps_ok, self.gps_at = bool(usable), now

    def _gps_elapsed(self, now):
        if self.gps_at is not None and not self.gps_ok:
            gap = max(0.0, now - self.gps_at)
            self.gps_missing += gap
            self.gps_gap += gap
            self.gps_longest = max(self.gps_longest, self.gps_gap)

    def sync(self, seconds):
        with self.lock:
            self.syncs += 1
            self.sync_seconds += max(0.0, seconds)
            self.sync_max = max(self.sync_max, seconds)

    def finish(self):
        self.health.snapshot(finish=True)
        with self.lock:
            if self.ended is None:
                self.ended = self.clock()
                self._gps_elapsed(self.ended)
                self.gps_at = self.ended

    def snapshot(self):
        health = self.health.snapshot()
        with self.lock:
            now = self.clock() if self.ended is None else self.ended
            extra = max(0.0, now - self.gps_at) if self.gps_at is not None and not self.gps_ok else 0.0
            radios = [dict(r, bands=list(r["bands"])) for r in self.radios.values()]
            for radio in radios:
                if "scan_outcomes" in radio:
                    radio["scan_outcomes"] = dict(radio["scan_outcomes"])
            found = {"schema": 1, "version": __version__, "complete": self.ended is not None,
                    "seconds": max(0.0, now - self.started) if self.started is not None else 0.0,
                    "gps_missing_seconds": self.gps_missing + extra,
                    "gps_longest_gap_seconds": max(self.gps_longest, self.gps_gap + extra),
                    "gps_losses": self.gps_losses, "radios": radios, "syncs": self.syncs,
                    "sync_seconds": self.sync_seconds, "sync_max_seconds": self.sync_max}
            if health:
                found["process"] = health
            return found
