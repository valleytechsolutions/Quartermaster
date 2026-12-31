"""Aircraft subscriptions stay separate from Wi-Fi channel ownership."""
from types import SimpleNamespace
import pytest
from quartermaster.nodes import esp32, observation_timing
from quartermaster.nodes.esp32 import AirLink, NodeLink, NodeManager

LEAF, HUB, WIFI = "a0b1c2d3e401", "a0b1c2d3e402", "a0b1c2d3e403"
BOOT = "00000001"


class Clock:
    now = 100.0
    def __call__(self):
        return self.now


def hello(node_id, aircraft=False):
    return {"protocol": "1", "id": node_id, "firmware": "0.1.0", "chip": "1.0",
            "flash_mb": 8, "psram_mb": 8, "board": "adsbee-s3" if aircraft else "c5",
            "capabilities": ("adsb1", "obsclock1", "espnow") if aircraft else
                            ("wifi24", "wifi5", "espnow", "obsclock1", "adsbrelay1"),
            "country": "US", "plan": 0, "state": "idle"}


def frame(fields):
    body = ",".join(fields).encode("ascii")
    return b"@" + body + b"*%02X" % esp32.xor(body)


def record(link, seq=10):
    return ["D", str(seq), "1", link._observation_clock.session, BOOT, "%08x" % 103000,
            "%08x" % 102900, "abcdef", "3", "400000000", "-740000000", "12000", "4500", "900", "-640",
            "54455354313233", "100"]


def anchor(link):
    link._timing_context()
    clock = link._observation_clock
    clock.anchor = clock.first = observation_timing.Anchor(BOOT, 100000, 100.0, 100.02)
    clock.confirmed = True


def setup(air=False, wifi=False):
    clock = Clock()
    nodes = [{"id": LEAF, "name": "Aircraft", "wireless": air}]
    if air:
        nodes.append({"id": HUB, "name": "Bridge", "hub": True})
    if wifi:
        nodes.append({"id": WIFI, "name": "Scanner"})
    manager = NodeManager({"nodes": nodes}, clock=clock, threads=False)
    hub = None
    if air:
        hub = NodeLink("/fake/bridge", SimpleNamespace(), manager, clock)
        hub.hello, hub.ready = hello(HUB), True
        manager.links[HUB] = hub
        manager.hub_link, manager.hub_ok = hub, True
        leaf = AirLink(LEAF, hub, manager, clock)
        leaf.heard = clock()
        manager.air[LEAF], hub.riders = leaf, (leaf,)
    else:
        leaf = NodeLink("/fake/aircraft", SimpleNamespace(), manager, clock)
        manager.links[LEAF] = leaf
    leaf.hello, leaf.ready = hello(LEAF, True), True
    if wifi:
        scanner = NodeLink("/fake/scanner", SimpleNamespace(), manager, clock)
        scanner.hello, scanner.ready = hello(WIFI), True
        manager.links[WIFI] = scanner
    return manager, leaf, hub, clock


def test_native_aircraft_age_and_role_are_independent_of_wifi_and_gps():
    manager, leaf, _, clock = setup()
    feed = manager.aircraft_feed(object())
    anchor(leaf)
    clock.now = 103.1
    leaf._line(frame(record(leaf)), clock())
    report, = feed.snapshot()["aircraft"]
    assert report["hex"] == "abcdef" and report["source"] == LEAF
    assert report["lat"] == 40 and report["lon"] == -74
    assert report["seen_pos"] > report["seen"] > 0
    assert report["alt_baro"] == 12000 and report["flight"] == "TEST123"
    assert "rssi" not in report and "receiver_latitude" not in report
    assert not manager.plans and not manager.adapters()
    assert manager.node(LEAF)["aircraft_receiver"] and not manager.node(LEAF)["error"]


def test_relayed_aircraft_never_starts_idle_wifi_leaves_or_takes_channels():
    manager, leaf, hub, clock = setup(air=True, wifi=True)
    feed = manager.aircraft_feed(object())
    assert not hub._outbox and not manager.hub_run
    anchor(leaf)
    clock.now = 103.1
    fields = record(leaf)
    hub._line(frame(["R", LEAF, "@" + fields[0], *fields[1:]]), clock())
    assert len(feed.snapshot()["aircraft"]) == 1
    owner = object()
    manager.attach(owner, lambda *args: None)
    assert LEAF not in manager.plans and WIFI in manager.plans and manager.hub_run
    session = leaf._observation_clock.session
    manager.detach(owner)
    leaf._timing_context()
    assert not manager.hub_run and leaf._observation_clock.session == session
    assert len(feed.snapshot()["aircraft"]) == 1
    assert not any(b",%s,PLAN," % LEAF.encode() in line for line in hub._outbox)


def test_aircraft_role_cannot_inject_wifi_ble_or_misadvertise_scan_capabilities():
    manager, leaf, _, clock = setup()
    leaf.hello["capabilities"] += ("wifi24", "wifi5", "wifi6", "ble")
    assert not manager.aircraft_available()
    assert not set(manager.scan_capabilities(LEAF)) & {"wifi24", "wifi5", "wifi6", "ble"}
    manager.attach(object(), lambda *args: pytest.fail("Wi-Fi sink"),
                   lambda *args: pytest.fail("Bluetooth sink"))
    assert LEAF not in manager.plans
    leaf._fields(["W", "12", "0", "AA:BB:CC:DD:EE:FF", "-40", "6", "2437", "3", "4", "4", "0", ""], clock())
    assert not leaf._wifi and not leaf._ble
    with pytest.raises(ValueError, match="aircraft"):
        manager.set_hub(LEAF, True)


def test_subscriber_close_and_new_recording_fence_prior_session():
    manager, leaf, _, clock = setup()
    first = manager.aircraft_feed(object())
    anchor(leaf)
    clock.now = 103.1
    old = record(leaf)
    leaf._fields(old, clock())
    second = manager.aircraft_feed(object())
    assert not second.snapshot()["aircraft"] and len(first.snapshot()["aircraft"]) == 1
    session = leaf._observation_clock.session
    second.close()
    assert leaf._observation_clock.session == session
    first.close()
    generation = manager._aircraft_generation
    first.close()
    assert manager._aircraft_generation == generation and first.snapshot() is None
    assert leaf._observation_clock.session is None
    third = manager.aircraft_feed(object())
    assert leaf._observation_clock.session != old[3]
    leaf._fields(old, clock())
    assert not third.snapshot()["aircraft"]


def test_disconnect_prunes_aircraft_and_reconnect_needs_fresh_clock():
    manager, leaf, hub, clock = setup(air=True)
    feed = manager.aircraft_feed(object())
    anchor(leaf)
    clock.now = 103.1
    old = record(leaf)
    leaf._fields(old, clock())
    assert len(feed.snapshot()["aircraft"]) == 1
    manager._drop_air("unplugged")
    assert not manager.aircraft_available() and not feed.snapshot()["aircraft"]
    manager.hub_ok, manager.hub_link = True, hub
    new = AirLink(LEAF, hub, manager, clock)
    new.hello, new.heard = hello(LEAF, True), clock()
    manager.air[LEAF] = new
    new._fields(old, clock())
    assert not feed.snapshot()["aircraft"]


def test_delayed_close_does_not_erase_replacement_aircraft_observations():
    manager, old, _, clock = setup()
    feed = manager.aircraft_feed(object())
    new = NodeLink(old.path, SimpleNamespace(), manager, clock)
    new.hello, new.ready = hello(LEAF, True), True
    manager.links[LEAF] = new
    anchor(new)
    clock.now = 103.1
    new._fields(record(new), clock())
    assert len(feed.snapshot()["aircraft"]) == 1
    manager.closed(old)
    assert manager.links[LEAF] is new and len(feed.snapshot()["aircraft"]) == 1
    manager.closed(new)
    assert not feed.snapshot()["aircraft"]
    feed.close()


def test_companion_parser_accepts_aircraft_but_flow_parser_remains_unchanged():
    from quartermaster.nodes.scout_port import Unplaceable, native_fields
    manager, leaf, _, _ = setup()
    feed = manager.aircraft_feed(object())
    line = frame(record(leaf)) + b"\n"
    assert observation_timing.companion_fields(line)[1] == b"D"
    with pytest.raises(Unplaceable):
        native_fields(line)
    feed.close()


def test_unconfigured_aircraft_does_not_receive_clock_probes():
    manager, leaf, _, _ = setup()
    manager.configured.clear()
    feed = manager.aircraft_feed(object())
    leaf._timing_context()
    assert leaf._observation_clock.session is None and not manager.aircraft_available()
    feed.close()


def test_wardrive_auto_accepts_aircraft_nodes_but_off_stays_off():
    from quartermaster.modes.engine import Wardrive
    nodes = SimpleNamespace(aircraft_available=lambda: True)
    drive = SimpleNamespace(cfg={"adsb": "auto", "adsb_source": "auto"}, nodes=nodes)
    assert Wardrive._sky_wanted(drive)
    drive.cfg["adsb"] = False
    assert not Wardrive._sky_wanted(drive)


def test_wardrive_injects_aircraft_subscription_only_for_auto_source():
    from quartermaster.modes.engine import Wardrive
    calls = []
    nodes = SimpleNamespace(aircraft_feed=lambda owner: calls.append(owner) or "feed")
    receiver = SimpleNamespace(start=lambda epoch: None)
    received = {}
    def factory(*args, **kwargs):
        received.update(kwargs)
        return receiver
    drive = SimpleNamespace(cfg={"adsb_source": "adsbee", "adsb_adsbee_serial": "usb-choice"},
                            nodes=nodes, receiver=factory, logs="/unused", log_path=None,
                            gps=SimpleNamespace(snapshot=lambda: {"valid": False}), clock=lambda: 1700000000,
                            _counting=lambda: True)
    Wardrive._listen_sky(drive)
    assert received["source"] == "adsbee" and received["adsbee_serial"] == "usb-choice"
    assert "node_feed_factory" not in received and calls == []
    drive.cfg["adsb_source"] = "auto"
    received.clear()
    Wardrive._listen_sky(drive)
    assert "source" not in received and calls == []
    assert received["node_feed_factory"]() == "feed" and calls == [drive]
