"""The user lease and privileged helper must agree before ordinary scans resume."""

import errno
import json

import pytest

from quartermaster.radio import autoconnect, managed_scan
from quartermaster.radio.helper_client import HelperError
from tests.test_exclusive_scans import OwnedRadios
from tests.test_managed_scan import Journal, System
from tests.test_radiod import radiod


class ConnectedClient:
    """The actual helper request parser and session, without a live OS socket."""

    def __init__(self, helper, trace):
        self.helper, self.trace = helper, trace
        self.session = helper.open_session(lambda _: None)
        self.features = frozenset(self.request("hello")["features"])
        self.closed = False

    def request(self, command, timeout=None, **args):
        response = self.session.handle(json.dumps(dict(cmd=command, **args)).encode())
        self.trace.append((command, dict(response)))
        if not response["ok"]:
            raise HelperError(response["error"])
        return response

    def close(self):
        if not self.closed:
            self.closed = True
            self.helper.close_session(self.session)


@pytest.fixture
def integrated(tmp_path):
    radios = OwnedRadios(tmp_path)
    journal, order, trace = Journal(), [], []
    system = System(journal, order)
    system.ident = autoconnect.System(net=radios.net).identity("wlan1")
    # The real journal only permits sysfs identities; temporary fixture files
    # supply inode/index values without becoming a real host USB directory.
    system.ident[0] = "/sys/devices/usb1/1-1"
    radios.unmanaged = False
    original_set = system.set_managed

    def set_managed(*args):
        original_set(*args)
        radios.unmanaged = not system.props["Managed"]
        trace.append(("managed", system.props["Managed"]))

    system.set_managed = set_managed
    helper = radiod.Helper(radios.system(), str(tmp_path / "helper-state.json"))
    clients = []

    def connect():
        client = ConnectedClient(helper, trace)
        clients.append(client)
        return client, "ready", ""

    lease = managed_scan.Lease(system, journal, connect=connect, sleep=lambda _: None)
    yield lease, system, journal, radios, helper, trace, connect
    for client in clients:
        client.close()


def test_real_helper_scan_completion_and_release_precede_managed_restore(integrated):
    lease, system, journal, radios, helper, trace, _ = integrated
    assert lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2]) == {"state": "ready"}
    result = lease.scan([5180, 5955])
    assert "Harbor" in result["text"] and not system.props["Managed"]
    assert lease.close(recording=True)
    release = next(i for i, item in enumerate(trace) if item[0] == "exclusive_release" and item[1].get("settled"))
    restored = trace.index(("managed", True))
    assert release < restored
    assert not journal.rows and not helper.exclusive and radios.events.closed
    assert (radios.net / "wlan1" / "flags").read_text() == "0x0"


@pytest.mark.parametrize("error", ["command failed (-95)", "command failed (-105)", "tool unavailable"])
def test_clean_start_refusal_can_restore_before_ordinary_fallback(integrated, error):
    lease, system, journal, radios, helper, trace, _ = integrated
    radios.abort.append((1, error))
    with pytest.raises(HelperError):
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2])
    assert not system.props["Managed"] and journal.rows
    assert lease.close(recording=True)
    assert system.props["Managed"] and not journal.rows and not helper.exclusive
    assert not any("trigger" in command for command in radios.calls)
    assert any(command == "exclusive_release" and result.get("settled") for command, result in trace
               if isinstance(result, dict))


def test_lost_completion_and_failed_kernel_drain_keep_managed_false(integrated):
    lease, system, journal, radios, helper, _, connect = integrated
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2])
    radios.events.completed = OSError(errno.ETIMEDOUT, "completion lost")
    with pytest.raises(HelperError):
        lease.scan([5180, 5955])
    # Explicit cleanup and helper EOF both fail to prove the kernel idle.
    radios.abort.extend([(1, "command failed (-105)")] * 2)
    with pytest.raises(HelperError):
        lease.close(recording=True)
    assert not system.props["Managed"] and journal.rows and helper.exclusive
    assert journal.rows[0]["scan_sent"]
    # A later same-boot recovery can finish the old closed owner's barrier.
    recovered = managed_scan.Lease(system, journal, connect=connect, sleep=lambda _: None)
    assert recovered.close(recording=True)
    assert system.props["Managed"] and not journal.rows and not helper.exclusive


def test_new_worker_recovers_persisted_lease_after_old_helper_socket_closes(integrated):
    lease, system, journal, _, helper, trace, connect = integrated
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2])
    lease.scan([5180, 5955])
    # Simulate the ordinary worker dying: socket EOF cleans the helper only.
    lease.client.close()
    assert not system.props["Managed"] and journal.rows and not helper.exclusive
    recovered = managed_scan.Lease(system, journal, connect=connect, sleep=lambda _: None)
    assert recovered.close(recording=True)
    assert system.props["Managed"] and not journal.rows
    assert sum(command == "exclusive_start" for command, _ in trace) == 2


def test_user_reclaim_after_matching_completion_does_not_abort_or_retoggle_radio(integrated):
    lease, system, journal, radios, helper, _, _ = integrated
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2])
    lease.scan([5180, 5955])
    system.props.update(Managed=True, State=30)
    radios.unmanaged = False
    before = len(radios.calls)
    assert lease.close(recording=True)
    assert system.props["Managed"] and not journal.rows and not helper.exclusive
    assert [change[-1] for change in system.changes] == [False]
    assert not any(command[-2:] == ["scan", "abort"] for command in radios.calls[before:])


def lost_handback_reply(system, count=1):
    """NetworkManager takes the radio back, but its reply misses the deadline."""
    applied, remaining = system.set_managed, [count]

    def set_managed(owner, path, value, bus_id):
        applied(owner, path, value, bus_id)
        if value and remaining[0]:
            remaining[0] -= 1
            raise autoconnect.Unavailable("NetworkManager control unavailable")

    system.set_managed = set_managed


def test_lost_handback_reply_is_confirmed_by_the_next_worker(integrated):
    lease, system, journal, radios, helper, trace, connect = integrated
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2])
    lease.scan([5180, 5955])
    lost_handback_reply(system)
    with pytest.raises(autoconnect.Unavailable):
        lease.close(recording=True)
    assert system.props["Managed"] and journal.rows and not helper.exclusive
    before, calls = len(trace), len(radios.calls)
    recovered = managed_scan.Lease(system, journal, connect=connect, sleep=lambda _: None)
    assert recovered.close(recording=True)
    assert not journal.rows and system.props["Managed"]
    # The helper refuses to reserve a managed radio, then confirms that it holds
    # no owner and no scan. Nothing changes on a radio that is no longer ours.
    assert [command for command, _ in trace[before:]] == ["hello", "exclusive_start", "exclusive_release"]
    assert not any(command[-1] in ("trigger", "abort", "up", "down") for command in radios.calls[calls:])
    fresh = managed_scan.Lease(system, journal, connect=connect, sleep=lambda _: None)
    assert fresh.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2]) == {"state": "ready"}
    assert "Harbor" in fresh.scan([5180, 5955])["text"]
    assert fresh.close(recording=True) and not journal.rows


@pytest.mark.parametrize("state", [30, 50, 100])
def test_record_left_by_an_earlier_version_clears_once_networkmanager_has_the_radio(integrated, state):
    lease, system, journal, radios, helper, trace, connect = integrated
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2])
    lease.scan([5180, 5955])
    lease.client.close()
    assert journal.rows[0]["scan_sent"] and not helper.exclusive
    system.props.update(Managed=True, State=state)
    radios.unmanaged = False
    calls = len(radios.calls)
    recovered = managed_scan.Lease(system, journal, connect=connect, sleep=lambda _: None)
    assert recovered.close(recording=True)
    assert not journal.rows and system.props["State"] == state
    assert not any(command[-1] in ("trigger", "abort", "up", "down") for command in radios.calls[calls:])


def test_managed_radio_with_an_unfinished_scan_keeps_its_record(integrated):
    lease, system, journal, radios, helper, _, connect = integrated
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2])
    radios.events.completed = OSError(errno.ETIMEDOUT, "completion lost")
    with pytest.raises(HelperError):
        lease.scan([5180, 5955])
    system.props.update(Managed=True, State=30)
    radios.unmanaged = False
    with pytest.raises(HelperError):
        lease.close(recording=True)
    recovered = managed_scan.Lease(system, journal, connect=connect, sleep=lambda _: None)
    with pytest.raises(HelperError):
        recovered.close(recording=True)
    assert journal.rows and helper.exclusive


def test_returned_radio_reserved_by_someone_else_is_not_taken_back(integrated):
    lease, system, journal, radios, helper, _, connect = integrated
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=system.ident[2])
    lease.scan([5180, 5955])
    lease.client.close()
    system.props.update(Managed=True, State=30)
    radios.unmanaged = False

    def release_then_reserved(*args):
        client, state, reason = connect(*args)
        request = client.request

        def observed(command, **fields):
            result = request(command, **fields)
            if command == "exclusive_release":
                system.props.update(Managed=False, State=10)
            return result
        client.request = observed
        return client, state, reason

    changes = len(system.changes)
    recovered = managed_scan.Lease(system, journal, connect=release_then_reserved, sleep=lambda _: None)
    assert recovered.recover()
    assert not journal.rows and system.props["Managed"] is False and len(system.changes) == changes
