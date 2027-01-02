"""What the USB port itself can carry, and a hub that keeps losing its devices.

The Raspberry Pi's built-in USB controller (driver dwc2 or dwc_otg) has 8 channels. A bulk receive request that waits
for data keeps one, so with every channel taken all USB adapters time out together. Everything here only reads sysfs.
"""

from pathlib import Path

from quartermaster.system import hardware

SYS_USB = Path("/sys/bus/usb/devices")
SYS_MODULE = Path("/sys/module")
SLOTS = 8
# These drivers keep two receive requests open. A build that names itself as below keeps one.
TWO_SLOTS = ("mt7921u", "mt7925u")
ONE_SLOT_BUILD = "quartermaster"
BUILT_IN_HUBS = ("2109:3431", "0424:9514")     # inside a Pi 4B and a Pi 3B
PI_3B_PLUS_HUB, PI_3B_PLUS_ETHERNET = "0424:2514", "0424:7800"     # that hub is also sold on its own
DROP_RETURN = 30.0
DROP_WINDOW = 300.0
DROP_SHOWN = 120.0
DROPS = 2


def _read(path):
    try:
        return Path(path).read_text(errors="replace").strip()
    except OSError:
        return ""


def _driver(interface):
    try:
        return (interface / "driver").resolve(strict=True).name
    except OSError:
        return ""


def _limited(root, bus):
    try:
        controller = (root / bus).resolve(strict=True).parent
        return (controller / "driver").resolve(strict=True).name in ("dwc2", "dwc_otg")
    except OSError:
        return False


def slots(sys_usb=None, sys_module=None):
    """{"used", "total"} of the fullest such port, or None on other controllers."""
    root = Path(SYS_USB if sys_usb is None else sys_usb)
    modules = Path(SYS_MODULE if sys_module is None else sys_module)
    try:
        nodes = [node for node in root.iterdir() if ":" not in node.name]
    except OSError:
        return None
    used = {node.name[3:]: 0 for node in nodes if node.name.startswith("usb") and _limited(root, node.name)}
    for node in nodes:
        bus = node.name.partition("-")[0]
        if bus not in used:
            continue
        drivers = set()
        stick = "%s:%s" % (_read(node / "idVendor").lower(), _read(node / "idProduct").lower()) in hardware.RTL_SDR
        for interface in node.glob("*:*"):
            driver = _driver(interface)
            if driver == "btusb" or stick and driver == "usbfs":     # a program has the stick open
                drivers.add(driver)
            elif driver and (interface / "ieee80211").is_dir():
                drivers.add(driver)
                if driver in TWO_SLOTS and not _read(modules / driver / "version").startswith(ONE_SLOT_BUILD):
                    used[bus] += 1
        used[bus] += len(drivers)
    return {"used": max(used.values()), "total": SLOTS} if used else None


def _built_in(hub, ports):
    kind = ports[hub][0].lower()
    return kind in BUILT_IN_HUBS or kind == PI_3B_PLUS_HUB and any(
        port.startswith(hub + ".") and device[0].lower() == PI_3B_PLUS_ETHERNET for port, device in ports.items())


def full(found):
    return bool(found) and found["used"] >= found["total"]


class HubWatch:
    """Notices two or more devices on one hub leaving together and coming back while the hub itself stays."""

    def __init__(self):
        self._ports, self._left, self._at = None, {}, []
        self.count = 0

    def look(self, ports, now):
        """ports: powerguard.usb_snapshot()."""
        before, self._ports = self._ports, dict(ports)
        if before is None:
            return
        gone = {}
        for port, device in before.items():
            hub = port.rpartition(".")[0]
            if hub and ports.get(port) != device and hub in before and ports.get(hub) == before[hub] and \
                    not _built_in(hub, before):
                gone.setdefault(hub, {})[port] = device
        for hub, devices in gone.items():
            if len(devices) >= 2:
                self._left[hub] = (now, devices)
        for hub, (at, devices) in list(self._left.items()):
            back = [port for port, device in devices.items()
                    if port in ports and ports[port][0] == device[0] and ports[port] != device]
            if len(back) >= 2:
                del self._left[hub]
                self.count += 1
                self._at.append(now)
            elif now - at > DROP_RETURN:
                del self._left[hub]
        self._at = [at for at in self._at if now - at <= DROP_WINDOW]

    def status(self, now):
        return {"count": self.count,
                "dropping": len(self._at) >= DROPS and now - self._at[-1] <= DROP_SHOWN}
