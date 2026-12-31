"""A node run owns its startup, callbacks and pairing replies until it closes."""

import threading
import time

import pytest

from quartermaster.nodes import biscuit, jcmk
from quartermaster.radio import helper_client

ADAPTER = {"interface": "wlan1", "usb": True, "monitor": True, "connected": False,
           "default_route": False, "driver": "mt7921u", "freqs": [2437, 5180, 5955, 5975]}


def wait_for(check):
    end = time.monotonic() + 3
    while time.monotonic() < end:
        if check():
            return
        time.sleep(.005)
    assert check()


class Client:
    def __init__(self, mode, block="", early=None, answers=True):
        self.mode, self.block, self.early, self.answers = mode, block, early, answers
        self.closed = threading.Event()
        self.entered, self.release = threading.Event(), threading.Event()
        self.biscuit = None
        self.calls = []

    def request(self, cmd, **args):
        self.calls.append(cmd)
        if cmd == self.block:
            self.entered.set()
            assert self.release.wait(5), "test did not release the pending helper reply"
        if cmd == "adapters":
            return {"adapters": [dict(ADAPTER)]}
        if cmd == "monitor_start":
            return {"vif": "qmmon0"}
        if cmd == self.mode + "_node":
            if self.early is not None:
                self.biscuit(self.early)
            return {"channels": 2, **({"answers": self.answers} if self.answers is not None else {})}
        if cmd == "jcmk_pair":
            return {}
        raise AssertionError(cmd)

    def close(self):
        self.closed.set()


@pytest.fixture(params=["biscuit", "jcmk"])
def mode(request):
    return request.param


@pytest.fixture(params=[("cardputer", False), ("waveshare-128", True), ("waveshare-240", True)],
                ids=lambda value: value[0])
def profile(request):
    return request.param


def link_for(mode, profile, connect):
    if mode == "biscuit":
        return biscuit.BiscuitLink(device="pi" if profile[1] else "cardputer", diy=profile[1], connect=connect)
    return jcmk.JcmkLink(diy=profile[1], connect=connect)


@pytest.mark.parametrize("boundary", ["connect", "adapters", "monitor_start", "node"])
def test_stop_at_a_startup_boundary_never_starts_the_next_step(mode, profile, boundary):
    command = mode + "_node"
    client = Client(mode, command if boundary == "node" else boundary)

    def connect():
        if boundary == "connect":
            client.entered.set()
            assert client.release.wait(5)
        return client, "ready", ""

    link = link_for(mode, profile, connect)
    try:
        assert link.start()
        assert client.entered.wait(3)
        link.stop()
        client.release.set()
        link._thread.join(3)
        assert not link._thread.is_alive()
        expected = {"connect": [], "adapters": ["adapters"],
                    "monitor_start": ["adapters", "monitor_start"],
                    "node": ["adapters", "monitor_start", command]}[boundary]
        assert client.calls == expected
        assert link.state == biscuit.OFF and not link.error
        assert client.closed.is_set() and client.biscuit is None
        assert link._client is None and link._vif is None
    finally:
        client.release.set()
        link.stop(wait=True)


def test_live_status_before_start_reply_is_not_replaced_with_waiting(mode, profile):
    client = Client(mode, early={"kind": "status", "state": "scanning", "heard": 7})
    link = link_for(mode, profile, lambda: (client, "ready", ""))
    try:
        assert link.start()
        wait_for(lambda: link._vif is not None)
        assert link.state == link.live["state"] == "scanning"
        assert link.status()["heard"] == 7
    finally:
        link.stop(wait=True)


def test_old_run_status_and_error_cannot_change_or_close_a_restarted_node(mode, profile):
    old, current = Client(mode), Client(mode)
    clients = iter((old, current))
    link = link_for(mode, profile, lambda: (next(clients), "ready", ""))
    try:
        assert link.start()
        wait_for(lambda: link._vif is not None)
        late_callback = old.biscuit
        link.stop(wait=True)
        assert link.start()
        wait_for(lambda: link._vif is not None)
        current.biscuit({"kind": "status", "state": "scanning", "heard": 9})
        before = link.status()
        late_callback({"kind": "status", "state": "searching", "heard": 1})
        late_callback({"kind": "error", "error": "old adapter went away"})
        assert link.status() == before
        assert not current.closed.is_set() and not link.error
    finally:
        link.stop(wait=True)


def test_current_startup_error_is_kept_instead_of_generic_helper_closed_message(mode, profile):
    client = Client(mode, early={"kind": "error", "error": "synthetic startup refusal"})
    link = link_for(mode, profile, lambda: (client, "ready", ""))
    try:
        assert link.start()
        wait_for(lambda: link.state == biscuit.FAILED)
        assert link.error == "synthetic startup refusal"
        assert client.closed.is_set()
    finally:
        link.stop(wait=True)


@pytest.mark.parametrize("answers", [True, False, None])
def test_ack_support_is_optional_persists_across_status_and_resets_on_restart(mode, profile, answers):
    old, current = Client(mode, answers=answers), Client(mode, answers=None)
    clients = iter((old, current))
    link = link_for(mode, profile, lambda: (next(clients), "ready", ""))
    try:
        assert link.start()
        wait_for(lambda: link._vif is not None)
        assert link.running and link.status()["ack_support"] is answers
        old.biscuit({"kind": "status", "state": "scanning", "heard": 4})
        assert link.status()["ack_support"] is answers
        link.stop(wait=True)
        assert link.start()
        wait_for(lambda: link._vif is not None)
        assert link.status()["ack_support"] is None
    finally:
        link.stop(wait=True)


def test_late_pairing_failure_belongs_only_to_the_original_jcmk_run(profile):
    class Pairing(Client):
        def __init__(self):
            super().__init__("jcmk", "jcmk_pair")
            self.returned = threading.Event()

        def request(self, cmd, **args):
            result = super().request(cmd, **args)
            if cmd == "jcmk_pair":
                self.returned.set()
                raise helper_client.HelperError("old pairing request failed")
            return result

    old, current = Pairing(), Client("jcmk")
    clients = iter((old, current))
    link = link_for("jcmk", profile, lambda: (next(clients), "ready", ""))
    try:
        assert link.start()
        wait_for(lambda: link._vif is not None)
        assert link.pair("30:ed:a0:5c:41:0b")
        assert old.entered.wait(3)
        link.stop(wait=True)
        assert link.start()
        wait_for(lambda: link._vif is not None)
        old.release.set()
        assert old.returned.wait(3)
        wait_for(lambda: not any(t.name == "jcmk-pair" for t in threading.enumerate()))
        assert link.state == jcmk.SEARCHING and not link.error
        assert not current.closed.is_set()
        assert link.core == "30:ed:a0:5c:41:0b"
    finally:
        old.release.set()
        link.stop(wait=True)


@pytest.mark.parametrize("changes", [
    {"usb": False}, {"driver": "esp32-c5", "freqs": [2437, 5180]},
    {"freqs": [2437, 5180]}, {"monitor": False}, {"connected": True}, {"default_route": True},
])
def test_capability_and_internet_protection_gates_remain_required(changes):
    assert biscuit.pick_adapter([dict(ADAPTER, **changes)]) is None
    assert biscuit.pick_adapter([dict(ADAPTER)])["interface"] == "wlan1"
