"""Temporary phone setup, using synthetic NetworkManager and loopback HTTP only."""

import sys
import threading
import time
import types

import pytest

from quartermaster.online import accounts, homewifi, setup_network
from quartermaster.online.setup_server import SetupServer
from quartermaster.system import ownership
from tests.test_setup import Browser
from tools import phone_setup_network as backend

NM, PATH = homewifi.NM, homewifi.NM_PATH
DEVICE = "/device/builtin"


@pytest.fixture(autouse=True)
def dbus_types(monkeypatch):
    monkeypatch.setitem(sys.modules, "dbus", types.SimpleNamespace(
        Boolean=bool, ByteArray=bytes, Array=lambda value, signature=None: value,
        Dictionary=lambda value, signature=None: value))


class Bus:
    def __init__(self, connected=True):
        self.owner = ":1.42"
        self.current = "/active/home" if connected else "/"
        self.uuids = {"/active/home": "original-profile"}
        self.calls, self.added = [], []
        self.permissions = {action: "yes" for action in backend.PERMISSIONS}
        self.caps, self.managed, self.closed = 0x40, True, False
        self.fail_add = self.fail_restore = False
        self.connection_uuid = "original-profile"
        self.mode = 2
        self.hook = lambda *args: None
        self.profile_override = {}
        self.timeouts = []
        self.owner_hook = lambda: None
        self.states = []
        self.state_override = None

    def get_name_owner(self, name):
        assert name == NM
        return self.owner

    def call_blocking(self, owner, path, interface, method, signature, args, timeout):
        assert 0 < timeout <= 5
        self.timeouts.append(timeout)
        if method == "GetNameOwner":
            assert signature == "s" and args == (NM,)
            self.owner_hook()
            return self.owner
        assert owner == self.owner
        assert signature == backend.SIGNATURES[(interface, method)]
        return self.call(path, method, args)

    def get_object(self, owner, path):
        pytest.fail("proxy introspection must never bypass the explicit call deadline")

    def call(self, path, method, args):
        self.calls.append((path, method, args))
        self.hook(path, method, args)
        if method == "GetDeviceByIpIface":
            assert args == ("wlan0",)
            return DEVICE
        if method == "GetPermissions":
            return self.permissions
        if method == "GetAll":
            if args == (NM + ".Connection.Active",):
                return {"Uuid": self.uuids[path], "State": 2, "Devices": [DEVICE],
                        "Connection": self.profile_override.get(path,
                            "/settings/volatile" if path == "/active/setup" else "/settings/home")}
            state = self.states.pop(0) if self.states else self.state_override
            return {"Managed": self.managed, "State": state if state is not None else 100 if self.current != "/" else 30,
                    "ActiveConnection": self.current, "Interface": "wlan0", "DeviceType": 2,
                    "Ip4Config": "/ip4/setup" if self.current == "/active/setup" else "/ip4/home"}
        if method == "Get":
            interface, name = args
            if name == "Version":
                return "1.52.1"
            if name == "Mode":
                return self.mode
            if name == "WirelessCapabilities":
                return self.caps
            if name == "ActiveConnection":
                return self.current
            if name == "Uuid":
                return self.uuids[path]
            if name == "Connection":
                return "/settings/home"
            if name == "State":
                return (100 if self.current != "/" else 30) if interface == NM + ".Device" else 2
            if name == "Ip4Config":
                return "/ip4/setup"
            if name == "AddressData":
                return [{"address": "10.42.0.1", "prefix": 24}]
        if method == "AddAndActivateConnection2":
            settings, device, specific, options = args
            assert device == DEVICE and specific == "/"
            self.added.append((settings, options))
            self.current = "/active/setup"
            self.mode = 3
            self.uuids[self.current] = settings["connection"]["uuid"]
            if self.fail_add:
                raise OSError("lost reply")
            return "/settings/volatile", self.current, {}
        if method == "DeactivateConnection":
            assert args == ("/active/setup",), "only the exact owned activation may be stopped"
            self.current = "/"
            self.mode = 2
            return
        if method == "GetSettings":
            if path == "/settings/volatile":
                return self.added[0][0]
            assert path == "/settings/home"
            return {"connection": {"uuid": self.connection_uuid, "type": "802-11-wireless", "interface-name": "wlan0"},
                    "802-11-wireless": {"mode": "infrastructure"}}
        if method == "ActivateConnection":
            assert args == ("/settings/home", DEVICE, "/")
            if not self.fail_restore:
                self.current = "/active/home"
            return "/active/home"
        raise AssertionError((path, method, args))

    def close(self):
        self.closed = True
        if self.current == "/active/setup":
            self.current = "/"


def network(bus):
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds
    return backend.Network(bus=bus, identity=lambda: {"interface": "wlan0", "device": "builtin", "phy": "phy0", "ifindex": 3},
                           now=lambda: now[0], sleep=sleep, check_prerequisites=lambda: "")


def test_ap_is_protected_volatile_and_only_displaces_builtin_then_restores_original():
    bus = Bus()
    before = dict(bus.uuids)
    net = network(bus)
    net.start(threading.Event())
    assert net.address == "10.42.0.1" and net.intact()
    settings, options = bus.added[0]
    assert options == {"persist": "volatile", "bind-activation": "dbus-client"}
    assert settings["connection"]["interface-name"] == "wlan0"
    assert settings["connection"]["autoconnect"] is False
    assert settings["802-11-wireless"]["mode"] == "ap"
    assert settings["802-11-wireless-security"]["proto"] == ["rsn"]
    assert settings["ipv4"]["never-default"] is True
    assert net.close() and bus.current == "/active/home" and bus.closed
    assert all(bus.uuids[path] == ident for path, ident in before.items())
    assert not any(method in ("Delete", "Update", "CheckpointCreate", "Set") for _, method, _ in bus.calls)


@pytest.mark.parametrize("kind", ["permission", "capability", "unmanaged"])
def test_refusal_happens_before_any_network_mutation(kind):
    bus = Bus()
    if kind == "permission":
        bus.permissions[backend.PERMISSIONS[-1]] = "auth"
    elif kind == "capability":
        bus.caps = 0
    else:
        bus.managed = False
    net = network(bus)
    with pytest.raises(backend.Refused):
        net.start(threading.Event())
    assert net.close() and not bus.added and bus.current == "/active/home"


@pytest.mark.parametrize("missing", ["dnsmasq", "firewall", "wpa_supplicant"])
def test_missing_shared_network_prerequisite_refuses_before_displacing_wifi(missing):
    def find(name):
        return None if name == missing or (missing == "firewall" and name in ("nft", "iptables")) else "/usr/bin/" + name
    bus = Bus()
    net = network(bus)
    net.check_prerequisites = lambda: backend.prerequisites(find, read=lambda: '[main]\n')
    with pytest.raises(backend.Refused, match="needs"):
        net.start(threading.Event())
    assert not bus.calls and not bus.added


@pytest.mark.parametrize('configured,available,refused', [('nftables', 'iptables', True),
    ('iptables', 'nft', True), ('nftables', 'nft', False), ('iptables', 'iptables', False),
    ('none', 'nft', False), ('', 'nft', False), ('unexpected', 'nft', True)])
def test_effective_firewall_backend_is_respected_before_mutation(configured, available, refused):
    find = lambda name: '/usr/sbin/' + name if name in ('dnsmasq', 'wpa_supplicant', available) else None
    problem = backend.prerequisites(find, read=lambda: '[main]\nfirewall-backend=' + configured)
    assert bool(problem) is refused
    if refused:
        bus, net = Bus(), None
        net = network(bus)
        net.check_prerequisites = lambda: problem
        with pytest.raises(backend.Refused):
            net.start(threading.Event())
        assert not bus.calls and not bus.added


def test_cancel_before_start_makes_no_profile():
    bus = Bus()
    cancel = threading.Event()
    cancel.set()
    net = network(bus)
    net.start(cancel)
    assert net.close() and not bus.added


def test_cancel_during_last_owner_lookup_never_dispatches_activation():
    bus, cancel = Bus(), threading.Event()
    net = network(bus)
    bus.owner_hook = lambda: cancel.set() if net.attempted else None
    with pytest.raises(backend.Refused, match="canceled"):
        net.start(cancel)
    assert not bus.added and not net.attempted
    assert net.close() and net.outcome == "unchanged" and bus.current == "/active/home"


def test_cleanup_deadline_bounds_owner_lookup_and_method_separately():
    bus = Bus()
    now = [0.0]
    net = network(bus)
    net.clock = lambda: now[0]
    net.close_deadline = 3
    bus.owner_hook = lambda: now.__setitem__(0, 2)
    assert net._get(PATH, NM, "Version") == "1.52.1"
    assert bus.timeouts == [3, 1]
    now[0] = 3
    with pytest.raises(backend.Refused, match="in time"):
        net._get(PATH, NM, "Version")
    assert bus.timeouts == [3, 1]


def test_lost_activation_reply_is_cleaned_only_after_exact_owned_uuid_is_found():
    bus = Bus()
    bus.fail_add = True
    net = network(bus)
    with pytest.raises(OSError):
        net.start(threading.Event())
    assert not net.active
    assert net.close() and bus.current == "/active/home"


@pytest.mark.parametrize("change", ["foreign", "daemon", "profile", "restore-fails"])
def test_cleanup_preserves_newer_choice_and_never_claims_unconfirmed_restoration(change):
    bus = Bus()
    net = network(bus)
    net.start(threading.Event())
    if change == "foreign":
        bus.current, bus.uuids["/active/new"] = "/active/new", "newer-choice"
    elif change == "daemon":
        bus.owner = ":1.99"
    elif change == "profile":
        bus.connection_uuid = "replacement-profile"
    else:
        bus.fail_restore = True
    assert net.close() is (change == "foreign")
    assert not any(method == "ActivateConnection" for _, method, _ in bus.calls) or change == "restore-fails"
    if change == "foreign":
        assert bus.current == "/active/new"


def test_offline_start_returns_to_disconnected_without_inventing_a_home_network():
    bus = Bus(connected=False)
    net = network(bus)
    net.start(threading.Event())
    assert net.close() and bus.current == "/"
    assert not any(method == "ActivateConnection" for _, method, _ in bus.calls)


def test_foreign_ap_is_never_displaced():
    bus = Bus()
    bus.mode = 3
    with pytest.raises(backend.Refused, match="already an access point"):
        network(bus).start(threading.Event())
    assert not bus.added


def test_ip_configuration_change_cannot_publish_another_connections_address():
    bus = Bus()
    net = network(bus)

    def change(path, method, args):
        if method == "Get" and args[-1] == "AddressData":
            bus.current = "/active/new"
            bus.uuids[bus.current] = "newer-choice"
    bus.hook = change
    with pytest.raises(backend.Refused, match="changed"):
        net.start(threading.Event())
    assert net.address == "" and net.snapshot is None
    assert net.close() and net.outcome == "superseded"


@pytest.mark.parametrize("change", ["disconnected", "new-during-profile-read", "unmanaged-during-profile-read", "same-uuid-new-object"])
def test_cleanup_never_overwrites_newer_choice_or_disconnect(change):
    bus = Bus()
    net = network(bus)
    net.start(threading.Event())
    if change == "disconnected":
        bus.current = "/"
    elif change == "same-uuid-new-object":
        bus.current = "/active/reused"
        bus.uuids[bus.current] = net.uuid
        bus.profile_override[bus.current] = net.profile
    else:
        def changed(path, method, args):
            if path == "/settings/home" and method == "GetSettings":
                if change == "unmanaged-during-profile-read":
                    bus.managed = False
                else:
                    bus.current = "/active/new"
                    bus.uuids[bus.current] = "newer-choice"
        bus.hook = changed
    assert net.close() and net.outcome == "superseded"
    assert not any(method == "ActivateConnection" for _, method, _ in bus.calls)
    if change not in ("new-during-profile-read", "unmanaged-during-profile-read"):
        assert not any(method == "DeactivateConnection" for _, method, _ in bus.calls)


def test_interface_replacement_cannot_be_cleaned_up_by_old_session():
    bus = Bus()
    net = network(bus)
    net.start(threading.Event())
    net.identity_reader = lambda: {"interface": "wlan0", "device": "replacement", "phy": "phy9", "ifindex": 9}
    assert net.close() is False and net.outcome == "unconfirmed"
    assert not any(method in ("ActivateConnection", "DeactivateConnection") for _, method, _ in bus.calls)


@pytest.mark.parametrize('transition', ['settles', 'foreign', 'timeout', 'disabled', 'unmanaged'])
def test_owned_deactivation_waits_for_idle_without_overwriting_new_choices(transition):
    bus = Bus()
    net = network(bus)
    net.start(threading.Event())

    def hook(path, method, args):
        if method == 'DeactivateConnection':
            bus.states = [110, 110, 30]
            if transition == 'timeout':
                bus.states, bus.state_override = [], 110
            elif transition == 'disabled':
                bus.states = [20]
            elif transition == 'unmanaged':
                bus.managed = False
        elif transition == 'foreign' and method == 'GetAll' and path == DEVICE and len(bus.states) == 1:
            bus.current, bus.uuids['/active/new'] = '/active/new', 'newer-choice'
    bus.hook = hook
    result = net.close()
    restores = [call for call in bus.calls if call[1] == 'ActivateConnection']
    if transition == 'settles':
        assert result and net.outcome == 'restored' and len(restores) == 1
    elif transition == 'timeout':
        assert not result and net.outcome == 'unconfirmed' and not restores
    else:
        assert result and net.outcome == 'superseded' and not restores
        if transition == 'foreign':
            assert bus.current == '/active/new'


@pytest.mark.parametrize('kind', ['sdio', 'pci', 'usb-ancestor', 'virtual', 'ambiguous'])
def test_builtin_selection_requires_one_physical_non_usb_identity(tmp_path, kind):
    root = tmp_path / 'sys/class/net'
    root.mkdir(parents=True)
    buses = tmp_path / 'sys/bus'
    for bus in ('sdio', 'pci', 'usb'):
        (buses / bus).mkdir(parents=True)

    def add(name, bus, parent='physical', number=3):
        device = tmp_path / 'sys/devices' / parent / name
        device.mkdir(parents=True)
        (device / 'subsystem').symlink_to(buses / bus)
        (device / 'phy').mkdir()
        entry = root / name
        entry.mkdir()
        (entry / 'device').symlink_to(device)
        (entry / 'phy80211').symlink_to(device / 'phy')
        (entry / 'ifindex').write_text(str(number))
        return device
    if kind == 'usb-ancestor':
        device = add('wlan0', 'sdio', 'external')
        (device.parent / 'subsystem').symlink_to(buses / 'usb')
    else:
        device = add('wlan0', 'pci' if kind == 'pci' else 'sdio', 'virtual' if kind == 'virtual' else 'physical')
    add('wlan1', 'usb', 'usb', 9)
    if kind == 'ambiguous':
        add('wlan2', 'pci', 'second', 10)
    if kind in ('sdio', 'pci'):
        assert backend.builtin_identity(root) == dict(interface='wlan0', device=str(device), phy=str(device / 'phy'), ifindex=3)
    else:
        with pytest.raises(backend.Refused, match='unique built-in'):
            backend.builtin_identity(root)


def test_wifi_qr_escapes_delimiters_and_session_credentials_are_fresh(monkeypatch):
    assert setup_network.wifi_qr('a;b:c,d"e\\f', 'p;q:r,s"t\\u') == (
        'WIFI:T:WPA;S:a\\;b\\:c\\,d\\"e\\\\f;P:p\\;q\\:r\\,s\\"t\\\\u;;')
    values = iter(('abcd', '0123456789ab', 'cdef', 'abcdef012345'))
    calls = []

    def fresh(length):
        calls.append(length)
        return next(values)
    monkeypatch.setattr(backend.secrets, 'token_hex', fresh)
    a, b = backend.Network(), backend.Network()
    assert (a.ssid, a.password, b.ssid, b.password) == ('Quartermaster-ABCD', '0123456789ab',
        'Quartermaster-CDEF', 'abcdef012345')
    assert calls == [2, 6, 2, 6] and a.uuid != b.uuid


def eventually(test):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if test():
            return
        time.sleep(0.01)
    assert test()


class LocalNetwork:
    ssid, password, address = "Quartermaster-TEST", "synthetic-password", "127.0.0.1"

    def __init__(self):
        self.closed = False

    def start(self, cancel):
        pass

    def intact(self):
        return True

    def close(self):
        self.closed = True
        return True


def test_first_use_local_http_roundtrip_then_cancel_closes_server_and_releases_owner(tmp_path):
    net = LocalNetwork()
    session = setup_network.Session(lambda: SetupServer(
        tmp_path / "logs", accounts_path=tmp_path / "accounts.json", port=0,
        tester=lambda *args: pytest.fail("setup network never contacts an upload service")), network=net).start()
    try:
        eventually(lambda: session.state == "ready")
        server = session.server
        browser = Browser(server.port)
        assert browser.request("POST", "/unlock", {"pin": server.pin})[0] == 303
        page = browser.request("GET", "/")[1]
        assert "Internet access is not required" in page
        key = "synthetic-wardrift-token-123"
        assert browser.request("POST", "/save", {"csrf": server.csrf, "wardrift_key": key})[0] == 303
        assert accounts.load(tmp_path / "accounts.json")["wardrift_key"] == key
        assert key not in browser.request("GET", "/")[1]
        assert browser.request("POST", "/upload", {"csrf": server.csrf})[0] == 409
    finally:
        session.close()
        session.thread.join(3)
    assert session.state == "closed" and net.closed and ownership.owner() is None
    with pytest.raises(OSError):
        Browser(server.port).request("GET", "/")


def test_scan_ownership_refuses_setup_before_network_start():
    ownership.claim("wardrive")
    try:
        with pytest.raises(ownership.Busy):
            setup_network.Session(lambda: None, network=LocalNetwork()).start()
    finally:
        ownership.release("wardrive")


def test_identical_session_claim_cannot_release_the_first_owner():
    ownership.claim_exclusive("phone setup")
    try:
        second = setup_network.Session(lambda: None, network=LocalNetwork())
        with pytest.raises(ownership.Busy):
            second.start()
        assert not second.claimed and ownership.owner() == "phone setup"
    finally:
        ownership.release("phone setup")


def test_network_cleanup_runs_even_if_http_start_and_stop_both_fail():
    net = LocalNetwork()

    class BrokenServer:
        def start(self):
            raise OSError("synthetic bind failure")

        def stop(self):
            raise OSError("synthetic close failure")
    session = setup_network.Session(BrokenServer, network=net).start()
    session.thread.join(3)
    assert net.closed and session.state == "closed" and ownership.owner() is None
