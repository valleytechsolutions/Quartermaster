"""An old USB reply cannot qualify the attachment that replaced its radio."""

from copy import deepcopy
import socket
import threading
from types import SimpleNamespace

import pytest

from quartermaster.radio import managed_scan as ms
from quartermaster.radio.helper_client import HelperError
from tests.test_managed_scan import setup


def replace(system, change):
    if change == "removed":
        system.exists = False
    elif change == "index":
        system.ident[2] += 1
    elif change == "attachment":
        system.ident[1] += 1
    elif change == "path":
        system.ident[0] = "/sys/devices/usb2/2-1"
    else:
        system.phy_name = "phy2"


def command(lease, operation):
    if operation == "open":
        return lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    if operation == "scan":
        return lease.scan([2412, 5180, 5955])
    if operation == "tune":
        return lease.tune(True)
    return lease.recover_link()


@pytest.mark.parametrize("operation", ["open", "scan", "tune", "recover"])
@pytest.mark.parametrize("change", ["removed", "index", "attachment", "path", "phy"])
def test_success_after_removal_or_replacement_is_rejected(operation, change):
    lease, system, journal, helper, _ = setup()
    helper.features = {ms.FEATURE, ms.TUNING_FEATURE, ms.RECOVERY_FEATURE}
    if operation != "open":
        lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    request = helper.request

    def reply(name, **args):
        result = request(name, **args)
        replace(system, change)
        if name == "exclusive_recover":
            result = {"state": "recovered", "settled": True}
        return result

    helper.request = reply
    with pytest.raises(ms.Pending, match="adapter identity changed"):
        command(lease, operation)
    assert [value for _, _, value in system.changes] == [False]
    assert journal.rows, "a late reply never erases the durable cleanup obligation"
    assert journal.rows[0]["identity"] == ["/sys/devices/usb1/1-1", 100, 7]
    if operation == "open":
        assert "session_live" not in lease.row


def test_worker_rejects_stale_result_cleans_old_lease_and_allows_fresh_rejoin():
    lease, system, journal, helper, _ = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    request = helper.request
    replaced = False

    def reply(name, **args):
        nonlocal replaced
        result = request(name, **args)
        if name == "exclusive_scan" and not replaced:
            replaced = True
            replace(system, "index")
            system.phy_name = "phy2"
            # The re-enumerated radio belongs to NetworkManager, never to the
            # old worker merely because it reused the interface name.
            system.props.update(Managed=True, State=30)
            return {"text": "BSS stale result", "settled": True}
        return result

    helper.request = reply
    parent, child = socket.socketpair()
    parent.settimeout(2)
    proxy = ms.Proxy("wlan1", expected_phy="phy1", expected_ifindex=7, journal_key="b" * 32)
    proxy.sock, proxy.state = parent, "ready"

    def serve():
        try:
            ms.serve(child, lease)
        finally:
            child.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        with pytest.raises(HelperError, match="scan; identity"):
            proxy.request("scan", iface="wlan1", freqs=[2412, 5180, 5955])
        thread.join(2)
        assert not thread.is_alive()
        assert proxy.state == "fallback"
        assert proxy.last_failure == {"phase": "scan", "category": "identity"}
        assert not journal.rows
        assert system.props["Managed"] and [value for _, _, value in system.changes] == [False]

        # Rejoin is a separate lease with the new discovery identity. Its first
        # scan persists a fresh obligation and returns only its own result.
        renewed = ms.Lease(system, journal, connect=lambda: (helper, "", ""), sleep=lambda _: None)
        assert renewed.open("wlan1", expected_phy="phy2", expected_ifindex=8) == {"state": "ready"}
        assert journal.rows[0]["identity"][2] == 8 and journal.rows[0]["scan_sent"] is False
        assert renewed.scan([2412, 5180, 5955])["text"] == "BSS test"
        assert journal.rows[0]["scan_sent"] is True
        assert renewed.close(recording=True) and not journal.rows and system.props["Managed"]
    finally:
        proxy._disconnect()
        thread.join(2)


def test_identity_guard_does_not_add_nm_queries_or_journal_writes_per_sweep():
    lease, system, journal, helper, _ = setup()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    properties = system.properties
    queries = []

    def read(owner, path):
        queries.append((owner, path))
        return properties(owner, path)

    system.properties = read
    before = deepcopy(system.props), list(system.changes)
    for _ in range(25):
        assert lease.scan([2412, 5180, 5955])["text"] == "BSS test"
    assert len(queries) == 25, "only the existing pre-scan NetworkManager check"
    assert len(journal.writes) == 3, "the existing durable first-scan optimization remains"
    assert (system.props, system.changes) == before
    assert lease.close(recording=True)


@pytest.mark.parametrize("failure, expected", ((ms.ac.Unavailable("no answer"), 2.0), (ms.Declined("busy"), 5.0)))
def test_a_silent_system_gets_one_short_last_try(failure, expected):
    waits = []

    class Lease:
        system, phase = SimpleNamespace(timeout=ms.NM_TIMEOUT), "scan"

        def scan(self, freqs):
            raise failure

        def close(self, recording=False):
            waits.append(self.system.timeout)

    parent, child = socket.socketpair()
    with parent, child:
        ms._send(parent, {"cmd": "scan", "freqs": [2412]})
        ms.serve(child, Lease())
    assert waits == [expected] * 2
