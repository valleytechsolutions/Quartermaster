"""A single reversible recovery on an owned USB lease, with a wholly synthetic OS."""

import json
from pathlib import Path
import subprocess
import threading

import pytest

from tests.test_exclusive_scans import Events
from tests.test_radiod import ask, radiod


class FakeOS(radiod.System):
    def __init__(self, root):
        self.route = str(root / "route")
        self.ipv6_route = str(root / "ipv6_route")
        Path(self.route).write_text("Iface Destination Gateway\nwlan0 00000000 01010101\n")
        Path(self.ipv6_route).write_text("")
        self.links = {"wlan%d" % n: {"phy": "phy%d" % n, "mac": "00:11:22:33:44:%02d" % n,
            "ifindex": n + 1, "up": False, "usb": n > 0, "type": "managed",
            "connected": n == 0, "unmanaged": n > 0} for n in range(3)}
        self.events = Events()
        self.calls, self.abort = [], []

    def wireless(self):
        return list(self.links)

    def phy(self, iface):
        return self.links[iface]["phy"]

    def usb(self, iface):
        return self.links[iface]["usb"]

    def scan_identity(self, iface):
        return {k: self.links[iface][k] for k in ("phy", "mac", "ifindex", "up")}

    def nm_unmanaged(self, iface):
        return self.links[iface]["unmanaged"]

    def dev_info(self, iface):
        return {"type": self.links[iface]["type"]}

    def phy_info(self, phy):
        return {"monitor": True, "freqs": {5180: {"dbm": 20, "no_ir": False}}}

    def regdom(self):
        return "US"

    def scan_events(self):
        return self.events

    def run(self, tool, *args, **kwargs):
        words = [tool, *args]
        self.calls.append(words)
        if words[:3] == ["ip", "link", "set"]:
            assert len(words) == 5 and words[3] == "wlan1" and words[4] in ("up", "down")
            self.links[words[3]]["up"] = words[4] == "up"
        elif tool == "iw" and args[0] == "dev":
            iface, verb = args[1], args[2:]
            if verb == ("link",):
                return 0, "Connected to 00:aa:bb:cc:dd:ee" if self.links[iface]["connected"] else "Not connected.", ""
            if verb == ("scan", "abort"):
                return self.abort.pop(0) if self.abort else (1, "", "No such file or directory (-2)")
            if verb == ("scan", "dump"):
                return 0, "new scan results", ""
        return 0, "", ""


@pytest.fixture
def owned(tmp_path, monkeypatch):
    system = FakeOS(tmp_path)
    helper = radiod.Helper(system, str(tmp_path / "helper.json"))
    session = helper.open_session(lambda _: None)
    monkeypatch.setattr(radiod, "RECOVERY_DOWN_SECONDS", 0)
    return system, helper, session


def start(owned, up=False):
    system, _, session = owned
    system.links["wlan1"]["up"] = up
    assert ask(session, cmd="exclusive_start", iface="wlan1", expected_phy="phy1",
               expected_ifindex=2) == {"ok": True, "settled": True}
    system.calls.clear()


def recover(session, **extra):
    return ask(session, cmd="exclusive_recover", iface="wlan1", **extra)


def writes(system):
    return [row for row in system.calls if row[:3] == ["ip", "link", "set"]]


def journal(helper):
    return json.loads(Path(helper.state_path).read_text())


def test_feature_strict_schema_and_same_session_lease_required(owned):
    system, helper, session = owned
    assert "exclusive_recovery_v1" in ask(session, cmd="hello")["features"]
    assert "exclusive_recover" in ask(session, cmd="hello")["caps"]
    assert not recover(session)["ok"]
    assert not ask(session, cmd="exclusive_recover")["ok"]
    for iface in (None, True, 1, [], {}, "wlan1; reboot", "../wlan1"):
        assert not ask(session, cmd="exclusive_recover", iface=iface)["ok"]
    start(owned)
    assert not recover(session, force=True)["ok"]
    other = helper.open_session(lambda _: None)
    assert not recover(other)["ok"]
    assert writes(system) == []


@pytest.mark.parametrize("original_up", [False, True])
def test_success_drains_discards_events_cycles_only_owned_link_and_restores_on_close(owned, original_up):
    system, helper, session = owned
    start(owned, original_up)
    session.exclusives["wlan1"]["settled"] = False
    system.abort.extend([(0, "", ""), (1, "", "No such file or directory (-2)")])
    run = system.run
    def durable(tool, *args, **kwargs):
        if tool == "ip":
            saved = journal(helper)[0]
            assert saved["up"] is original_up and saved["link_recovery"] == {"up": True}
            assert kwargs["timeout"] == radiod.RECOVERY_LINK_TIMEOUT
        return run(tool, *args, **kwargs)
    system.run = durable
    assert recover(session) == {"ok": True, "state": "recovered", "settled": True}
    system.run = run
    assert writes(system) == [["ip", "link", "set", "wlan1", "down"], ["ip", "link", "set", "wlan1", "up"]]
    assert system.calls.index(["iw", "dev", "wlan1", "scan", "abort"]) < system.calls.index(writes(system)[0])
    assert system.events.calls == ["discard", "discard"] and "link_recovery" not in journal(helper)[0]
    before = list(writes(system))
    assert not recover(session)["ok"] and writes(system) == before
    assert ask(session, cmd="exclusive_scan", iface="wlan1", freqs=[5180])["text"] == "new scan results"
    helper.close_session(session)
    assert system.links["wlan1"]["up"] is original_up and journal(helper) == [] and not helper.exclusive
    assert system.links["wlan0"]["connected"] and system.links["wlan2"]["up"] is False


def test_ordinary_lease_release_does_not_raise_manually_lowered_link(owned):
    system, helper, session = owned
    start(owned, up=True)
    system.links["wlan1"]["up"] = False
    helper.close_session(session)
    assert writes(system) == [] and journal(helper) == []


@pytest.mark.parametrize("case", ["managed", "connected", "route4", "route6", "routes_unknown",
                                  "internal", "ap", "phy", "mac", "ifindex"])
def test_changed_identity_or_unsafe_radio_never_receives_a_link_mutation(owned, case):
    system, helper, session = owned
    start(owned)
    changes = {"managed": ("unmanaged", False), "connected": ("connected", True),
               "internal": ("usb", False), "ap": ("type", "AP"), "phy": ("phy", "phy9"),
               "mac": ("mac", "00:11:22:33:44:99"), "ifindex": ("ifindex", 99)}
    if case in changes:
        field, value = changes[case]
        system.links["wlan1"][field] = value
    elif case == "route4":
        Path(system.route).write_text("Iface Destination Gateway\nwlan1 00000000 01010101\n")
    elif case == "route6":
        Path(system.ipv6_route).write_text("%s 00 %s 00 %s 0 0 0 0 wlan1\n" % ("0" * 32, "0" * 32, "0" * 32))
    else:
        Path(system.ipv6_route).unlink()
    assert not recover(session)["ok"] and writes(system) == []
    assert "link_recovery" not in journal(helper)[0]


@pytest.mark.parametrize("case", ["scan", "tune", "monitor", "mutation", "unfinished", "closing", "recovery", "tuned"])
def test_busy_or_closing_or_tuned_lease_refuses_recovery_without_mutation(owned, case):
    system, helper, session = owned
    start(owned)
    entry = session.exclusives["wlan1"]
    if case == "scan":
        helper.scanning.add("phy1")
    elif case == "tune":
        helper.tuning_busy.add("phy1")
    elif case == "monitor":
        session.monitors["qmmon1"] = {"phy": "phy1"}
    elif case == "mutation":
        entry["mutating"] = True
    elif case == "unfinished":
        entry["done"].clear()
    elif case == "closing":
        entry["closing"] = True
    elif case == "tuned":
        entry["tuning"] = {"power_save": "on"}
    else:
        helper.scan_recovery["phy1"] = {}
    assert not recover(session)["ok"] and writes(system) == []


@pytest.mark.parametrize("abort", [(1, "", "unsupported (-95)"), (1, "", "unknown failure")])
def test_scan_drain_failure_never_proceeds_to_down(owned, abort):
    system, _, session = owned
    start(owned)
    system.abort.append(abort)
    assert not recover(session)["ok"] and writes(system) == []
    before = list(system.calls)
    assert not recover(session)["ok"] and system.calls == before


@pytest.mark.parametrize("mode", ["missing", "unwritable"])
def test_durable_journal_is_required_before_first_link_mutation(owned, monkeypatch, mode):
    system, helper, session = owned
    start(owned)
    if mode == "missing":
        helper.state_path = None
    else:
        def unavailable(*args):
            raise OSError("journal unavailable")
        monkeypatch.setattr(radiod.os, "replace", unavailable)
    assert not recover(session)["ok"] and writes(system) == []


@pytest.mark.parametrize("state", ["down", "up"])
@pytest.mark.parametrize("failure", ["rejected", "lost_reply", "readback"])
def test_command_failure_restores_recovery_start_state_and_close_restores_lease_state(owned, state, failure):
    system, helper, session = owned
    start(owned)
    run, failed = system.run, []
    def fail(tool, *args, **kwargs):
        if not failed and [tool, *args] == ["ip", "link", "set", "wlan1", state]:
            failed.append(True)
            if failure == "rejected":
                return 1, "", "rejected"
            if failure == "readback":
                return 0, "", ""
            run(tool, *args, **kwargs)
            raise subprocess.TimeoutExpired("ip", 2)
        return run(tool, *args, **kwargs)
    system.run = fail
    assert not recover(session)["ok"]
    assert system.links["wlan1"]["up"] is True and session.exclusives["wlan1"]["closing"]
    assert journal(helper)[0]["link_recovery"] == {"up": True}
    helper.close_session(session)
    assert system.links["wlan1"]["up"] is False and journal(helper) == []


@pytest.mark.parametrize("changed", ["phy", "mac", "ifindex", "unmanaged", "connected", "usb", "type"])
def test_race_after_down_never_raises_replacement_or_reclaimed_link(owned, changed):
    system, helper, session = owned
    start(owned, up=True)
    run = system.run
    values = {"phy": "phy9", "mac": "00:11:22:33:44:99", "ifindex": 99,
              "unmanaged": False, "connected": True, "usb": False, "type": "AP"}
    def replaced(tool, *args, **kwargs):
        result = run(tool, *args, **kwargs)
        if [tool, *args] == ["ip", "link", "set", "wlan1", "down"]:
            system.links["wlan1"][changed] = values[changed]
        return result
    system.run = replaced
    assert not recover(session)["ok"]
    helper.close_session(session)
    restarted = radiod.Helper(system, helper.state_path)
    restarted.recover()
    assert writes(system) == [["ip", "link", "set", "wlan1", "down"]]
    assert restarted.scan_recovery and journal(helper)[0]["link_recovery"] == {"up": True}


def test_concurrent_recovery_scan_and_close_serialize_while_other_usb_keeps_working(owned, monkeypatch):
    system, helper, session = owned
    start(owned, up=True)
    entered, proceed = threading.Event(), threading.Event()
    run = system.run
    def paused(tool, *args, **kwargs):
        result = run(tool, *args, **kwargs)
        if [tool, *args] == ["ip", "link", "set", "wlan1", "down"]:
            entered.set()
            assert proceed.wait(5)
        return result
    system.run = paused
    monkeypatch.setattr(radiod, "RECOVERY_DOWN_SECONDS", 1)
    result = []
    recovering = threading.Thread(target=lambda: result.append(recover(session)))
    closing = threading.Thread(target=lambda: helper.close_session(session))
    recovering.start()
    try:
        assert entered.wait(2)
        assert not recover(session)["ok"]
        assert not ask(session, cmd="exclusive_scan", iface="wlan1", freqs=[5180])["ok"]
        other = helper.open_session(lambda _: None)
        assert ask(other, cmd="scan", iface="wlan2")["ok"]
        assert not ask(other, cmd="monitor_start", iface="wlan1")["ok"]
        closing.start()
        assert session.stopping.wait(2)
    finally:
        proceed.set()
        recovering.join(3)
        if closing.ident is not None:
            closing.join(3)
    assert not recovering.is_alive() and not closing.is_alive()
    assert not result[0]["ok"] and session.closed
    assert system.links["wlan1"]["up"] is True and journal(helper) == []
    assert system.events.closed and not helper.exclusive


@pytest.mark.parametrize("original_up", [False, True])
def test_restart_after_interrupted_down_restores_lease_state_without_redraining(owned, original_up):
    system, helper, session = owned
    start(owned, original_up)
    run = system.run
    def interrupted(tool, *args, **kwargs):
        if [tool, *args] == ["ip", "link", "set", "wlan1", "up"]:
            raise KeyboardInterrupt("simulated termination before link-up")
        return run(tool, *args, **kwargs)
    system.run = interrupted
    with pytest.raises(KeyboardInterrupt):
        recover(session)
    assert system.links["wlan1"]["up"] is False
    assert journal(helper)[0]["up"] is original_up and journal(helper)[0]["link_recovery"] == {"up": True}
    system.run = run
    system.calls.clear()
    system.abort.append((1, "", "driver is down (-100)"))
    restarted = radiod.Helper(system, helper.state_path)
    restarted.recover()
    assert system.links["wlan1"]["up"] is original_up
    assert not any(row[-2:] == ["scan", "abort"] for row in system.calls)
    assert journal(helper) == [] and not restarted.scan_recovery


@pytest.mark.parametrize("marker", [None, {}, {"up": 1}, {"up": False, "force": True}])
def test_malformed_recovery_marker_is_retained_without_mutation(owned, marker):
    system, helper, _ = owned
    start(owned)
    rows = journal(helper)
    rows[0]["link_recovery"] = marker
    Path(helper.state_path).write_text(json.dumps(rows))
    restarted = radiod.Helper(system, helper.state_path)
    restarted.recover()
    assert writes(system) == [] and restarted.scan_recovery
    assert journal(helper)[0]["link_recovery"] == marker


@pytest.mark.parametrize("stage", ["before", "after"])
def test_event_stream_failure_cannot_report_success_or_send_stale_scan_results(owned, stage):
    system, helper, session = owned
    start(owned)
    discard, calls = system.events.discard, []
    def failed():
        calls.append(True)
        if len(calls) == (1 if stage == "before" else 2):
            raise OSError("event queue overflow")
        discard()
    system.events.discard = failed
    assert not recover(session)["ok"]
    if stage == "before":
        assert writes(system) == []
    else:
        assert session.exclusives["wlan1"]["closing"] and journal(helper)[0]["link_recovery"]
    helper.close_session(session)
    assert not system.links["wlan1"]["up"] and journal(helper) == []


def test_failed_final_journal_write_retains_obligation_after_link_restoration(owned, monkeypatch):
    system, helper, session = owned
    start(owned)
    replace, calls = radiod.os.replace, []
    def unavailable(*args):
        calls.append(True)
        if len(calls) > 1:
            raise OSError("journal unavailable after mutation")
        return replace(*args)
    monkeypatch.setattr(radiod.os, "replace", unavailable)
    assert not recover(session)["ok"]
    assert journal(helper)[0]["link_recovery"] == {"up": True}
    assert session.exclusives["wlan1"]["closing"] and system.links["wlan1"]["up"]
    monkeypatch.setattr(radiod.os, "replace", replace)
    helper.close_session(session)
    assert journal(helper) == [] and not system.links["wlan1"]["up"]


def test_failed_recovery_restores_exact_current_down_before_closing_original_up_lease(owned):
    system, helper, session = owned
    start(owned, up=True)
    system.links["wlan1"]["up"] = False
    run, failed = system.run, []
    def lost(tool, *args, **kwargs):
        result = run(tool, *args, **kwargs)
        if not failed and [tool, *args] == ["ip", "link", "set", "wlan1", "up"]:
            failed.append(True)
            raise subprocess.TimeoutExpired("ip", 2)
        return result
    system.run = lost
    assert not recover(session)["ok"] and not system.links["wlan1"]["up"]
    assert journal(helper)[0]["link_recovery"] == {"up": False} and journal(helper)[0]["up"] is True
    helper.close_session(session)
    assert system.links["wlan1"]["up"] and journal(helper) == []
