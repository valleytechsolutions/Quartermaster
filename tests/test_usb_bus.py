from types import SimpleNamespace

import pytest

from quartermaster.system import usb_bus
from quartermaster.ui.screens.hardware import Hardware
from quartermaster.ui.screens.wardrive import Wardrive

ALFA, TPLINK, RTL, HUB = "0e8d:7961", "0bda:c811", "0bda:2838", "1a86:8091"


def bus(root, driver="dwc2"):
    usb, controller = root / "bus", root / "devices" / "controller"
    (root / "drivers" / driver).mkdir(parents=True)
    (controller / "usb1").mkdir(parents=True)
    (controller / "driver").symlink_to(root / "drivers" / driver)
    usb.mkdir()
    (usb / "usb1").symlink_to(controller / "usb1")
    return usb


def plug(root, port, usb_id, *interfaces):
    node = root / "bus" / port
    node.mkdir()
    for name, value in zip(("idVendor", "idProduct"), usb_id.split(":")):
        (node / name).write_text(value + "\n")
    for number, (driver, wifi) in enumerate(interfaces):
        interface = node / ("%s:1.%d" % (port, number))
        interface.mkdir()
        (root / "drivers" / driver).mkdir(parents=True, exist_ok=True)
        (interface / "driver").symlink_to(root / "drivers" / driver)
        if wifi:
            (interface / "ieee80211").mkdir()


def kal(root, alfas=4, **options):
    usb = bus(root, **options)
    for number in range(alfas):
        plug(root, "1-1.4.%d" % (number + 1), ALFA, ("mt7921u", True))
    plug(root, "1-1.2", TPLINK, ("rtw_8821cu", True))
    plug(root, "1-1.3", RTL, ("usbfs", False))
    return usb


def module(root, version=""):
    path = root / "module" / "mt7921u"
    path.mkdir(parents=True)
    if version:
        (path / "version").write_text(version + "\n")
    return root / "module"


def test_the_distribution_driver_needs_more_slots_than_the_port_has(tmp_path):
    found = usb_bus.slots(kal(tmp_path), module(tmp_path))
    assert found == {"used": 10, "total": 8} and usb_bus.full(found)


@pytest.mark.parametrize("alfas, used, full", ((4, 6, False), (5, 7, False), (6, 8, True)))
def test_the_one_stream_driver_leaves_room(tmp_path, alfas, used, full):
    found = usb_bus.slots(kal(tmp_path, alfas), module(tmp_path, "quartermaster-1"))
    assert found["used"] == used and usb_bus.full(found) is full


def test_usb_bluetooth_holds_its_own_slot(tmp_path):
    usb = bus(tmp_path)
    plug(tmp_path, "1-1.1", ALFA, ("btusb", False), ("btusb", False), ("mt7921u", True))
    assert usb_bus.slots(usb, module(tmp_path, "quartermaster-1"))["used"] == 2


def test_an_sdr_stick_counts_only_while_a_program_has_it_open(tmp_path):
    usb = bus(tmp_path, driver="dwc_otg")
    plug(tmp_path, "1-1.1", RTL)
    plug(tmp_path, "1-1.2", RTL, ("usbfs", False))
    plug(tmp_path, "1-1.3", "1546:01a8", ("usbfs", False))
    assert usb_bus.slots(usb, module(tmp_path)) == {"used": 1, "total": 8}


def test_other_usb_controllers_are_not_judged(tmp_path):
    assert usb_bus.slots(kal(tmp_path, driver="xhci_hcd"), module(tmp_path)) is None
    assert usb_bus.slots(tmp_path / "missing") is None
    assert not usb_bus.full(None)


def hub(*numbers, hub_number="3"):
    return dict({"1-1": (HUB, hub_number)},
                **{"1-1.%d" % (i + 1): (ALFA, str(n)) for i, n in enumerate(numbers) if n})


def test_a_hub_that_loses_its_devices_twice_is_reported():
    watch = usb_bus.HubWatch()
    watch.look(hub(4, 5, 6), 0)
    watch.look(hub(0, 0, 0), 4)
    assert watch.status(4) == {"count": 0, "dropping": False}
    watch.look(hub(7, 8, 9), 8)
    assert watch.status(8) == {"count": 1, "dropping": False}
    watch.look(hub(10, 11, 12), 12)
    assert watch.status(12) == {"count": 2, "dropping": True}
    watch.look(hub(10, 11, 12), 12 + usb_bus.DROP_SHOWN + 1)
    assert watch.status(13 + usb_bus.DROP_SHOWN) == {"count": 2, "dropping": False}


@pytest.mark.parametrize("after", (
    [hub(0, 5, 6), hub(7, 5, 6), hub(0, 5, 6), hub(8, 5, 6)],                       # one adapter replugged
    [hub(0, 0, 6), hub(0, 0, 6)],                                                   # two unplugged for good
    [{}, hub(7, 8, 9, hub_number="9"), {}, hub(11, 12, 13, hub_number="10")],       # the hub itself replugged
))
def test_plugging_by_hand_is_not_a_failing_hub(after):
    watch = usb_bus.HubWatch()
    for step, ports in enumerate([hub(4, 5, 6)] + after):
        watch.look(ports, step * 4.0)
    assert watch.count == 0


@pytest.mark.parametrize("kind, counted", (("2109:3431", 0), ("0424:9514", 0), ("0424:2514", 1)))
def test_a_hub_inside_the_pi_is_not_reported(kind, counted):
    watch = usb_bus.HubWatch()
    for step, numbers in enumerate(((4, 5), (0, 0), (7, 8))):
        watch.look(dict(hub(*numbers), **{"1-1": (kind, "3")}), step * 4.0)
    assert watch.count == counted


def test_the_pi_3b_plus_is_known_by_its_ethernet():
    watch = usb_bus.HubWatch()
    for step, numbers in enumerate(((4, 5), (0, 0), (7, 8))):
        watch.look(dict(hub(*numbers), **{"1-1": ("0424:2514", "3"), "1-1.9": ("0424:7800", "4")}), step * 4.0)
    assert watch.count == 0


def test_devices_that_return_late_are_not_counted():
    watch = usb_bus.HubWatch()
    watch.look(hub(4, 5), 0)
    watch.look(hub(0, 0), 4)
    watch.look(hub(0, 0), 5 + usb_bus.DROP_RETURN)
    watch.look(hub(7, 8), 9 + usb_bus.DROP_RETURN)
    assert watch.count == 0


def test_the_hardware_screen_names_both_problems():
    app = SimpleNamespace(hw=SimpleNamespace(usb_slots={"used": 10, "total": 8}))
    cards = Hardware.bus_cards(app, {"usb_hub": {"count": 3, "dropping": True}})
    assert [card["title"] for card in cards] == ["USB port is full", "USB hub dropped its devices"]
    assert "10 of 8" in cards[0]["detail"] and "3" in cards[1]["detail"]
    assert Hardware.bus_cards(SimpleNamespace(hw=SimpleNamespace()), None) == []
    assert Hardware.bus_cards(SimpleNamespace(hw=SimpleNamespace()), {"usb_hub": {"count": 1, "dropping": False}}) == []


def status(**extra):
    return dict({"gps": {"valid": True}, "error": "", "gps_weak": False, "adapters": [
        {"interface": "wlan1", "error": "Scan timed out"}], "ble_error": ""}, **extra)


def test_the_wardrive_screen_shows_the_cause_before_its_effects():
    app = SimpleNamespace(hw=SimpleNamespace(usb_slots=None, stalled=[]), square=None)
    assert Wardrive.warning(app, status())[0] == "wlan1: Scan timed out"
    dropping = Wardrive.warning(app, status(usb_hub={"count": 2, "dropping": True}))
    assert dropping[0] == "USB hub keeps dropping devices. Check its power cable."
    app.hw.usb_slots = {"used": 8, "total": 8}
    assert Wardrive.warning(app, status())[0] == "Too many USB adapters for this port. See Hardware."


def test_a_full_port_that_still_works_hides_nothing():
    app = SimpleNamespace(hw=SimpleNamespace(usb_slots={"used": 8, "total": 8}, stalled=[]), square=None)
    weak = Wardrive.warning(app, status(adapters=[], ble_error="Bluetooth is off"))
    assert weak is None or "Too many USB" not in weak[0]
    app.hw.stalled = ["1-1.4"]
    assert "Too many USB" in Wardrive.warning(app, status(adapters=[]))[0]
