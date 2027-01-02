"""Exercise reconnect admission from a real sysfs inventory through saved choices."""
from types import SimpleNamespace

import pytest

from quartermaster.radio import coordinated_scan, shared_scan
from quartermaster.system import hardware, radio_choices
from tests import test_shared_scan
from tests.test_radiod import PHY_INFO
from tests.test_shared_repeated_hotplug import cleanup

make = test_shared_scan.make


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    base = tmp_path / "net/wlan1"
    phy = base / "phy80211"
    phy.mkdir(parents=True)
    (phy / "name").write_text("phy1\n")
    (phy / "macaddress").write_text("00:c0:ca:00:00:01\n")
    device = base / "device"
    device.mkdir()
    (device / "idVendor").write_text("0e8d")
    (device / "idProduct").write_text("7961")
    monkeypatch.setattr(hardware.shutil, "which", lambda _: "iw")

    def discover(index, during=lambda: None, cfg=None):
        path = base / "ifindex"
        if index is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(str(index) + "\n")

        def info(args, **kwargs):
            during()
            return SimpleNamespace(returncode=0, stdout=PHY_INFO.format(phy=args[2], monitor=""))

        rows = hardware.wifi_adapters(base.parent, runner=info)
        return radio_choices.wifi_adapters(rows, cfg or {})[0]

    return base, discover


def test_discovered_replacement_renews_only_its_admission_and_fences_late_reply(make, inventory):
    _, discover = inventory
    identity = discover(4)["radio_id"]
    cfg = {"radio_assignments": {identity: {"mode": "5", "band_schema": 1}}}
    adapter = discover(4, cfg=cfg)
    assert type(adapter.get("ifindex")) is int and adapter["ifindex"] == 4
    test = make([adapter])
    test.settle()
    subject = test.subject
    old = test.sources()[0]
    prepared = old["scan_plan"].prepare(old, test.halt)
    record = shared_scan._Stall(shared_scan._incarnation(subject.members[identity].fingerprint),
                                attempts=shared_scan.STALL_RECOVERY_LIMIT, state="exhausted")
    subject.stalls[identity] = record
    proxy = old["scan_plan"].proxy
    proxy.recovery_ok = False
    old["scan_observer"](prepared, "aborted", .1)
    assert subject.physical_failures == {identity: 1}
    replacement = discover(9, cfg=cfg)
    assert replacement["radio_id"] == identity and replacement["scan_selection"] == ["5"]
    test.adapters = [replacement]
    assert test.sources()[0]["scan_plan"] is subject.paused
    assert identity not in subject.members
    proxy.recovery_ok = True
    cleanup(test)
    test.settle()
    new = subject.members[identity]
    assert new.plan.proxy.expected["expected_ifindex"] == 9
    assert new.plan.proxy is not proxy and not subject.physical_failures
    assert not subject.failure_attachments and not subject.quarantined
    assert subject.stalls[identity] is record and record.attempts == shared_scan.STALL_RECOVERY_LIMIT
    old["scan_observer"](prepared, "aborted", .1)
    old["scan_plan"].failed(prepared, RuntimeError("late failure"))
    assert subject.members[identity] is new and not subject.physical_failures


@pytest.mark.parametrize("index", [None, "", "junk", 0, -1, "+4", "1_2", "１２", 2147483648, "9" * 5000])
def test_invalid_index_is_unknown_and_preserves_persistent_identity(inventory, index):
    _, discover = inventory
    known = discover(4)
    row = discover(index)
    assert row.get("ifindex") is None and row["radio_id"] == known["radio_id"]
    assert shared_scan._attachment(shared_scan._fingerprint(row)) is None


def test_unreadable_index_does_not_hide_the_radio(inventory, monkeypatch):
    base, discover = inventory
    read = type(base).read_text

    def denied(path, **kwargs):
        if path == base / "ifindex":
            raise PermissionError()
        return read(path, **kwargs)

    monkeypatch.setattr(type(base), "read_text", denied)
    row = discover(4)
    assert row["interface"] == "wlan1" and row.get("ifindex") is None


@pytest.mark.parametrize("attr,value", [("ifindex", "9"), ("phy80211/name", "phy7")])
def test_changed_during_probe_never_confirms_a_mixed_attachment(inventory, attr, value):
    base, discover = inventory
    row = discover(4, during=lambda: (base / attr).write_text(value))
    assert row.get("ifindex") is None
    assert discover(9).get("ifindex") == 9


@pytest.mark.parametrize("initial,next_index", [(4, None), (None, 9), (4, 4)])
def test_uncertain_or_same_reading_cannot_skip_cooldown(make, inventory, initial, next_index):
    _, discover = inventory
    test = make([discover(initial)])
    # Independent helper inventory can still confirm the current kernel
    # index when the app's own discovery could not read it.
    def report(command, **kwargs):
        assert command == "adapters"
        return {"adapters": [dict(test.adapters[0], usb=True, connected=False,
                                  default_route=False, ifindex=test.adapters[0].get("ifindex", 4))]}
    test.request = report
    test.settle()
    source = test.sources()[0]
    plan = source["scan_plan"]
    source["scan_observer"](plan.prepare(source, test.halt), "aborted", .1)
    cleanup(test)
    test.adapters = [discover(next_index)]
    assert test.sources()[0]["scan_plan"] is test.subject.paused
    assert test.subject.physical_failures == {source["radio_id"]: 1}
    test.now += shared_scan.RETRY_SECONDS
    test.settle()
    assert test.subject.physical_failures == {source["radio_id"]: 1}


def test_name_reuse_does_not_consume_another_radios_record(make, inventory):
    base, discover = inventory
    test = make([discover(4)])
    test.settle()
    source = test.sources()[0]
    source["scan_observer"](source["scan_plan"].prepare(source, test.halt), "aborted", .1)
    cleanup(test)
    (base / "phy80211/macaddress").write_text("00:c0:ca:00:00:02")
    test.adapters = [discover(9)]
    test.settle()
    assert source["radio_id"] not in test.subject.members
    assert test.subject.physical_failures == {source["radio_id"]: 1}


def test_stable_discovery_keeps_topology_and_tuning_until_replug(make, inventory):
    _, discover = inventory
    adapter = discover(4)
    test = make([adapter], cfg={"radio_tuning": True})
    test.sources()
    subject = test.subject
    epoch = subject.topology_epoch
    assert subject.ease_tuning("wlan1")
    fingerprint = coordinated_scan.Coordinated._fingerprint
    test.adapters = [discover(4)]
    test.sources()
    assert fingerprint(adapter) == fingerprint(test.adapters[0])
    assert subject.topology_epoch == epoch and subject.tuning_eased
    test.adapters = [discover(9)]
    test.sources()
    assert fingerprint(adapter) != fingerprint(test.adapters[0])
    assert subject.topology_epoch > epoch and not subject.tuning_eased
