"""Only confirmed, identical persistence in one live lease can be reused."""
import copy
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import Mock

import pytest

from quartermaster.radio import managed_scan as ms
from quartermaster.radio import autoconnect as ac
from quartermaster.radio.helper_client import HelperError
from tests.test_managed_scan import Helper, System, setup


def opened():
    result = setup()
    result[0].open("wlan1", expected_phy="phy1", expected_ifindex=7)
    return result


def scans(helper):
    return [args for command, args in helper.calls if command == "exclusive_scan"]


def test_repeated_sweeps_write_one_scan_marker_and_preserve_every_guard():
    lease, system, journal, helper, _ = opened()
    system.identity = Mock(wraps=system.identity)
    system.properties = Mock(wraps=system.properties)
    system.routed = Mock(wraps=system.routed)
    for index in range(100):
        lease.scan([[2412], [5180], [5955]][index % 3])
    assert len(scans(helper)) == 100
    assert len(journal.writes) == 3
    assert [row[0]["scan_sent"] for row in journal.writes] == [False, False, True]
    assert system.identity.call_count >= 200
    assert system.properties.call_count == system.routed.call_count == 100
    assert "session_live" not in journal.rows[0]
    assert lease.close() and journal.writes[-1] == [] and len(journal.writes) == 4


def test_mutable_scan_sent_flag_is_never_proof_of_a_successful_write():
    lease, _, journal, helper, _ = opened()
    lease.row["scan_sent"] = True
    assert journal.rows[0]["scan_sent"] is False
    lease.scan([5180])
    assert len(journal.writes) == 3 and len(scans(helper)) == 1
    assert journal.rows[0]["scan_sent"] is True


@pytest.mark.parametrize("committed", [False, True])
def test_first_marker_failure_before_or_after_commit_never_sends_and_retries(committed):
    lease, _, journal, helper, _ = opened()
    write = journal.write
    def uncertain(rows):
        if committed:
            write(rows)
        raise OSError("journal acknowledgement lost")
    journal.write = uncertain
    with pytest.raises(OSError):
        lease.scan([5180])
    assert not scans(helper) and lease.row["scan_sent"] is False
    journal.write = write
    before = len(journal.writes)
    lease.scan([5180])
    assert len(journal.writes) == before + 1 and len(scans(helper)) == 1


def test_changed_state_is_written_and_failed_change_invalidates_previous_snapshot():
    lease, _, journal, helper, _ = opened()
    lease.row["future_state"] = {"generation": 1}
    lease.scan([5180])
    lease.row["future_state"]["generation"] = 2
    lease.scan([5955])
    assert journal.rows[0]["future_state"] == {"generation": 2} and len(journal.writes) == 4
    lease.row["future_state"]["generation"] = 3
    journal.fail = True
    before = len(scans(helper))
    with pytest.raises(OSError):
        lease.scan([2412])
    assert len(scans(helper)) == before
    lease.row["future_state"]["generation"] = 2
    journal.fail = False
    lease.scan([2412])
    assert len(journal.writes) == 5


def test_identity_list_mutation_cannot_modify_the_snapshot_by_alias():
    lease, system, journal, _, _ = opened()
    lease.scan([5180])
    lease.row["identity"][1] += 1
    system.ident[1] += 1
    assert journal.rows[0]["identity"][1] == 100
    lease.scan([5180])
    assert len(journal.writes) == 4 and journal.rows[0]["identity"][1] == 101


@pytest.mark.parametrize("change", ["client", "live"])
def test_cache_is_scoped_to_the_exact_live_helper_session(change):
    lease, _, journal, helper, order = opened()
    lease.scan([5180])
    if change == "client":
        lease.client = Helper(journal, order)
    else:
        lease.row.pop("session_live")
    lease.scan([5180])
    assert len(journal.writes) == 4
    assert len(scans(helper)) == (1 if change == "client" else 2)


def test_lost_helper_reply_and_failed_drain_keep_replay_obligation():
    lease, system, journal, helper, order = opened()
    helper.fail["exclusive_scan"] = HelperError("reply lost")
    with pytest.raises(HelperError):
        lease.scan([5180])
    assert journal.rows[0]["scan_sent"] is True and len(journal.writes) == 3
    helper.fail["exclusive_release"] = HelperError("pending scan")
    with pytest.raises(HelperError):
        lease.close()
    assert not system.props["Managed"] and journal.rows[0]["scan_sent"] is True
    assert "session_live" not in lease.row
    replacement = ms.Lease(system, journal, connect=lambda: (helper, "", ""))
    helper.fail.clear()
    assert replacement.close()
    assert order[-4:] == ["exclusive_start", "exclusive_release", "managed:True", "helper-close"]
    assert not journal.rows


def test_restart_replay_never_seeds_the_next_live_lease_cache():
    lease, system, journal, helper, order = opened()
    for _ in range(5):
        lease.scan([5180])
    restarted = ms.Lease(system, journal, connect=lambda: (helper, "", ""))
    assert restarted.open("wlan1", expected_phy="phy1", expected_ifindex=7) == {"state": "ready"}
    before = len(journal.writes)
    restarted.scan([5180])
    restarted.scan([5955])
    assert len(journal.writes) == before + 1
    assert "exclusive_release" in order and order.count("managed:False") == 2


def test_same_object_close_and_reopen_requires_first_scan_persistence_again():
    lease, _, journal, _, _ = opened()
    lease.scan([5180])
    assert lease.close()
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    before = len(journal.writes)
    lease.scan([5180])
    lease.scan([5180])
    assert len(journal.writes) == before + 1


@pytest.mark.parametrize("change", ["identity", "managed", "active", "route"])
def test_persisted_marker_never_bypasses_per_scan_ownership_guards(change):
    lease, system, journal, helper, _ = opened()
    lease.scan([5180])
    if change == "identity":
        system.ident[2] += 1
    elif change == "managed":
        system.props["Managed"] = True
    elif change == "active":
        system.props["ActiveConnection"] = "/connection/7"
    else:
        system.route = True
    with pytest.raises((ms.Declined, ms.Pending)):
        lease.scan([5180])
    assert len(scans(helper)) == 1 and len(journal.writes) == 3


def test_cached_scans_still_require_autoconnect_guard_before_recording_restore():
    lease, system, journal, _, _ = opened()
    lease.scan([5180])
    lease.scan([5180])
    system.props["Autoconnect"] = True
    with pytest.raises(ms.Pending, match="connection protection"):
        lease.close(recording=True)
    assert not system.props["Managed"] and journal.rows[0]["scan_sent"]
    assert lease.close(recording=False) and system.props["Managed"] and not journal.rows


def test_link_recovery_keeps_the_existing_scan_undo_obligation():
    lease, _, journal, helper, _ = opened()
    helper.features = {ms.FEATURE, ms.RECOVERY_FEATURE}
    request = helper.request
    def recovered(command, **args):
        if command == "exclusive_recover":
            request(command, **args)
            return {"state": "recovered", "settled": True}
        return request(command, **args)
    helper.request = recovered
    lease.scan([5180])
    assert lease.recover_link() == {"state": "recovered", "settled": True}
    lease.scan([5955])
    assert len(journal.writes) == 3 and journal.rows[0]["scan_sent"] is True


def test_failed_journal_clear_does_not_leave_a_live_skip_authorization():
    lease, _, journal, _, _ = opened()
    lease.scan([5180])
    durable = copy.deepcopy(journal.rows)
    journal.fail = True
    with pytest.raises(OSError):
        lease.close()
    assert journal.rows == durable and lease.client is None and "session_live" not in lease.row
    assert lease._durable_scan is None


class DiskJournal:
    """Real locked/fsynced journal with a fake radio's in-memory assertions."""
    def __init__(self, directory):
        self.disk = ac.Journal(directory)
        self.rows = copy.deepcopy(self.disk.read())
        self.writes = 0

    def read(self):
        return self.disk.read()

    def write(self, rows):
        self.disk.write(rows)
        self.rows = copy.deepcopy(rows)
        self.writes += 1

    def close(self):
        self.disk.close()


def disk_lease(directory):
    journal = DiskJournal(directory)
    order = []
    system, helper = System(journal, order), Helper(journal, order)
    lease = ms.Lease(system, journal, connect=lambda: (helper, "", ""), sleep=lambda _: None)
    lease.open("wlan1", expected_phy="phy1", expected_ifindex=7)
    return lease, system, journal, helper


@pytest.mark.skipif(os.name != "posix", reason="Real POSIX locked journal")
@pytest.mark.parametrize("point", ["fsync", "replace", "after-replace"])
def test_real_journal_failure_does_not_authorize_scan_or_skip_retry(tmp_path, monkeypatch, point):
    lease, _, journal, helper = disk_lease(tmp_path / "state")
    original = ac.os.fsync if point == "fsync" else ac.os.replace
    def fault(*args):
        if point == "after-replace":
            original(*args)
        raise OSError("journal operation failed")
    try:
        with monkeypatch.context() as patch:
            patch.setattr(ac.os, "fsync" if point == "fsync" else "replace", fault)
            with pytest.raises(OSError):
                lease.scan([5180])
        assert not scans(helper)
        assert journal.disk.read()[0]["scan_sent"] is (point == "after-replace")
        before = journal.writes
        lease.scan([5180])
        lease.scan([5955])
        assert journal.writes == before + 1 and len(scans(helper)) == 2
        assert lease.close() and journal.disk.read() == []
    finally:
        journal.close()


def benchmark(scans_per_run=1000):
    """Real temporary-file journal cost, fake OS/helper; no RF/drive-speed claim."""
    results = []
    with tempfile.TemporaryDirectory(prefix="qm-journal-bench-") as directory:
        for mode in ("write-every-scan", "reuse-live-marker"):
            lease, _, journal, helper = disk_lease(Path(directory) / mode)
            before = journal.writes
            began = time.perf_counter()
            try:
                for _ in range(scans_per_run):
                    if mode == "write-every-scan":
                        lease._durable_scan = None  # Control: force the same durable writer every sweep.
                    lease.scan([2412, 5180, 5955])
                elapsed = time.perf_counter() - began
                assert len(scans(helper)) == scans_per_run
                results.append({"mode": mode, "scans": scans_per_run, "journal_writes": journal.writes - before,
                                "seconds": round(elapsed, 6)})
                assert lease.close() and journal.disk.read() == []
            finally:
                journal.close()
    return {"scope": "temporary journal on this Linux VM; fake radio and NetworkManager", "results": results}
