"""Fixed phone setup network owner; no application imports or caller-selected networks.

The installed caller validates and buffers this whole file before executing it
with OS authorization. HTTP, account keys and browser authentication stay outside
this helper. NetworkManager owns DHCP and the volatile protected AP connection.
"""

import configparser
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid

PROTOCOL = 2
SECONDS, CLOSE_SECONDS = 900, 45
NM, NM_PATH = "org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager"
PROPS = "org.freedesktop.DBus.Properties"
PERMISSIONS = (NM + ".network-control", NM + ".settings.modify.system", NM + ".wifi.share.protected")
SIGNATURES = {(PROPS, "Get"): "ss", (PROPS, "GetAll"): "s", (NM, "GetDeviceByIpIface"): "s",
              (NM, "GetPermissions"): "", (NM, "AddAndActivateConnection2"): "a{sa{sv}}ooa{sv}",
              (NM, "DeactivateConnection"): "o", (NM, "ActivateConnection"): "ooo",
              (NM + ".Settings.Connection", "GetSettings"): ""}


class Refused(RuntimeError):
    pass


def clock():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def read_config(launcher=subprocess.Popen):
    """Inspect standard merged configuration without starting or reloading NM."""
    proc = launcher(['/usr/sbin/NetworkManager', '--print-config'], stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, close_fds=True, cwd='/',
                    env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'})
    output, count, deadline = bytearray(), 0, clock() + 5
    pipes = [proc.stdout, proc.stderr]
    try:
        while pipes and clock() < deadline:
            for pipe in select.select(pipes, [], [], min(.1, max(0, deadline - clock())))[0]:
                data = os.read(pipe.fileno(), 4096)
                count += len(data)
                if count > 262144:
                    raise Refused('System network configuration could not be checked. Use the same-network page.')
                if not data:
                    pipes.remove(pipe)
                elif pipe is proc.stdout:
                    output.extend(data)
        if pipes or proc.wait(timeout=max(.01, deadline - clock())) != 0:
            raise Refused('System network configuration could not be checked. Use the same-network page.')
        return output.decode('utf-8')
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=1)
        proc.stdout.close()
        proc.stderr.close()


def prerequisites(find=shutil.which, read=read_config):
    if not find("dnsmasq"):
        return "Setup Wi-Fi needs dnsmasq-base. Update or repair the installed package."
    if not find("wpa_supplicant"):
        return "Setup Wi-Fi needs wpasupplicant. Update or repair the installed package."
    try:
        config = configparser.ConfigParser(interpolation=None, strict=False)
        config.read_string(read())
        backend = config.get('main', 'firewall-backend', fallback='').strip().lower()
    except Exception:
        return 'System network configuration could not be checked. Use the same-network page.'
    if not backend and not (find("nft") or find("iptables")):
        return "Setup Wi-Fi needs the system firewall tools. Update or repair the installed package."
    if backend in ('nftables', 'iptables') and not find('nft' if backend == 'nftables' else 'iptables'):
        return 'The configured network firewall tool is unavailable. Repair the OS network configuration.'
    if backend not in ('', 'nftables', 'iptables', 'none'):
        return 'The network firewall configuration is unsupported. Use the same-network page.'
    return ""


def builtin_identity(root=Path("/sys/class/net")):
    found = []
    for entry in root.iterdir():
        if not (entry / "phy80211").exists():
            continue
        device = (entry / "device").resolve(strict=True)
        phy = (entry / "phy80211").resolve(strict=True)
        if "/virtual/" in str(device):
            continue
        if any((parent / "subsystem").resolve().name == "usb" for parent in (device, *device.parents)):
            continue
        bus = (device / "subsystem").resolve().name
        if bus not in ("sdio", "pci", "platform"):
            continue
        found.append({"interface": entry.name, "device": str(device), "phy": str(phy),
                      "ifindex": int((entry / "ifindex").read_text())})
    if len(found) != 1:
        raise Refused("No unique built-in Wi-Fi found. Use the same-network page.")
    return found[0]


class Network:
    def __init__(self, bus=None, identity=builtin_identity, now=clock, sleep=time.sleep,
                 check_prerequisites=prerequisites):
        self._bus, self.identity_reader = bus, identity
        self.clock, self.sleep, self.check_prerequisites = now, sleep, check_prerequisites
        self.identity = None
        self.owner = self.device_path = self.active = self.profile = ""
        self.previous = self.previous_uuid = self.address = ""
        self.uuid = str(uuid.uuid4())
        self.ssid, self.password = "Quartermaster-" + secrets.token_hex(2).upper(), secrets.token_hex(6)
        self.attempted = False
        self.snapshot = None
        self.close_deadline = None
        self.outcome = "unchanged"
        self.cancelled = None

    def bus(self):
        if self._bus is None:
            import dbus
            self._bus = dbus.SystemBus(private=True)
        return self._bus

    def _call(self, path, interface, method, *args):
        bus = self.bus()
        timeout = 5 if self.close_deadline is None else min(5, self.close_deadline - self.clock())
        if timeout <= 0:
            raise Refused("Wi-Fi restoration could not be confirmed in time.")
        owner = str(bus.call_blocking("org.freedesktop.DBus", "/org/freedesktop/DBus",
                    "org.freedesktop.DBus", "GetNameOwner", "s", (NM,), timeout=timeout))
        if not self.owner:
            self.owner = owner
        if self.owner != owner:
            raise Refused("NetworkManager changed. Reopen setup.")
        timeout = 5 if self.close_deadline is None else min(5, self.close_deadline - self.clock())
        if timeout <= 0:
            raise Refused("Wi-Fi restoration could not be confirmed in time.")
        if method == "AddAndActivateConnection2" and self.cancelled is not None and self.cancelled.is_set():
            self.attempted = False  # Owner lookup completed; activation was never dispatched.
            raise Refused("Setup was canceled before Wi-Fi changed.")
        # A ProxyObject's implicit Introspect has a separate unbounded wait.
        # Explicit signatures also preserve object-path argument types.
        return bus.call_blocking(self.owner, path, interface, method, SIGNATURES[(interface, method)],
                                 args, timeout=timeout)

    def _get(self, path, interface, name):
        return self._call(path, PROPS, "Get", interface, name)

    def _all(self, path, interface):
        return self._call(path, PROPS, "GetAll", interface)

    def device(self):
        if self.identity_reader() != self.identity:
            raise Refused("Built-in Wi-Fi changed. Reopen setup.")
        dev = self._all(self.device_path, NM + ".Device")
        if str(dev.get("Interface")) != self.identity["interface"] or int(dev.get("DeviceType", 0)) != 2:
            raise Refused("Built-in Wi-Fi identity changed. Reopen setup.")
        return dev

    def current(self):
        dev = self.device()
        active = str(dev.get("ActiveConnection", "/"))
        props = self._all(active, NM + ".Connection.Active") if active != "/" else {}
        return dev, active, props

    def owned(self, active, props, *, unknown=False):
        return (active != "/" and (unknown or active == self.active) and
                str(props.get("Uuid")) == self.uuid and
                list(map(str, props.get("Devices", ()))) == [self.device_path] and
                (unknown or str(props.get("Connection")) == self.profile))

    def ready_snapshot(self):
        dev, active, props = self.current()
        if (not self.owned(active, props) or int(dev.get("State", 0)) != 100 or
                int(props.get("State", 0)) != 2 or not dev.get("Managed") or
                int(self._get(self.device_path, NM + ".Device.Wireless", "Mode")) != 3):
            raise Refused("The setup Wi-Fi connection changed.")
        ip4 = str(dev.get("Ip4Config", "/"))
        if ip4 == "/":
            raise Refused("Setup Wi-Fi has no IPv4 address.")
        rows = self._get(ip4, NM + ".IP4Config", "AddressData")
        if not rows:
            raise Refused("Setup Wi-Fi has no IPv4 address.")
        address = ipaddress.IPv4Address(str(rows[0]["address"]))
        if address.is_unspecified or address.is_loopback or address.is_link_local or address.is_multicast:
            raise Refused("Setup Wi-Fi has no usable IPv4 address.")
        after, path, current = self.current()
        if (not self.owned(path, current) or int(after.get("State", 0)) != 100 or
                int(current.get("State", 0)) != 2 or str(after.get("Ip4Config")) != ip4 or
                int(self._get(self.device_path, NM + ".Device.Wireless", "Mode")) != 3):
            raise Refused("The setup Wi-Fi connection changed.")
        return active, self.profile, ip4, str(address)

    def start(self, cancelled):
        import dbus
        self.cancelled = cancelled
        problem = self.check_prerequisites()
        if problem:
            raise Refused(problem)
        self.identity = self.identity_reader()
        self.device_path = str(self._call(NM_PATH, NM, "GetDeviceByIpIface", self.identity["interface"]))
        version = re.match(r"(\d+)\.(\d+)", str(self._get(NM_PATH, NM, "Version")))
        if version is None or tuple(map(int, version.groups())) < (1, 42):
            raise Refused("Setup Wi-Fi needs NetworkManager 1.42 or newer.")
        permissions = self._call(NM_PATH, NM, "GetPermissions")
        if any(str(permissions.get(action, "")) != "yes" for action in PERMISSIONS):
            raise Refused("The OS did not permit protected setup Wi-Fi. Use the same-network page.")
        dev, before, props = self.current()
        state = int(dev.get("State", 0))
        mode = int(self._get(self.device_path, NM + ".Device.Wireless", "Mode"))
        if (not dev.get("Managed") or state not in (30, 100) or mode not in (0, 2) or
                (state == 100 and (before == "/" or int(props.get("State", 0)) != 2))):
            raise Refused("Built-in Wi-Fi is off, busy or already an access point.")
        if not int(self._get(self.device_path, NM + ".Device.Wireless", "WirelessCapabilities")) & 0x40:
            raise Refused("Built-in Wi-Fi cannot create a setup network.")
        if before != "/":
            self.previous_uuid, self.previous = str(props["Uuid"]), str(props["Connection"])
        settings = {
            "connection": {"id": self.ssid, "uuid": self.uuid, "type": "802-11-wireless",
                           "interface-name": self.identity["interface"], "autoconnect": dbus.Boolean(False)},
            "802-11-wireless": {"ssid": dbus.ByteArray(self.ssid.encode()), "mode": "ap", "band": "bg"},
            "802-11-wireless-security": {"key-mgmt": "wpa-psk", "psk": self.password,
                                         "proto": dbus.Array(["rsn"], signature="s")},
            "ipv4": {"method": "shared", "never-default": dbus.Boolean(True)},
            "ipv6": {"method": "disabled"},
        }
        fresh, current, _ = self.current()
        if current != before or int(fresh.get("State", 0)) != state:
            raise Refused("Wi-Fi changed before setup started. Reopen setup.")
        if cancelled.is_set():
            return
        self.attempted = True
        profile, active, _ = self._call(NM_PATH, NM, "AddAndActivateConnection2",
            dbus.Dictionary(settings, signature="sa{sv}"), self.device_path, "/",
            dbus.Dictionary({"persist": "volatile", "bind-activation": "dbus-client"}, signature="sv"))
        self.profile, self.active = str(profile), str(active)
        deadline = self.clock() + 40
        while not cancelled.is_set() and self.clock() < deadline:
            dev, current, props = self.current()
            if current != self.active or not self.owned(current, props):
                raise Refused("Wi-Fi changed during setup startup.")
            if int(dev.get("State", 0)) == 100 and int(props.get("State", 0)) == 2:
                self.snapshot = self.ready_snapshot()
                self.address = self.snapshot[-1]
                return
            if int(props.get("State", 0)) == 4:
                break
            self.sleep(0.1)
        if not cancelled.is_set():
            raise Refused("Setup Wi-Fi activation or DHCP failed. Check Home Wi-Fi and try again.")

    def intact(self):
        try:
            return self.ready_snapshot() == self.snapshot
        except Exception:
            return False

    def _qualify_lost_reply(self, active, props):
        if not self.owned(active, props, unknown=True):
            return False
        profile = str(props.get("Connection", "/"))
        settings = self._call(profile, NM + ".Settings.Connection", "GetSettings")
        connection, wifi = settings.get("connection", {}), settings.get("802-11-wireless", {})
        if (str(connection.get("uuid")) != self.uuid or str(connection.get("interface-name")) != self.identity["interface"]
                or connection.get("autoconnect") is None or bool(connection["autoconnect"]) or str(wifi.get("mode")) != "ap"
                or bytes(wifi.get("ssid", b"")) != self.ssid.encode()
                or settings.get("ipv4", {}).get("method") != "shared"):
            return False
        self.active, self.profile = active, profile
        return True

    def _close(self):
        if not self.attempted:
            return "unchanged"
        dev, active, props = self.current()
        if not self.active and not self._qualify_lost_reply(active, props):
            return "unconfirmed"
        if not self.owned(active, props):
            return "superseded"  # Includes a deliberate user disconnect.
        if not dev.get("Managed") or int(dev.get("State", 0)) <= 20:
            return "superseded"
        self._call(NM_PATH, NM, "DeactivateConnection", self.active)
        while self.clock() < self.close_deadline:
            dev, active, props = self.current()
            state = int(dev.get("State", 0))
            if not dev.get("Managed") or state <= 20:
                return "superseded"
            if active not in (self.active, "/"):
                return "superseded"
            if active == "/" and state == 30:
                break
            if active == "/" and state not in (110, 120):
                return "superseded"
            self.sleep(0.1)
        else:
            return "unconfirmed"
        if not self.previous:
            return "disconnected"
        settings = self._call(self.previous, NM + ".Settings.Connection", "GetSettings")
        connection, wifi = settings.get("connection", {}), settings.get("802-11-wireless", {})
        if (str(connection.get("uuid")) != self.previous_uuid or connection.get("type") != "802-11-wireless"
                or str(connection.get("interface-name", "")) not in ("", self.identity["interface"])
                or wifi.get("mode", "infrastructure") != "infrastructure"):
            return "unconfirmed"
        dev, active, _ = self.current()
        if active != "/" or int(dev.get("State", 0)) != 30 or not dev.get("Managed"):
            return "superseded"
        restored = str(self._call(NM_PATH, NM, "ActivateConnection", self.previous, self.device_path, "/"))
        while self.clock() < self.close_deadline:
            dev, active, props = self.current()
            if active != restored:
                return "superseded" if active != "/" else "unconfirmed"
            if (str(props.get("Uuid")) != self.previous_uuid or str(props.get("Connection")) != self.previous):
                return "unconfirmed"
            if int(props.get("State", 0)) == 2 and int(dev.get("State", 0)) == 100:
                return "restored"
            self.sleep(0.1)
        return "unconfirmed"

    def close(self):
        self.close_deadline = self.clock() + CLOSE_SECONDS
        try:
            self.outcome = self._close()
        except Exception:
            self.outcome = "unconfirmed"
        finally:
            if self._bus is not None:
                try:
                    self._bus.close()
                except Exception:
                    self.outcome = "unconfirmed"
                self._bus = None
        return self.outcome != "unconfirmed"


class Controls:
    """Drain only fixed bounded control records; never parse arbitrary requests."""
    def __init__(self, fd=0, now=clock):
        self.fd, self.clock = fd, now
        self.buffer = b""
        self.cancelled = threading.Event()
        self.started = threading.Event()
        self.served = threading.Event()
        self.can_serve = False
        self.lock = threading.Lock()
        self.last = now()

    def drain(self):
        with self.lock:
            if self.started.is_set() and self.clock() - self.last > 10:
                self.cancelled.set()
                return
            if not select.select([self.fd], [], [], 0)[0]:
                return
            data = os.read(self.fd, 128)
            if not data:
                self.cancelled.set()
                return
            self.buffer += data
            if len(self.buffer) > 256:
                self.cancelled.set()
                return
            while b"\n" in self.buffer:
                record, self.buffer = self.buffer.split(b"\n", 1)
                if record == b"start" and not self.started.is_set():
                    self.started.set()
                elif record == b"keep" and self.started.is_set():
                    pass
                elif record == b"serve" and self.can_serve and not self.served.is_set():
                    self.served.set()
                else:
                    self.cancelled.set()
                    return
                self.last = self.clock()

    def is_set(self):
        # Drain queued cancellation immediately before the activation dispatch,
        # even if the reader thread has not been scheduled since a D-Bus wait.
        self.drain()
        return self.cancelled.is_set()

    def run(self):
        try:
            while not self.cancelled.is_set():
                select.select([self.fd], [], [], 0.1)
                self.drain()
        finally:
            self.cancelled.set()


def emit(value, fd=1):
    data = (json.dumps(dict(protocol=PROTOCOL, **value), separators=(",", ":")) + "\n").encode()
    if len(data) > 1024:
        raise ValueError("protocol")
    os.set_blocking(fd, False)
    deadline = clock() + 2
    while data and clock() < deadline:
        if select.select([], [fd], [], 0.1)[1]:
            try:
                data = data[os.write(fd, data):]
            except BlockingIOError:
                pass
    if data:
        raise OSError("protocol output blocked")


def run(network, controls, send=emit):
    error = ""
    try:
        send({"state": "trusted"})
        deadline = clock() + 60
        while not controls.started.wait(0.1):
            if controls.cancelled.is_set() or clock() >= deadline:
                return
        if controls.cancelled.is_set():
            return
        network.start(controls)
        if controls.cancelled.is_set():
            return
        if not network.intact():
            raise Refused("Setup Wi-Fi changed before the page was ready.")
        expires = clock() + SECONDS
        controls.can_serve = True
        send({"state": "ready", "ssid": network.ssid, "password": network.password,
              "address": network.address, "expires": expires})
        while not controls.served.wait(0.1):
            if controls.is_set() or clock() >= expires:
                return
        if controls.is_set() or not network.intact() or clock() >= expires:
            raise Refused("Setup Wi-Fi changed before the page was ready.")
        send({"state": "serving"})
        while not controls.cancelled.wait(0.25):
            if clock() >= expires:
                error = "Setup expired. Reopen it for a new network and PIN."
                break
            if not network.intact():
                error = "Wi-Fi changed. Close setup and check Home Wi-Fi."
                break
    except Refused as exc:
        error = str(exc)
    except Exception:
        error = "Setup Wi-Fi activation or DHCP failed. Check Home Wi-Fi and try again."
    finally:
        try:
            send({"state": "closing", "error": error})
        except Exception:
            pass  # Notification failure must never skip owned-network cleanup.
        try:
            network.close()
        except Exception:
            network.outcome = "unconfirmed"
        send({"state": "closed", "outcome": network.outcome, "error": error})


def main():
    if len(sys.argv) != 1 or os.geteuid() != 0 or Path("/proc/self/uid_map").read_text().split() != ["0", "0", "4294967295"]:
        return 2
    # A stable inode shared by sessions in the standard OS mount view. Never unlink.
    parent = os.open("/run", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    lock = None
    try:
        info = os.fstat(parent)
        if info.st_uid != 0 or info.st_mode & 0o022:
            return 2
        lock = os.open("quartermaster-phone-setup.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                       0o600, dir_fd=parent)
        info = os.fstat(lock)
        if info.st_uid != 0 or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077:
            return 2
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 75
        controls = Controls()
        threading.Thread(target=controls.run, daemon=True, name="setup-controls").start()
        run(Network(), controls)
        return 0
    except Exception:
        return 2
    finally:
        if lock is not None:
            os.close(lock)
        os.close(parent)


if __name__ == "__main__":
    raise SystemExit(main())
