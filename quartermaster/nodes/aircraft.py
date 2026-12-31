"""Bounded decoded aircraft records from admitted native hub leaves.

This module owns no ports or GPS. Aircraft source clocks are proven separately
from transport arrival and Wi-Fi channel ownership.
"""

from collections import OrderedDict
import math
import re
import threading

from quartermaster.nodes.observation_timing import hex_field

CAPABILITY = "adsb1"
RELAY_CAPABILITY = "adsbrelay1"
BRIDGE_FIRMWARE = "Aircraft relay firmware required"
SCOUT_UNSUPPORTED = "Scout aircraft forwarding is not supported yet"
CLOCK_WAIT = "Waiting for aircraft clock confirmation"
CLOCK_IDLE = "Start aircraft reception to check source timing"
MAX_RECORD = 210
MAX_AIRCRAFT = 512
MAX_SOURCES = 17
MAX_AGE = 60.0
_HEX6 = re.compile(r"[0-9a-fA-F]{6}\Z")
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)\Z")
_CALL = re.compile(r"(?:[0-9a-f]{2}){0,8}\Z")


def aircraft_only(hello):
    """A dedicated aircraft role never gains Wi-Fi work from its radio chip."""
    return isinstance(hello, dict) and CAPABILITY in hello.get("capabilities", ())


def eligible(hello):
    return aircraft_only(hello) and hello.get("protocol") == "1" and \
        hello.get("board") == "adsbee-s3" and "obsclock1" in hello.get("capabilities", ()) and \
        not {"wifi24", "wifi5", "wifi6", "ble"}.intersection(hello.get("capabilities", ()))


def bridge_problem(link):
    """Only the explicitly advertised native C5 relay contract is eligible.

    obsclock1 alone describes the node's own clock; it does not certify D or
    remote CLOCK forwarding. Version strings do not identify a compiled image.
    """
    if not link.AIR:
        return ""
    hub = link.hub
    hello = hub.hello or {}
    if hub.transport.startswith("scout-gpio-") or hello.get("board") == "scout-c5":
        return SCOUT_UNSUPPORTED
    caps = set(hello.get("capabilities", ()))
    if hub.transport or hello.get("protocol") != "1" or \
            hello.get("board") not in ("c5", "c5-8mb", "stamp-c5") or \
            not {RELAY_CAPABILITY, "obsclock1", "espnow"}.issubset(caps):
        return BRIDGE_FIRMWARE
    return ""


def _number(value, minimum, maximum, optional=False):
    if optional and value == "":
        return None
    if type(value) is not str or len(value) > 11 or not _NUMBER.fullmatch(value):
        raise ValueError("number")
    number = int(value)
    if not minimum <= number <= maximum:
        raise ValueError("range")
    return number


def parse_record(fields):
    """Validate one complete D body. Invalid input has no side effects."""
    if not isinstance(fields, (list, tuple)) or len(fields) != 17 or \
            any(type(value) is not str for value in fields) or fields[0] != "D" or fields[2] != "1" or \
            sum(map(len, fields)) + len(fields) + 4 > MAX_RECORD or \
            not hex_field(fields[3], 16, True) or not hex_field(fields[4], 8, True) or \
            not hex_field(fields[5], 8) or not _HEX6.fullmatch(fields[7]) or \
            not re.fullmatch(r"[0-9a-f]{1,2}", fields[8]) or not _CALL.fullmatch(fields[15]):
        return None
    try:
        seq, messages = _number(fields[1], 0, 0xffffffff), _number(fields[16], 0, 0xffffffff)
        flags = int(fields[8], 16)
        if flags & ~15 or flags & 6 == 6 or flags & 8 and flags & 6:
            return None
        observed = int(fields[5], 16)
        position = None
        report = {"hex": fields[7].lower(), "type": "adsb_icao", "messages": messages}
        if flags & 1:
            if not hex_field(fields[6], 8):
                return None
            position = int(fields[6], 16)
            if (observed - position) & 0xffffffff >= 0x80000000:
                return None
            report["lat"] = _number(fields[9], -900000000, 900000000) / 10000000
            report["lon"] = _number(fields[10], -1800000000, 1800000000) / 10000000
        elif any(fields[index] for index in (6, 9, 10)):
            return None
        if flags & 6:
            report["alt_geom" if flags & 4 else "alt_baro"] = _number(fields[11], -2000, 100000)
        elif fields[11]:
            return None
        if flags & 8:
            report["alt_baro"] = "ground"
        for index, key, minimum, maximum, scale in ((12, "gs", 0, 20000, 10),
                (13, "track", 0, 3599, 10), (14, "baro_rate", -20000, 20000, 1)):
            value = _number(fields[index], minimum, maximum, optional=True)
            if value is not None:
                report[key] = value / scale
        call = bytes.fromhex(fields[15])
        if any(byte < 32 or byte > 126 for byte in call):
            return None
        if call.strip():
            report["flight"] = call.decode("ascii").strip()
        return {"seq": seq, "session": fields[3], "boot": fields[4], "observed": observed,
                "position": position, "report": report}
    except (ValueError, OverflowError):
        return None


class Store:
    """Bounded live cache, with per-source sequence and immutable observation age."""

    def __init__(self):
        self.lock = threading.RLock()
        self.rows, self.sources = OrderedDict(), {}
        self.bad = self.late = self.dropped = 0
        self.generation = 0

    def clear(self):
        with self.lock:
            self.rows.clear()
            self.sources.clear()
            self.generation += 1

    def drop(self, source):
        with self.lock:
            self.sources.pop(source, None)
            for key in [key for key in self.rows if key[0] == source]:
                del self.rows[key]

    def retain(self, sources):
        with self.lock:
            for source in set(self.sources) - set(sources):
                self.drop(source)

    def offer(self, source, record, sourceclock, now):
        if record is None or type(source) is not str or not hex_field(source, 12) or \
                type(now) not in (int, float) or not math.isfinite(now):
            return False
        timing = sourceclock.map_interval(record["session"], record["boot"], record["observed"],
                                          record["observed"], now)
        if not timing or timing.get("position_unknown", True):
            with self.lock:
                self.late += 1
            return False
        heard = timing["observation_oldest_monotonic"]
        with self.lock:
            self._expire(now)
            previous = self.sources.get(source)
            incarnation = record["session"], record["boot"]
            if previous is not None and previous[:2] != incarnation:
                self.drop(source)
                previous = None
            if previous is not None:
                advance = (record["seq"] - previous[2]) & 0xffffffff
                if not 0 < advance < 0x80000000:
                    return False
            elif len(self.sources) >= MAX_SOURCES:
                self.dropped += 1
                return False
            self.sources[source] = (*incarnation, record["seq"], now)
            key = source, record["report"]["hex"]
            old = self.rows.get(key)
            if old is not None and (record["observed"] - old["observed"]) & 0xffffffff >= 0x80000000:
                return False
            report = dict(record["report"])
            # Re-emitting a cached source timestamp cannot refresh its age as
            # clock anchors are refined by later probes.
            if old is not None and record["observed"] == old["observed"]:
                heard = old["heard"]
            placed = None
            position = record["position"]
            if position is not None:
                if old is not None and position == old["position"]:
                    placed = old["placed"]
                else:
                    pos = sourceclock.map_interval(record["session"], record["boot"], position, position, now)
                    if pos and not pos.get("position_unknown", True):
                        placed = pos["observation_oldest_monotonic"]
            if placed is None:
                for name in ("lat", "lon", "seen_pos"):
                    report.pop(name, None)
            if key not in self.rows and len(self.rows) >= MAX_AIRCRAFT:
                self.rows.popitem(last=False)
                self.dropped += 1
            self.rows[key] = {"report": report, "heard": heard, "placed": placed,
                              "observed": record["observed"], "position": position}
            self.rows.move_to_end(key)
            return True

    def _expire(self, now):
        for key, row in list(self.rows.items()):
            if now - row["heard"] > MAX_AGE:
                del self.rows[key]
        for source, info in list(self.sources.items()):
            if now - info[3] > MAX_AGE:
                self.drop(source)

    def snapshot(self, now):
        with self.lock:
            self._expire(now)
            selected = {}
            for (source, code), row in self.rows.items():
                if code not in selected or row["heard"] > selected[code][1]["heard"]:
                    selected[code] = source, row
            aircraft = []
            for source, row in selected.values():
                report = dict(row["report"], seen=max(0.0, now - row["heard"]), source=source)
                if row["placed"] is not None:
                    report["seen_pos"] = max(0.0, now - row["placed"])
                aircraft.append(report)
            return {"now": now, "aircraft": aircraft, "generation": self.generation}


class Feed:
    """A node-manager subscription. Closing it never closes the physical bridge."""

    def __init__(self, manager, owner, generation, started):
        self.manager, self.owner = manager, owner
        self.generation, self.started = generation, started
        self.closed = False

    def snapshot(self, now=None):
        if self.closed:
            return None
        return self.manager._aircraft_snapshot(self, now)

    def status(self):
        return self.manager._aircraft_status(self)

    def close(self):
        self.manager._close_aircraft(self)
        return True
