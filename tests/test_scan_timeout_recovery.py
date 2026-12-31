"""Bounded recovery of accepted scans, without repeating their RF requests."""

import errno
import subprocess

import pytest

from tests.test_exclusive_scans import OwnedRadios, start
from tests.test_radiod import ask, radiod


@pytest.fixture
def owned(tmp_path):
    radios = OwnedRadios(tmp_path)
    helper = radiod.Helper(radios.system(), str(tmp_path / "helper-state.json"))
    return radios, helper, helper.open_session(lambda _: None)


@pytest.mark.parametrize("terminal", [True, False, OSError(errno.ETIMEDOUT, "no terminal")])
def test_timed_out_trigger_is_never_repeated_and_needs_real_completion(owned, terminal):
    radios, helper, sess = owned
    start(owned)
    original = helper.system.run
    triggers = []

    def delayed(tool, *args, **kwargs):
        if args[:4] == ("dev", "wlan1", "scan", "trigger"):
            triggers.append(args)
            raise subprocess.TimeoutExpired([tool, *args], kwargs["timeout"])
        return original(tool, *args, **kwargs)

    helper.system.run = delayed
    radios.events.completed = terminal
    result = ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=[5180])
    assert len(triggers) == 1
    dumps = [row for row in radios.calls if row[-2:] == ["scan", "dump"]]
    if terminal is True:
        assert result["ok"] and "Harbor" in result["text"] and len(dumps) == 1
        assert sess.exclusives["wlan1"]["settled"]
    else:
        assert not result["ok"] and not dumps
        assert sess.exclusives["wlan1"]["settled"] is (terminal is False)
        assert result["error"] == ("exclusive scan was aborted" if terminal is False else
                                   "exclusive scan trigger timed out")


@pytest.mark.parametrize("failures", [1, 2])
def test_completed_scan_retries_only_read_only_dump_once(owned, failures):
    radios, helper, sess = owned
    start(owned)
    original = helper.system.run
    dumps = []

    def delayed(tool, *args, **kwargs):
        if args == ("dev", "wlan1", "scan", "dump"):
            dumps.append(kwargs["timeout"])
            if len(dumps) <= failures:
                raise subprocess.TimeoutExpired([tool, *args], kwargs["timeout"])
        return original(tool, *args, **kwargs)

    helper.system.run = delayed
    result = ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=[5180])
    assert len(dumps) == 2
    assert sum("trigger" in row for row in radios.calls) == 1
    assert sess.exclusives["wlan1"]["settled"]
    if failures == 1:
        assert result["ok"] and "Harbor" in result["text"]
    else:
        assert not result["ok"] and result["error"] == "exclusive scan results timed out"


def test_result_retry_does_not_reset_original_maximum_budget(owned, monkeypatch):
    _, helper, sess = owned
    start(owned)
    now = [0.0]
    monkeypatch.setattr(radiod.time, "monotonic", lambda: now[0])
    original = helper.system.run
    dumps = []

    def waited(*_):
        now[0] = 19.0
        return True

    owned[0].events.wait = waited

    def delayed(tool, *args, **kwargs):
        if args == ("dev", "wlan1", "scan", "dump"):
            dumps.append(kwargs["timeout"])
            now[0] += kwargs["timeout"]
            raise subprocess.TimeoutExpired([tool, *args], kwargs["timeout"])
        return original(tool, *args, **kwargs)

    helper.system.run = delayed
    result = ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=[5180])
    assert not result["ok"] and result["error"] == "exclusive scan results timed out"
    assert dumps == [3.0, 1.0] and now[0] == radiod.SCAN_TIMEOUT + 3


def test_late_completion_keeps_original_result_allowance(owned, monkeypatch):
    radios, helper, sess = owned
    start(owned)
    now = [0.0]
    monkeypatch.setattr(radiod.time, "monotonic", lambda: now[0])
    original = helper.system.run

    def waited(*_):
        now[0] = 19.5
        return True

    radios.events.wait = waited

    def delayed(tool, *args, **kwargs):
        if args == ("dev", "wlan1", "scan", "dump"):
            now[0] += 1.0
        return original(tool, *args, **kwargs)

    helper.system.run = delayed
    result = ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=[5180])
    assert result["ok"] and "Harbor" in result["text"] and now[0] == 20.5


@pytest.mark.parametrize("change", ["stopping", "identity"])
def test_completion_cannot_return_results_after_stop_or_interface_reuse(owned, change):
    radios, _, sess = owned
    start(owned)

    def completed(*_):
        if change == "stopping":
            sess.stopping.set()
        else:
            (radios.net / "wlan1" / "ifindex").write_text("77")
        return True

    radios.events.wait = completed
    result = ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=[5180])
    assert not result["ok"]
    assert not any(row[-2:] == ["scan", "dump"] for row in radios.calls)


def test_dump_retry_refuses_replacement_interface(owned):
    radios, helper, sess = owned
    start(owned)
    original = helper.system.run
    dumps = []

    def replaced(tool, *args, **kwargs):
        if args == ("dev", "wlan1", "scan", "dump"):
            dumps.append(args)
            (radios.net / "wlan1" / "ifindex").write_text("77")
            raise subprocess.TimeoutExpired([tool, *args], kwargs["timeout"])
        return original(tool, *args, **kwargs)

    helper.system.run = replaced
    result = ask(sess, cmd="exclusive_scan", iface="wlan1", freqs=[5180])
    assert not result["ok"] and "identity changed" in result["error"] and len(dumps) == 1
