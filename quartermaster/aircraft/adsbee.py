"""Opt-in ADSBee USB reception using decoded CSBee v2/v3 records.

Format checked against PantsForBirds/adsbee commit
68e9100370b3b6442be75ceebbee3d2c40073f3c and 0.10.0-rc5. Interval frame
counts prevent repeated cached aircraft becoming new sightings. Sticky firmware
update flags are not used as proof of a new position; coordinate changes are.
"""
import atexit
import binascii
import errno
from collections import OrderedDict, deque
import math
import os
import re
import threading
import time
import uuid

from quartermaster.system import hardware

MAX_LINE = 256
MAX_AIRCRAFT = 512
MAX_AGE = 60.0
READ_TIMEOUT = 0.15
COMMAND_TIMEOUT = 1.5
HEARTBEAT_TIMEOUT = 15.0
SUPPORTED_VERSIONS = (2, 3)
_SERIAL = re.compile(r"[!-~]{1,128}\Z")
_HEX = re.compile(r"[0-9A-Fa-f]+\Z")
_DECIMAL = re.compile(r"-?[0-9]+\Z")
_PROTOCOL = re.compile(r"[A-Z][A-Z0-9_]{0,39}\Z")
_LOG_LEVELS = {"SILENT", "ERRORS", "WARNINGS", "INFO"}
_sessions = set()


def _cleanup():
    for session in list(_sessions):
        try:
            session.close()
        except Exception:
            pass  # One failed close must not leave other receivers unvisited.


atexit.register(_cleanup)


class Unavailable(RuntimeError):
    """Fixed user-safe error, never raw serial input."""


class Busy(Unavailable):
    pass


def serial_number(value):
    if not isinstance(value, str) or not _SERIAL.fullmatch(value):
        raise ValueError("ADSBee requires a complete USB serial number")
    return value


def devices(**kwargs):
    """Passive, descriptor-qualified inventory. No serial ports are opened."""
    return hardware.adsbee_receivers(**kwargs)


def select_device(found, serial=""):
    found = list(found)
    if serial:
        try:
            serial_number(serial)
        except ValueError:
            raise Unavailable("Invalid ADSBee USB serial number") from None
        candidates = [item for item in found if item.get("serial") == serial]
    else:
        candidates = found
    if not candidates:
        raise Unavailable("ADSBee USB receiver is not connected")
    if len(candidates) != 1:
        raise Unavailable("Select one ADSBee USB receiver by its serial number")
    candidate = candidates[0]
    try:
        serial_number(candidate.get("serial"))
    except ValueError:
        raise Unavailable("ADSBee has no usable USB serial number") from None
    if sum(item.get("serial") == candidate["serial"] for item in found) != 1:
        raise Unavailable("ADSBee USB serial number is not unique")
    if not candidate.get("path"):
        raise Unavailable("ADSBee USB port is unavailable")
    return dict(candidate)


def crc16(body):
    """CCITT 1021, initial FFFF, byte-swapped before CSBee hex formatting."""
    value = binascii.crc_hqx(body, 0xFFFF)
    return ((value & 255) << 8) | (value >> 8)


def _fields(line):
    if not isinstance(line, bytes) or len(line) > MAX_LINE:
        return None
    line = line.rstrip(b"\r\n")
    if not line.startswith((b"#A:", b"#U:", b"#S:")):
        return None
    body, sep, checksum = line.rpartition(b",")
    if not sep or not 1 <= len(checksum) <= 4:
        return None
    try:
        text = checksum.decode("ascii")
        if not _HEX.fullmatch(text) or int(text, 16) != crc16(body + b","):
            return None
        text = body.decode("ascii")
    except (UnicodeError, ValueError):
        return None
    if any(ord(char) < 32 or ord(char) > 126 for char in text):
        return None
    return text.split(",")


def _integer(text, low, high, base=10):
    if not (_HEX if base == 16 else _DECIMAL).fullmatch(text):
        raise ValueError
    value = int(text, base)
    if not low <= value <= high:
        raise ValueError
    return value


def _coordinate(text, limit):
    value = float(text)
    if not math.isfinite(value) or not -limit <= value <= limit:
        raise ValueError
    return value


def _aircraft(fields):
    if len(fields) != 20:
        return None
    kind, address = fields[0].split(":", 1)
    try:
        address = _integer(address, 1, 0xFFFFFFF, 16)
        qualifier = address >> 24
        if (kind == "#A" and qualifier) or (kind == "#U" and qualifier not in (0, 2)):
            return None
        if (address & 0xFFFFFF) in (0, 0xFFFFFF):
            return None
        flags = _integer(fields[1], 0, 0xFFFFFFFF, 16)
        frames = (_integer(fields[18], 0, 65535) if kind == "#A" else 0)
        frames += _integer(fields[19], 0, 65535)
        values = {}
        name = fields[2].strip()
        if name != "?" and re.fullmatch(r"[A-Za-z0-9 -]{1,8}", name):
            values["flight"] = name
        if re.fullmatch(r"[0-7]{1,4}", fields[3]):
            values["squawk"] = fields[3].zfill(4)
        # SPEED omits ground/true/indicated speed provenance. Do not label it
        # readsb ground speed. Likewise dBm is not readsb's dBFS RSSI.
        signal = _integer(fields[16 if kind == "#A" else 17], -128, 127)
        if signal < 0:
            values["signal_dbm"] = signal
        valid = {}
        if flags & (1 << 3):
            valid["position"] = (_coordinate(fields[5], 90), _coordinate(fields[6], 180))
        for index, bit, key, low, high in (
                (7, 1, "alt_baro", -2000, 150000), (8, 2, "alt_geom", -2000, 150000),
                (11, 6, "baro_rate", -40000, 40000), (12, 7, "geom_rate", -40000, 40000)):
            if flags & (1 << bit):
                valid[key] = _integer(fields[index], low, high)
        if flags & (1 << 4):
            direction = _coordinate(fields[9], 360) % 360
            if float(fields[9]) < 0:
                raise ValueError
            heading_bit, magnetic_bit = (14, 15) if kind == "#A" else (10, 11)
            key = ("mag_heading" if flags & (1 << magnetic_bit) else "true_heading") \
                if flags & (1 << heading_bit) else "track"
            valid[key] = direction
        return {"hex": f"{address & 0xFFFFFF:06x}", "flags": flags, "frames": frames,
                "values": values, "valid": valid,
                "type": "adsb_icao" if kind == "#A" or qualifier == 0 else "tisb_icao"}
    except (ValueError, OverflowError):
        return None


class Parser:
    """Bounded aircraft cache. Only a valid round footer commits its rows."""

    def __init__(self, limit=MAX_AIRCRAFT):
        self.limit = min(MAX_AIRCRAFT, max(1, int(limit)))
        self.pending = OrderedDict()
        self.aircraft = OrderedDict()
        self.version = None
        self.uptime = None
        self.generation = 0
        self.lock = threading.Lock()

    def accept(self, line, now):
        fields = _fields(line)
        if not fields:
            return False
        if fields[0].startswith(("#A:", "#U:")):
            aircraft = _aircraft(fields)
            if aircraft is not None:
                key = (fields[0][:2], aircraft["hex"])
                aircraft["arrival"] = now
                self.pending[key] = aircraft
                self.pending.move_to_end(key)
                while len(self.pending) > self.limit:
                    self.pending.popitem(last=False)
            return False
        try:
            if len(fields) != 11:
                return False
            version = _integer(fields[0][3:], 0, 65535)
            for field in fields[1:]:
                _integer(field, 0, 0xFFFFFFFF)
            uptime = int(fields[10])
        except ValueError:
            return False
        if version not in SUPPORTED_VERSIONS:
            self.pending.clear()
            raise Unavailable("ADSBee CSBee protocol version is not supported")
        if self.uptime is not None and uptime < self.uptime:
            self.pending.clear()
            raise Unavailable("ADSBee restarted; reconnecting its receiver")
        if self.uptime == uptime:
            self.pending.clear()
            return False  # A repeated footer is not receiver progress.
        self.version, self.uptime = version, uptime
        with self.lock:
            for incoming in self.pending.values():
                if incoming["frames"] <= 0:
                    continue
                key, arrival = incoming["hex"], incoming["arrival"]
                entry = self.aircraft.get(key)
                if entry is not None and arrival - entry["_seen"] > MAX_AGE:
                    del self.aircraft[key]
                    entry = None
                fresh = True
                if entry is None:
                    entry = {"hex": key, "type": incoming["type"], "_seen": arrival, "messages": 0}
                    self.aircraft[key] = entry
                flags, valid = incoming["flags"], incoming["valid"]
                if fresh:
                    entry.update(incoming["values"])
                    entry["_seen"] = arrival
                    entry["messages"] += incoming["frames"]
                    self.aircraft.move_to_end(key)
                position = valid.get("position")
                previous_position = entry.get("_position_value")
                initialized = "_position_value" in entry
                entry["_position_value"] = position
                if position is None:
                    for field in ("lat", "lon", "_position"):
                        entry.pop(field, None)
                elif initialized and position != previous_position:
                    # Upstream declares update flags but does not reset them in
                    # the reviewed build. A periodic unchanged valid position
                    # has unknown age. Require a change/new-valid transition;
                    # never invent freshness for the first cached coordinate.
                    entry["lat"], entry["lon"] = position
                    entry["_position"] = arrival
                for keys, bit in ((("alt_baro",), 23), (("alt_geom",), 24),
                                  (("track", "mag_heading", "true_heading"), 26),
                                  (("baro_rate",), 28), (("geom_rate",), 29)):
                    for key_name in keys:
                        if key_name not in valid:
                            entry.pop(key_name, None)
                        elif fresh and flags & (1 << bit):
                            entry[key_name] = valid[key_name]
                while len(self.aircraft) > self.limit:
                    self.aircraft.popitem(last=False)
            self.pending.clear()
            self.generation += 1
        return True

    def snapshot(self, now):
        with self.lock:
            result = []
            for key, aircraft in list(self.aircraft.items()):
                seen = max(0.0, now - aircraft["_seen"])
                if seen > MAX_AGE:
                    del self.aircraft[key]
                    continue
                report = {k: v for k, v in aircraft.items() if not k.startswith("_")}
                report["seen"] = seen
                if "_position" in aircraft:
                    age = max(0.0, now - aircraft["_position"])
                    if age <= MAX_AGE:
                        report["seen_pos"] = age
                    else:
                        report.pop("lat", None)
                        report.pop("lon", None)
                result.append(report)
            return {"now": now, "aircraft": result, "generation": self.generation}


class Receiver:
    """Exclusive USB receiver with temporary, conditionally restored output settings."""

    def __init__(self, device, *, serial_factory=None, clock=time.monotonic, inventory=None):
        self.device = dict(device)
        self.serial_factory = serial_factory
        self.clock = clock
        self.inventory = inventory or devices
        self.parser = Parser()
        self.owner = "adsbee:" + uuid.uuid4().hex
        self.port = None
        self.path = ""
        self.error = ""
        self.detail = ""
        self.state = "ready"
        self._owned = {}
        self._stop = threading.Event()
        self._thread = None
        self._held = False
        self._buffer = bytearray()
        self._dropping = False
        self._lines = deque(maxlen=128)
        self._exit = None
        self._last_heartbeat = None
        self._closed = False
        self._close_lock = threading.RLock()

    def _same_device(self):
        try:
            current = select_device(self.inventory(), self.device.get("serial", ""))
            return (os.path.realpath(current["path"]) == self.path and
                    current.get("usb_id") == self.device.get("usb_id"))
        except (Unavailable, OSError):
            return False

    def start(self):
        if self._thread is not None or self._closed:
            raise Unavailable("ADSBee receiver session has already been used")
        try:
            serial_number(self.device.get("serial"))
            self.path = os.path.realpath(self.device["path"])
        except (ValueError, KeyError, TypeError):
            raise Unavailable("ADSBee USB identity is incomplete") from None
        if not self._same_device():
            raise Unavailable("ADSBee USB receiver changed or disconnected")
        if not hardware.hold_port(self.path, self.owner):
            raise Busy("ADSBee USB port is in use")
        self._held = True
        _sessions.add(self)
        try:
            factory = self.serial_factory
            if factory is None:
                import serial
                factory = serial.Serial
            # USB CDC ignores baud, but magic bootloader baud rates are avoided.
            self.port = factory(self.path, baudrate=115200, timeout=READ_TIMEOUT,
                                write_timeout=COMMAND_TIMEOUT, exclusive=True)
            if not self._same_device():
                raise Unavailable("ADSBee USB receiver changed or disconnected")
            protocol = self._query("PROTOCOL_OUT")
            level = self._query("LOG_LEVEL")
            for name, old, desired in (("LOG_LEVEL", level, "SILENT"),
                                       ("PROTOCOL_OUT", protocol, "CSBEE")):
                if old != desired:
                    # A setting can take effect even if its ACK is lost.
                    self._owned[name] = (old, desired)
                    self._set(name, desired)
                    if self._query(name) != desired:
                        raise Unavailable("ADSBee did not confirm temporary output settings")
            self._last_heartbeat = self.clock()
            self.state = "running"
            self._thread = threading.Thread(target=self._run, name="adsbee-receiver", daemon=True)
            self._thread.start()
            return self
        except Exception as exc:
            if isinstance(exc, PermissionError) or getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM):
                failure = PermissionError("No permission to open the ADSBee USB port")
            elif getattr(exc, "errno", None) in (errno.EBUSY, errno.EAGAIN):
                failure = Busy("ADSBee USB port is in use")
            elif isinstance(exc, ImportError):
                failure = Unavailable("Install python3-serial for ADSBee USB reception")
            else:
                failure = exc if isinstance(exc, Unavailable) else Unavailable("ADSBee USB setup failed")
            message = str(failure)
            self.error = self.detail = message
            self.state, self._exit = "failed", 1
            self.close()
            raise failure from None

    def _read(self):
        data = self.port.read(256)
        for byte in data:
            if byte == 10:
                if not self._dropping:
                    self._lines.append(bytes(self._buffer).rstrip(b"\r"))
                self._buffer.clear()
                self._dropping = False
            elif not self._dropping:
                if len(self._buffer) >= MAX_LINE:
                    self._buffer.clear()
                    self._dropping = True
                else:
                    self._buffer.append(byte)

    def _command(self, command, matcher):
        self._buffer.clear()
        self._lines.clear()
        self._dropping = False
        self.port.reset_input_buffer()
        data = (command + "\r\n").encode("ascii")
        if self.port.write(data) != len(data):
            raise Unavailable("ADSBee USB command was interrupted")
        deadline = time.monotonic() + COMMAND_TIMEOUT
        count = 0
        while time.monotonic() < deadline and count < 2048:
            self._read()
            while self._lines:
                line = self._lines.popleft()
                count += 1
                if line == b"ERROR" or line.startswith(b"ERROR:"):
                    raise Unavailable("ADSBee rejected its temporary output configuration")
                result = matcher(line)
                if result is not None:
                    return result
        raise Unavailable("ADSBee USB configuration timed out")

    def _query(self, name):
        prefix = ("PROTOCOL_OUT=CONSOLE," if name == "PROTOCOL_OUT" else "LOG_LEVEL=").encode("ascii")

        def match(line):
            if line.startswith(prefix):
                try:
                    value = line[len(prefix):].decode("ascii")
                except UnicodeError:
                    return None
                if (name == "PROTOCOL_OUT" and _PROTOCOL.fullmatch(value)) or \
                        (name == "LOG_LEVEL" and value in _LOG_LEVELS):
                    return value
            return None

        return self._command("AT+" + name + "?", match)

    def _set(self, name, value):
        setting = "CONSOLE," + value if name == "PROTOCOL_OUT" else value
        return self._command("AT+" + name + "=" + setting, lambda line: True if line == b"OK" else None)

    def _run(self):
        try:
            while not self._stop.is_set():
                self._read()
                now = self.clock()
                while self._lines:
                    if self.parser.accept(self._lines.popleft(), now):
                        self._last_heartbeat = now
                if now - self._last_heartbeat > HEARTBEAT_TIMEOUT:
                    raise Unavailable("ADSBee output stopped; reconnecting its receiver")
        except Exception as exc:
            if not self._stop.is_set():
                self.error = self.detail = str(exc) if isinstance(exc, Unavailable) else "ADSBee USB connection interrupted"
                self.state, self._exit = "failed", 1

    def snapshot(self, now=None):
        return self.parser.snapshot(self.clock() if now is None else now)

    def poll(self):
        return self._exit

    def close(self):
        with self._close_lock:
            return self._close()

    def _close(self):
        if self._closed:
            return not self._held
        self._stop.set()
        if self._thread is not None and self._thread.ident is not None:
            self._thread.join(READ_TIMEOUT * 3 + 0.1)
            if self._thread.is_alive():
                try:
                    self.port.cancel_read()
                except (AttributeError, OSError):
                    pass
                self._thread.join(0.5)
            if self._thread.is_alive():
                self.error = self.detail = "ADSBee reader is still stopping"
                return False  # Keep ownership until it really stops.
        clean = True
        if self.port is not None:
            if self._owned and self._same_device():
                for name in ("PROTOCOL_OUT", "LOG_LEVEL"):
                    if name not in self._owned:
                        continue
                    old, ours = self._owned[name]
                    try:
                        if self._query(name) == ours:
                            self._set(name, old)
                    except Exception:
                        clean = False
            try:
                self.port.close()
            except Exception:
                if getattr(self.port, "is_open", True):
                    self.error = self.detail = "ADSBee USB port is still closing"
                    return False  # Keep the handle and reservation for retry.
                clean = False
            self.port = None
        if self._held:
            hardware.let_go_port(self.path, self.owner)
            self._held = False
        self._closed = True
        _sessions.discard(self)
        if self._exit is None:
            self._exit = 0
            self.state = "closed"
        if not clean and not self.error:
            self.error = self.detail = "ADSBee closed; temporary output restoration was not confirmed"
        return True  # Resources are closed even if restoration was unavailable.
