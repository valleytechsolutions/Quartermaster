"""Standard Stamp UART ownership, passive validation and native hub transport."""

import os
import threading
from types import SimpleNamespace

import pytest

from quartermaster.nodes import esp32
from quartermaster.logbook import gnss
from quartermaster.system import hardware
from tests.fakes import FakeNode, Talker
from tests.test_core import GGA
from tests.test_nodes import ONE, TWO, top_rig


@pytest.fixture
def rig(tmp_path):
    made = []

    def create(cfg=None, node=None):
        value = top_rig(tmp_path, cfg or {"top_port": "node"}, node)
        made.append(value[0].manager)
        return value

    yield create
    for manager in made:
        manager.stop()
    hardware._held.clear()
    hardware._marks.clear()


def test_gps_owner_is_not_relabelled_powered_or_probed(rig):
    host, stamp = rig()
    uart = host.path("ttyS0")
    hardware.hold_port(uart, "gps")
    hardware.mark_port(uart, "gps")
    host.manager.scan()
    assert hardware.port_holder(uart) == hardware.port_mark(uart) == "gps"
    assert not stamp.commands and not host.rails.calls
    assert host.manager.top_real is None
    assert host.manager.node(ONE)["connected"]
    host.manager.set_top_port(False)
    host.manager.scan()
    assert hardware.port_holder(uart) == hardware.port_mark(uart) == "gps"
    hardware.let_go_port(uart, "gps")
    host.manager.set_top_port(True)
    host.manager.scan()
    assert host.manager.node(TWO)["connected"]
    assert hardware.port_holder(uart) == hardware.port_mark(uart) == "node"


def test_stop_restores_only_owned_uart_and_does_not_reopen_it(rig):
    cfg = {"top_port": "node", "top_usb": True, "gps_source": "/dev/ttyUSB0",
           "deep_scan": True, "channel_priority": "auto"}
    original = dict(cfg)
    host, stamp = rig(cfg)
    host.manager.scan()
    assert host.manager.node(TWO)["connected"]
    host.manager.stop()
    opened = len(host.bus.ports)
    host.manager.scan()
    host.manager.stop()
    uart = host.path("ttyS0")
    assert hardware.port_holder(uart) is None and hardware.port_mark(uart) is None
    assert not stamp.taken and len(host.bus.ports) == opened
    assert host.rails.calls.count(("restore", "node")) == 1
    assert cfg == original


@pytest.mark.parametrize("device,error", [("quiet", "No Quartermaster Node reply"),
                                         ("newer", "Unsupported Node protocol")])
def test_standard_uart_requires_native_protocol(rig, device, error):
    device = Talker(b"Dragon Detector ready\n") if device == "quiet" else FakeNode(TWO, protocol=9)
    host, _ = rig(node=device)
    host.manager.scan()
    assert {node["id"] for node in host.manager.found()} == {ONE}
    assert not host.manager.dragons and host.manager.top_error == error
    assert not device.taken


@pytest.mark.parametrize("board", ["c5", "c5-8mb", "scout-c5", "c3", "c6", "s3"])
def test_standard_uart_rejects_other_firmware_profiles(rig, board):
    node = FakeNode(TWO, board=board, caps="wifi24+wifi5+espnow")
    host, _ = rig(node=node)
    host.manager.scan()
    assert {node["id"] for node in host.manager.found()} == {ONE}
    assert host.manager.top_error == "C5 Serial needs the Stamp C5 UART profile"
    assert not node.taken and not node.running


@pytest.mark.parametrize("change", ["reserve", "off_on", "stop"])
def test_late_uart_hello_cannot_publish_after_role_change(rig, monkeypatch, change):
    host, stamp = rig()
    original = esp32.NodeLink.wait_hello
    uart = host.path("ttyS0")

    def wait(link, seconds):
        if link.real == os.path.realpath(uart):
            if change == "reserve":
                host.manager.reserve_top_port()
            elif change == "off_on":
                host.manager.set_top_port(False)
                host.manager.set_top_port(True)
            else:
                host.manager.stop()
            # Closing a pending profile cannot let another reader open it yet.
            assert not hardware.hold_port(uart, "gps")
        return original(link, seconds)

    monkeypatch.setattr(esp32.NodeLink, "wait_hello", wait)
    host.manager.scan()
    assert TWO not in host.manager.links and not stamp.taken
    assert hardware.port_holder(uart) is None
    if change != "off_on":
        assert hardware.port_mark(uart) is None


def test_reservation_closes_stamp_but_preserves_other_usb_node(rig):
    host, stamp = rig()
    host.manager.scan()
    host.manager.reserve_top_port()
    host.manager.set_top_port(True)
    host.manager.scan()
    assert host.manager.top_reserved and not host.manager.top_on
    assert TWO not in host.manager.links and not stamp.taken
    assert host.manager.node(ONE)["connected"]


def test_top_cleanup_cannot_erase_a_new_gps_owners_mark(rig):
    host, _ = rig()
    host.manager.scan()
    uart = host.path("ttyS0")
    hardware.let_go_port(uart, "node")
    hardware.hold_port(uart, "gps")
    hardware.mark_port(uart, "gps")
    host.manager.reserve_top_port()
    assert hardware.port_holder(uart) == hardware.port_mark(uart) == "gps"


def test_uart_reader_can_finish_its_close_callback_during_role_change(rig, monkeypatch):
    host, _ = rig()
    host.manager.scan()
    link = host.manager.links[TWO]
    closing, callback_done = threading.Event(), threading.Event()
    original = link.stop

    def reader():
        assert closing.wait(2)
        link._close("")
        callback_done.set()

    def stop(error=""):
        closing.set()
        original(error)
        assert callback_done.is_set(), "Reader callback was blocked by the manager lock"

    link._thread = threading.Thread(target=reader)
    link._thread.start()
    monkeypatch.setattr(link, "stop", stop)
    host.manager.set_top_port(False)
    host.manager.scan()
    link._thread.join(2)
    assert not link._thread.is_alive()
    host.manager.set_top_port(True)
    host.manager.scan()
    replacement = host.manager.links[TWO]
    assert replacement is not link and not replacement.closed
    # A duplicate or delayed callback from the old link cannot relinquish
    # the new reader's lease on the same physical UART.
    host.manager.closed(link)
    assert hardware.port_holder(host.path("ttyS0")) == "node"
    assert host.manager.links[TWO] is replacement


def test_stamp_scanner_uses_existing_wifi_and_bluetooth_sinks(rig):
    host, stamp = rig({"top_port": "node", "nodes": [{"id": TWO, "name": "Stamp", "ble": True}]})
    host.manager.scan()
    wifi, ble = [], []
    owner = object()
    host.manager.attach(owner, lambda rows, adapter: wifi.extend(rows), ble.extend, ble=True)
    host.settle(2)
    assert stamp.running
    assert stamp.wifi("AA:BB:CC:DD:EE:01", channel=6, ssid=b"UART fixture")
    assert stamp.ble("AA:BB:CC:DD:EE:02", name=b"UART beacon")
    host.settle(2)
    assert wifi[0]["ssid"] == "UART fixture" and ble
    assert "wifi6" not in host.manager.scan_capabilities(TWO)
    host.manager.detach(owner)
    host.settle()
    assert not stamp.running


def uart_tree(tmp_path):
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / "ttyS0").touch()
    (dev / "serial0").symlink_to(dev / "ttyS0")
    power, cmdline, consoles = (tmp_path / name for name in ("power", "cmdline", "consoles"))
    power.write_text("0")
    cmdline.write_text("console=tty1 root=PARTUUID=test")
    consoles.write_text("tty0")
    return dev, power, cmdline, consoles


@pytest.mark.parametrize("command,active,allowed", [
    ("console=tty1", "tty0", True), ("console=serial0,115200", "tty0", False),
    ("console=ttyS0,115200", "tty0", False), ("console=tty1", "ttyS0", False),
    ("console=tty1", "serial0", False),
])
def test_standard_uart_checks_console_without_changing_usb(tmp_path, monkeypatch, command, active, allowed):
    dev, power, cmdline, consoles = uart_tree(tmp_path)
    cmdline.write_text(command)
    consoles.write_text(active)
    monkeypatch.setattr(hardware.stat, "S_ISCHR", lambda mode: True)
    monkeypatch.setattr(hardware, "set_top_usb", lambda *args: pytest.fail("USB routing changed"))
    path = hardware.node_top_port(dev, power, cmdline, consoles)
    assert (path == str(dev / "ttyS0")) is allowed
    assert power.read_text() == "0"


@pytest.mark.parametrize("fault", ["file", "console_missing", "power_missing", "bluetooth", "usb_alias"])
def test_unverified_standard_uart_is_never_offered(tmp_path, monkeypatch, fault):
    dev, power, cmdline, consoles = uart_tree(tmp_path)
    if fault != "file":
        monkeypatch.setattr(hardware.stat, "S_ISCHR", lambda mode: True)
    if fault == "console_missing":
        consoles.unlink()
    elif fault == "power_missing":
        power.unlink()
    elif fault == "bluetooth":
        (dev / "serial1").symlink_to(dev / "ttyS0")
    elif fault == "usb_alias":
        (dev / "serial0").unlink()
        (dev / "ttyUSB0").touch()
        (dev / "serial0").symlink_to(dev / "ttyUSB0")
    assert hardware.node_top_port(dev, power, cmdline, consoles) is None


def test_uart_role_change_releases_active_gps_reader(tmp_path, monkeypatch):
    gps = gnss.GPS("auto", power=False)
    path = str(tmp_path / "ttyS0")
    closed, calls = [], []

    class Port:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            closed.append(True)

    class Lines:
        def __init__(self, port):
            pass

        def line(self):
            calls.append(True)
            if len(calls) == 2:
                gps.allow_uart = False
            return GGA

    monkeypatch.setattr(gnss, "LineReader", Lines)
    assert gps._try(SimpleNamespace(Serial=Port), {"path": path}, "auto", threading.Event())
    assert len(calls) == 2 and closed == [True]
    assert gps.port is None and not gps.snapshot()["valid"] and hardware.port_mark(path) is None


@pytest.mark.parametrize("target,allowed", [("/dev/ttyACM3", True), ("/dev/ttyUSB2", True),
                                          ("/dev/ttyS0", False), ("/dev/ttyAMA0", False)])
def test_serial_ownership_resolves_gps_aliases(monkeypatch, target, allowed):
    gps = gnss.GPS("auto", allow_uart=False)
    original = gnss.os.path.realpath
    alias = "/dev/serial/by-id/test-receiver"
    monkeypatch.setattr(gnss.os.path, "realpath", lambda path: target if path == alias else original(path))
    assert gps._uart_allowed(alias) is allowed
