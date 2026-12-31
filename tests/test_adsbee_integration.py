"""Decoded USB aircraft share the recorder without taking GPS or a second serial owner."""
import csv
from types import SimpleNamespace
import pytest
from quartermaster.aircraft import adsb, skyview
from tests.fakes import FIX, Gps, plane, sky_json
from tests.test_core import NOW

SERIAL = "E463A8572B4C1D06"
DEVICE = dict(path="/dev/ttyACM0", real="/dev/ttyACM0", serial=SERIAL,
              label="ADSBee 1090", usb_id="2e8a:000a")

class Clock:
    now = 1000.0
    def __call__(self):
        return self.now
    def epoch(self):
        return NOW + self.now - 1000.0

class Native:
    def __init__(self, device, *, clock):
        self.device, self.clock = dict(device), clock
        self.started = self.stopped = False
        self.returncode, self.error = None, ""
        self.rows, self.at = [], clock()
        self.closable, self.read_error = True, False
        self.on_start = self.on_close = None
    def start(self):
        self.started = True
        if self.on_start:
            self.on_start()
    def poll(self):
        return self.returncode
    def close(self):
        if self.on_close:
            self.on_close()
        self.stopped = self.closable
        return self.stopped
    def air(self, *rows):
        self.rows, self.at = list(rows), self.clock()
    def snapshot(self, now=None):
        if self.read_error:
            raise OSError("unavailable snapshot")
        now = self.clock() if now is None else now
        elapsed = now - self.at
        return {"now": now, "aircraft": [dict(row, seen=row.get("seen", 0) + elapsed,
                **({"seen_pos": row.get("seen_pos", row.get("seen", 0)) + elapsed}
                   if "lat" in row else {})) for row in self.rows]}

@pytest.fixture
def native(tmp_path, monkeypatch):
    made, hosts, found, clock = [], [], [dict(DEVICE)], Clock()
    monkeypatch.setattr(adsb, "RTL_ADSB_PATHS", ())
    monkeypatch.setattr(adsb, "READSB_PATHS", ())
    def factory(device, **kwargs):
        instance = Native(device, **kwargs)
        made.append(instance)
        return instance
    def forbidden(*args, **kwargs):
        pytest.fail("ADSBee must not probe or launch an SDR decoder")
    def make(kind="receiver", **kwargs):
        folder = tmp_path / str(len(hosts))
        folder.mkdir()
        options = dict(source="adsbee", adsbees=lambda: list(found), adsbee_factory=factory,
                       dongles=forbidden, which=forbidden, launcher=forbidden, feeds=(),
                       clock=clock.epoch, mono=clock)
        options.update(kwargs)
        if kind == "viewer":
            instance = skyview.Viewer(folder, Gps(FIX), threads=False, **options)
        else:
            instance = adsb.Receiver(folder, Gps(FIX), **options)
            instance.prepare(NOW)
        hosts.append(instance)
        return instance
    yield SimpleNamespace(make=make, made=made, found=found, clock=clock)
    for instance in made:
        instance.closable, instance.read_error = True, False
        instance.on_close = None
    for host in hosts:
        host.stop()

def tick(host):
    host.step() if isinstance(host, skyview.Viewer) else host._tick()

def test_existing_journal_and_aircraft_export_are_used_without_sdr_tools(native):
    host = native.make()
    tick(host)
    rx, = native.made
    rx.air(plane("a1b2c3", 25.1, -77.34, flight="TEST123", alt_baro=23000, seen=1, seen_pos=2))
    tick(host)
    assert host.count == 1 and host.state == adsb.RUNNING
    assert host.proc is None and host.decoder is None and host.feed is None
    host.checkpoint()
    assert host.journal.exists()
    host.stop()
    path = host.finish()
    report, = adsb.load(path)["aircraft"]
    assert report["hex"] == "a1b2c3" and report["lat"] == 25.1
    assert report["seen"] == 1 and report["seen_pos"] == 2
    assert adsb.summary_path(path).is_file() and not host.journal.exists()
    assert rx.stopped and host._adsbee is None

@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_explicit_source_does_not_read_an_unrelated_system_feed(native, tmp_path, kind):
    feed = tmp_path / "aircraft.json"
    sky_json(feed, [plane("abcdef", 25.1, -77.34)], NOW)
    host = native.make(kind, feeds=(feed,))
    tick(host)
    assert len(native.made) == 1 and host.feed is None
    assert not (host.seen if kind == "viewer" else host.sky.planes)

@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_reconnect_pins_identity_but_allows_same_receiver_to_move_tty(native, kind):
    host = native.make(kind)
    tick(host)
    first = native.made[0]
    first.returncode, first.error = 1, "ADSBee disconnected"
    native.found[:] = [dict(DEVICE, serial="other")]
    tick(host)
    native.clock.now += 60
    tick(host)
    assert len(native.made) == 1 and first.stopped
    native.found[:] = [dict(DEVICE, path="/dev/ttyACM2", real="/dev/ttyACM2")]
    tick(host)
    assert len(native.made) == 2
    assert native.made[-1].device["path"] == "/dev/ttyACM2"
    assert host.state == adsb.RUNNING

@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_multiple_receivers_need_an_explicit_selection(native, kind):
    native.found.append(dict(DEVICE, path="/dev/ttyACM1", serial="other"))
    host = native.make(kind)
    tick(host)
    assert not native.made and host.state in (adsb.NO_DONGLE, adsb.BUSY)
    selected = native.make(kind, adsbee_serial=SERIAL)
    tick(selected)
    assert native.made[0].device["serial"] == SERIAL

@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_incomplete_close_never_allows_a_second_owner(native, kind):
    host = native.make(kind)
    tick(host)
    rx = native.made[0]
    rx.returncode, rx.closable = 1, False
    tick(host)
    native.clock.now += 120
    tick(host)
    assert host._adsbee is rx and host._ending and len(native.made) == 1
    rx.closable = True
    tick(host)
    native.clock.now += 60
    tick(host)
    assert rx.stopped and len(native.made) == 2

@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_constructor_failure_is_sanitized_and_retry_is_bounded(native, kind):
    calls = []
    def failed(*args, **kwargs):
        calls.append(True)
        raise OSError("private device response")
    host = native.make(kind, adsbee_factory=failed)
    tick(host)
    tick(host)
    assert len(calls) == 1 and host.state == adsb.FAILED
    assert "private" not in host.status()["detail"]
    native.clock.now += 60
    tick(host)
    assert len(calls) == 2

@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_cancel_during_start_closes_the_new_owner(native, kind):
    host = native.make(kind)
    def cancelled(device, **kwargs):
        rx = Native(device, **kwargs)
        native.made.append(rx)
        rx.on_start = host._stop.set
        return rx
    host.adsbee_factory = cancelled
    tick(host)
    assert native.made[0].stopped and host._adsbee is None

@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_snapshot_failure_during_shutdown_does_not_leak_serial_owner(native, kind):
    host = native.make(kind)
    tick(host)
    rx = native.made[0]
    rx.read_error = True
    host.stop()
    assert rx.stopped and host._adsbee is None

def test_cached_heard_and_position_times_do_not_refresh_when_polled(native):
    host = native.make()
    tick(host)
    rx = native.made[0]
    rx.air(plane("a1b2c3", 25.1, -77.34, seen=1, seen_pos=2))
    tick(host)
    first = host.sky.planes["a1b2c3"]
    assert first.last == NOW - 1 and first.near[6] == NOW - 2
    native.clock.now += 60
    tick(host)
    assert first.last == NOW - 1 and first.near[6] == NOW - 2

def test_closed_counting_gate_does_not_relabel_old_position_with_later_gps(native):
    gate = [False]
    host = native.make(gate=lambda: gate[0])
    tick(host)
    rx = native.made[0]
    rx.air(plane("a1b2c3", 25.1, -77.34))
    native.clock.now += 5
    tick(host)
    assert host.count == 0
    gate[0] = True
    native.clock.now += 5
    tick(host)
    assert host.count == 0
    rx.air(plane("a1b2c3", 25.1, -77.34, seen=0, seen_pos=10))
    tick(host)
    assert host.count == 1 and host.sky.planes["a1b2c3"].near is None
    rx.air(plane("a1b2c3", 25.2, -77.34, seen=0, seen_pos=0))
    tick(host)
    assert host.sky.planes["a1b2c3"].near[1] == 25.2

def test_viewer_attaches_to_wardrive_without_opening_another_receiver_and_drains_on_close(native):
    host = native.make()
    tick(host)
    rx = native.made[0]
    rx.air(plane("a1b2c3", 25.1, -77.34, seen=1, seen_pos=2))
    viewer = native.make("viewer", drive=lambda: SimpleNamespace(aircraft=host))
    tick(viewer)
    assert len(native.made) == 1 and viewer.shared and viewer._adsbee is None
    assert viewer.seen["a1b2c3"].pos_time == 998
    assert viewer.status()["raw"] is False and viewer.frames == 0
    assert viewer.capture_start() == ""
    native.clock.now += .25
    rx.air(plane("a1b2c3", 25.2, -77.34, seen=0, seen_pos=0))
    stem = viewer.stop()
    assert not rx.stopped and host._adsbee is rx
    with (viewer.folder / (stem + ".track.csv")).open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 2 and float(rows[-1]["Latitude"]) == 25.2
    assert not list(viewer.folder.glob("*.frames.avr"))

def test_standalone_viewer_yields_to_drive_and_saves_only_real_tracks(native):
    drive = [None]
    viewer = native.make("viewer", drive=lambda: drive[0])
    tick(viewer)
    rx = native.made[0]
    rx.air(plane("a1b2c3", 25.1, -77.34, seen=0, seen_pos=0))
    native.clock.now += 2
    tick(viewer)
    assert viewer.capture_start() == ""
    native.clock.now += .25
    rx.air(plane("a1b2c3", 25.2, -77.34, seen=0, seen_pos=0))
    drive[0] = SimpleNamespace(aircraft=None, _sky_waiting=True)
    tick(viewer)
    assert rx.stopped and viewer._adsbee is None and len(native.made) == 1
    stem = viewer.capture_finish()
    assert stem and not list(viewer.folder.glob("*.frames.avr"))
    with (viewer.folder / (stem + ".track.csv")).open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 2 and float(rows[-1]["Latitude"]) == 25.2
    assert all(row["ICAO"] == "A1B2C3" for row in rows)

@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_final_data_received_while_closing_is_not_lost(native, kind):
    host = native.make(kind)
    tick(host)
    rx = native.made[0]
    def final():
        native.clock.now += .1
        rx.air(plane("a1b2c3", 25.1, -77.34, seen=0, seen_pos=0))
    rx.on_close = final
    host.stop()
    assert rx.stopped and host._adsbee is None
    assert "a1b2c3" in (host.seen if kind == "viewer" else host.sky.planes)

def test_wardrive_source_selection_preserves_default_and_matches_usb_serial(native, monkeypatch):
    from quartermaster.aircraft import adsbee
    from quartermaster.modes.engine import Wardrive
    from quartermaster.system import hardware
    drive = object.__new__(Wardrive)
    drive.sdr = None
    drive.cfg = {"adsb": "auto"}
    monkeypatch.setattr(hardware, "rtl_sdr_dongles", lambda: [])
    monkeypatch.setattr(adsbee, "devices", lambda: list(native.found))
    assert not drive._sky_wanted()
    drive.cfg["adsb_source"] = "adsbee"
    assert drive._sky_wanted()
    drive.cfg["adsb_adsbee_serial"] = "missing"
    assert not drive._sky_wanted()
    drive.cfg["adsb"] = False
    assert not drive._sky_wanted()

def test_wardrive_forwards_the_separate_adsbee_identity_and_preserves_counting_gate(native, tmp_path):
    from quartermaster.modes.engine import Wardrive
    drive = object.__new__(Wardrive)
    drive.cfg = {"adsb_source": "adsbee", "adsb_adsbee_serial": SERIAL}
    drive.logs, drive.gps, drive.clock = tmp_path, Gps(FIX), native.clock.epoch
    drive.log_paths = []
    drive._counting = lambda: False
    calls = []
    def factory(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(start=lambda epoch: calls.append(epoch))
    drive.receiver = factory
    drive._listen_sky()
    assert calls[0][1]["source"] == "adsbee"
    assert calls[0][1]["adsbee_serial"] == SERIAL
    assert not calls[0][1]["gate"]()

def test_reports_arriving_between_last_closed_poll_and_gate_open_are_not_retimed(native):
    gate = [False]
    host = native.make(gate=lambda: gate[0])
    tick(host)
    rx = native.made[0]
    native.clock.now += 3
    rx.air(plane("a1b2c3", 25.1, -77.34, seen=0, seen_pos=0))
    native.clock.now += 2
    gate[0] = True
    tick(host)
    assert host.count == 0
    rx.air(plane("a1b2c3", 25.1, -77.34, seen=0, seen_pos=2))
    tick(host)
    assert host.count == 1 and host.sky.planes["a1b2c3"].near is None

def test_cached_aircraft_position_does_not_acquire_distance_from_later_host_location(native):
    host = native.make()
    tick(host)
    rx = native.made[0]
    rx.air(plane("a1b2c3", 25.2, -77.34, seen=0, seen_pos=0))
    tick(host)
    record = host.sky.planes["a1b2c3"]
    original = record.near, record.far
    host.gps.fix = dict(FIX, latitude=25.199, longitude=-77.34)
    native.clock.now += 5
    tick(host)
    assert (record.near, record.far) == original
    rx.air(plane("a1b2c3", 25.2001, -77.34, seen=0, seen_pos=0))
    tick(host)
    assert record.near[0] < original[0][0] and record.near[6] == NOW + 5

@pytest.mark.parametrize("kind", ["receiver", "viewer"])
def test_completed_close_preserves_sanitized_restoration_warning(native, kind):
    host = native.make(kind)
    tick(host)
    rx = native.made[0]
    warning = "ADSBee closed; temporary output restoration was not confirmed"
    def closed():
        rx.error = warning
    rx.on_close = closed
    host.stop()
    assert rx.stopped and host._adsbee is None
    assert host.status()["detail"] == warning
