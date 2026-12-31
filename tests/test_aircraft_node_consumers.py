"""Aircraft subscribers share one hub while recorder/viewer retain their lifetimes."""
from types import SimpleNamespace
import threading
import pytest
from quartermaster.aircraft import adsb, skyview
from tests.fakes import FIX, Gps, plane
from tests.test_core import NOW


class Feed:
    def __init__(self, clock):
        self.clock, self.rows = clock, []
        self.at, self.closed = clock(), False
        self.close_calls = 0
        self.snapshot_calls = 0

    def status(self):
        return {"sources": 0 if self.closed else 1, "ready": 0 if self.closed else 1, "detail": ""}

    def snapshot(self, now=None):
        self.snapshot_calls += 1
        if self.closed:
            return None
        now = self.clock() if now is None else now
        return {"now": now, "generation": 1, "aircraft": [dict(row,
                seen=row.get("seen", 0) + now - self.at,
                seen_pos=row.get("seen_pos", 0) + now - self.at) for row in self.rows]}

    def close(self):
        self.close_calls += 1
        self.closed = True


@pytest.fixture
def nodes(tmp_path):
    time = [1000.0]
    clock = lambda: time[0]
    provider = Feed(clock)
    calls = []
    def factory():
        calls.append(1)
        return provider
    options = dict(node_feed_factory=factory, mono=clock, clock=lambda: NOW + time[0] - 1000,
                   dongles=lambda: [], which=lambda name: None, feeds=())
    hosts = []
    def make(viewer=False, **extra):
        settings = dict(options, **extra)
        root = tmp_path / str(len(hosts))
        root.mkdir()
        host = skyview.Viewer(root, Gps(FIX), threads=False, **settings) if viewer else \
            adsb.Receiver(root, Gps(FIX), **settings)
        if not viewer:
            host.prepare(NOW)
        hosts.append(host)
        return host
    yield SimpleNamespace(make=make, feed=provider, time=time, calls=calls)
    for host in hosts:
        host.stop()


def test_aircraft_node_records_save_with_no_sdr_and_release_only_subscription(nodes):
    host = nodes.make()
    nodes.feed.rows = [plane("a1b2c3", 25.1, -77.34, alt_baro=22000, messages=7)]
    host._tick()
    assert host.count == 1 and host.status()["state"] == adsb.RUNNING
    assert host.proc is None and host.feed is None
    host.checkpoint()
    host.stop()
    report, = adsb.load(host.finish())["aircraft"]
    assert report["hex"] == "a1b2c3" and report["lat"] == 25.1
    assert nodes.feed.closed and nodes.feed.close_calls == 1


@pytest.mark.parametrize("viewer", [False, True])
def test_aircraft_consumer_waits_for_actual_clock_confirmation(nodes, viewer):
    from quartermaster.nodes.aircraft import CLOCK_WAIT
    nodes.feed.status = lambda: {"sources": 1, "ready": 0, "detail": CLOCK_WAIT}
    host = nodes.make(viewer=viewer)
    host.step() if viewer else host._tick()
    assert host.status()["state"] == adsb.STARTING
    assert host.status()["detail"] == CLOCK_WAIT


def test_node_replay_cannot_reposition_aircraft_after_gps_gate_opens(nodes):
    gate = [False]
    host = nodes.make(gate=lambda: gate[0])
    nodes.feed.rows = [plane("abcdef", 25.1, -77.34)]
    host._tick()
    nodes.time[0] += 2
    gate[0] = True
    host._tick()
    assert host.count == 0
    nodes.time[0] += 1
    nodes.feed.at = nodes.time[0]
    host._tick()
    assert host.count == 1


@pytest.mark.parametrize("source", ["adsbee", "hackrf"])
def test_explicit_receiver_choice_does_not_subscribe_to_aircraft_nodes(nodes, source):
    host = nodes.make(source=source, hackrfs=lambda: [], adsbees=lambda: [])
    host._tick()
    assert not nodes.calls


def test_node_viewer_track_only_and_final_drain(nodes):
    viewer = nodes.make(viewer=True)
    nodes.feed.rows = [plane("a1b2c3", 25.1, -77.34)]
    viewer.step()
    assert viewer.find("a1b2c3") and not viewer.status()["raw"]
    nodes.time[0] += .1
    nodes.feed.at = nodes.time[0]
    nodes.feed.rows.append(plane("abcdef", 25.11, -77.35))
    viewer.stop()
    assert viewer.find("abcdef") and nodes.feed.closed


def test_shared_viewer_does_not_open_or_close_the_recorders_node_subscription(nodes):
    host = nodes.make()
    nodes.feed.rows = [plane("a1b2c3", 25.1, -77.34)]
    host._tick()
    viewer = nodes.make(viewer=True, drive=lambda: SimpleNamespace(aircraft=host))
    viewer.step()
    assert viewer.find("a1b2c3") and nodes.calls == [1]
    viewer.stop()
    assert not nodes.feed.closed
    host.stop()
    assert nodes.feed.close_calls == 1


@pytest.mark.parametrize("viewer", [False, True], ids=["recorder", "viewer"])
def test_node_factory_returning_after_stop_closes_without_consuming(nodes, viewer):
    calls = []
    def factory():
        calls.append(1)
        host.stop()
        return nodes.feed
    host = nodes.make(viewer=viewer, node_feed_factory=factory)
    nodes.feed.rows = [plane("a1b2c3", 25.1, -77.34)]
    step = host.step if viewer else host._tick
    step()
    assert host._stop.is_set() and host._node_feed is None
    assert nodes.feed.closed and nodes.feed.close_calls == 1
    assert nodes.feed.snapshot_calls == 0
    assert not host.find("a1b2c3") if viewer else host.count == 0
    step()
    host.stop()
    assert calls == [1] and nodes.feed.close_calls == 1
    assert nodes.feed.snapshot_calls == 0


@pytest.mark.parametrize("viewer", [False, True], ids=["recorder", "viewer"])
def test_stop_finishes_while_node_factory_blocks_then_retires_late_provider(nodes, viewer):
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    errors = []
    def factory():
        entered.set()
        if not release.wait(5):
            raise RuntimeError("test did not release the node factory")
        return nodes.feed
    host = nodes.make(viewer=viewer, node_feed_factory=factory)
    nodes.feed.rows = [plane("a1b2c3", 25.1, -77.34)]
    def step():
        try:
            (host.step if viewer else host._tick)()
        except BaseException as exc:
            errors.append(exc)
    def stop():
        try:
            host.stop()
        except BaseException as exc:
            errors.append(exc)
        finally:
            stopped.set()
    worker = threading.Thread(target=step, daemon=True)
    stopper = threading.Thread(target=stop, daemon=True)
    worker.start()
    try:
        assert entered.wait(2)
        stopper.start()
        assert stopped.wait(2), "stop must not wait on a node factory holding the cleanup lock"
        assert host._node_feed is None and nodes.feed.close_calls == 0
    finally:
        release.set()
        worker.join(5)
        if stopper.ident is not None:
            stopper.join(5)
    assert not worker.is_alive() and not stopper.is_alive() and not errors
    assert host._node_feed is None and nodes.feed.close_calls == 1
    assert nodes.feed.snapshot_calls == 0
    assert not host.find("a1b2c3") if viewer else host.count == 0
    host.stop()
    assert nodes.feed.close_calls == 1
