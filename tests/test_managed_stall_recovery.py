"""Recovery uses the live owner and never implies a successful scan."""
import socket
import threading

import pytest

from quartermaster.radio import managed_scan as ms
from quartermaster.radio.helper_client import HelperError
from tests.test_managed_scan import setup


def opened():
    lease, system, journal, helper, order = setup()
    helper.features = {ms.FEATURE, ms.RECOVERY_FEATURE}
    original = helper.request

    def reply(command, **args):
        result = original(command, **args)
        return {"state": "recovered", "settled": True} if command == "exclusive_recover" else result

    helper.request = reply
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    return lease, system, journal, helper, order


def test_recovery_reuses_owner_without_editing_saved_or_nm_settings():
    lease, system, journal, helper, order = opened()
    before = list(system.changes), list(journal.writes)
    assert lease.recover_link() == {"state": "recovered", "settled": True}
    assert (system.changes, journal.writes) == before
    assert order[-1] == "exclusive_recover" and helper.calls[-1][1]["iface"] == "wlan1"
    assert lease.row["scan_sent"] is False
    assert lease.close() and system.props["Managed"] and not journal.rows


def test_old_helper_does_not_receive_unknown_mutation():
    lease, _, _, helper, _ = opened()
    helper.features = {ms.FEATURE}
    assert lease.recover_link() == {"state": "unsupported"}
    assert [cmd for cmd, _ in helper.calls] == ["exclusive_start"]


@pytest.mark.parametrize("change", ["lease", "live", "identity", "phy", "managed", "state", "active", "route"])
def test_refuse_unsafe_or_replaced_owner_before_helper_call(change):
    lease, system, _, helper, _ = opened()
    if change == "lease":
        lease.row = None
    elif change == "live":
        lease.row.pop("session_live")
    elif change == "identity":
        system.ident[2] += 1
    elif change == "phy":
        system.phy_name = "phy2"
    elif change == "managed":
        system.props["Managed"] = True
    elif change == "state":
        system.props["State"] = 30
    elif change == "active":
        system.props["ActiveConnection"] = "/active"
    else:
        system.route = True
    with pytest.raises(ms.Pending):
        lease.recover_link()
    assert [cmd for cmd, _ in helper.calls] == ["exclusive_start"]


@pytest.mark.parametrize("result", [None, {}, {"state": "recovered"}, {"state": "recovered", "settled": 1},
                                    {"state": "ready", "settled": True}])
def test_incomplete_reply_never_claims_recovery(result):
    lease, _, _, helper, _ = opened()
    helper.request = lambda *args, **kwargs: result
    with pytest.raises(ValueError, match="confirmation"):
        lease.recover_link()


def session(lease):
    parent, child = socket.socketpair()
    parent.settimeout(2)
    worker = threading.Thread(target=ms.serve, args=(child, lease), daemon=True)
    proxy = ms.Proxy("wlan1", expected_phy="phy1", expected_ifindex=7, journal_key="a" * 32)
    proxy.sock, proxy.state = parent, "ready"
    worker.start()
    return proxy, child, worker


def test_worker_proxy_preserves_tuning_intent_and_requires_later_scan():
    lease, system, journal, helper, _ = opened()
    proxy, child, worker = session(lease)
    try:
        proxy.tuning_desired, proxy.tuning_applied = True, True
        proxy.tuning_status = {"state": "applied"}
        assert proxy.recover_link() == {"state": "recovered", "settled": True}
        assert proxy.tuning_desired is True and proxy.tuning_applied is None and proxy.tuning_status == {}
        assert proxy.state == "ready" and not lease.row["scan_sent"]
        assert proxy.request("scan", iface="wlan1", freqs=[2412, 5180, 5955])["text"] == "BSS test"
        assert lease.row["scan_sent"] is True
        assert proxy.close()
        worker.join(2)
        assert not worker.is_alive() and system.props["Managed"] and not journal.rows
    finally:
        proxy._disconnect()
        child.close()


@pytest.mark.parametrize("cleanup_ok", [True, False])
def test_actual_abort_survives_worker_cleanup_as_scan_category(cleanup_ok):
    lease, system, journal, helper, _ = opened()
    helper.fail["exclusive_scan"] = HelperError("exclusive scan was aborted")
    if not cleanup_ok:
        helper.fail["exclusive_release"] = HelperError("cleanup pending")
    proxy, child, worker = session(lease)
    try:
        with pytest.raises(HelperError, match="scan; aborted"):
            proxy.request("scan", iface="wlan1", freqs=[5180])
        assert proxy.last_failure == {"phase": "scan", "category": "aborted"}
        assert proxy.state == ("fallback" if cleanup_ok else "pending")
        assert system.props["Managed"] is cleanup_ok
        assert bool(journal.rows) is not cleanup_ok
    finally:
        proxy._disconnect()
        worker.join(2)
        child.close()


def test_failed_recovery_cleans_up_and_keeps_recovery_phase():
    lease, system, journal, helper, _ = opened()
    helper.fail["exclusive_recover"] = HelperError("private command timed out")
    proxy, child, worker = session(lease)
    try:
        with pytest.raises(HelperError):
            proxy.recover_link()
        assert proxy.last_failure == {"phase": "recovery", "category": "timeout"}
        assert proxy.state == "fallback" and system.props["Managed"] and not journal.rows
        assert [cmd for cmd, _ in helper.calls].count("exclusive_recover") == 1
        with pytest.raises(ms.Pending):
            proxy.recover_link()
    finally:
        proxy._disconnect()
        worker.join(2)
        child.close()


def test_worker_rejects_extra_arguments_without_mutation():
    lease, _, _, helper, _ = opened()
    proxy, child, worker = session(lease)
    try:
        with pytest.raises(ms.Declined):
            proxy._call({"cmd": "recover_link", "iface": "wlan0"})
        assert proxy.last_failure == {"phase": "request", "category": "invalid"}
        assert all(cmd != "exclusive_recover" for cmd, _ in helper.calls)
    finally:
        proxy._disconnect()
        worker.join(2)
        child.close()
