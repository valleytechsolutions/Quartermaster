"""The top port's USB switch counts as set only once it reads back, and a failed switch is tried again."""

import errno
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from quartermaster.lora import sx1262, topusb
from quartermaster.system import hardware
from tests.test_ui import make_app


class Controls:
    """The 5 V supply and the pin switch as files, each able to ignore writes or answer reads badly."""

    def __init__(self, monkeypatch, root, power="0", switch="0"):
        self.power, self.switch = root / "5v", root / "usb"
        self.power.write_text(power + "\n")
        self.switch.write_text(switch + "\n")
        self.stuck, self.answers, self.writes, self.reads, self.pauses = set(), {}, [], [], []
        read, write = Path.read_text, Path.write_text

        def read_text(path, *args, **kwargs):
            if path in (self.power, self.switch):
                self.reads.append(path.name)
                answer = self.answers.get(path)
                answer = answer.pop(0) if isinstance(answer, list) and answer else answer
                if isinstance(answer, Exception):
                    raise answer
                if isinstance(answer, str):
                    return answer
            return read(path, *args, **kwargs)

        def write_text(path, text, *args, **kwargs):
            if path in (self.power, self.switch):
                self.writes.append((path.name, text))
                if path in self.stuck:
                    return len(text)
            return write(path, text, *args, **kwargs)
        monkeypatch.setattr(Path, "read_text", read_text)
        monkeypatch.setattr(Path, "write_text", write_text)
        monkeypatch.setattr(hardware.time, "sleep", self.pauses.append)

    def set(self, on):
        return hardware.set_top_usb(on, self.switch, self.power)

    def port(self, state=sx1262.ABSENT, **kwargs):
        self.now = 100.0
        self.cap = SimpleNamespace(state=state, cardputer=True, _thread=None)
        return topusb.TopUsb(self.cap, switch=self.set, clock=lambda: self.now, **kwargs)


@pytest.fixture
def controls(monkeypatch, tmp_path):
    return partial(Controls, monkeypatch, tmp_path)


def test_pins_stay_gpio_when_the_supply_does_not_come_on(controls):
    c = controls()
    c.stuck.add(c.power)
    assert c.set(True) is False
    assert c.writes == [("5v", "255")] and c.switch.read_text().strip() == "0"


@pytest.mark.parametrize("on, before", [(True, "0"), (False, "255")])
def test_a_switch_that_ignores_the_write_is_a_failure_after_a_few_reads(controls, on, before):
    c = controls(power="1", switch=before)
    c.stuck.add(c.switch)
    assert c.set(on) is False
    assert c.reads.count("usb") == hardware.CONTROL_READS
    assert c.pauses == [hardware.CONTROL_PAUSE] * (hardware.CONTROL_READS - 1)
    assert c.power.read_text().strip() == "1" and not [w for w in c.writes if w[0] == "5v"]


def test_any_brightness_counts_as_on_and_a_running_supply_is_not_written(controls):
    c = controls(power="1")
    c.answers[c.switch] = "1\n"                          # the switch's own highest value, not the 255 written
    assert c.set(True) is True
    assert c.writes == [("usb", "255")]


def test_a_switch_that_settles_late_still_counts(controls):
    c = controls(power="255")
    c.answers[c.switch] = ["0\n", "255\n"]
    assert c.set(True) is True and len(c.pauses) == 1


@pytest.mark.parametrize("answer", ["", "garbage", "-1", OSError("gone"), TypeError("try again")])
@pytest.mark.parametrize("control", ["power", "switch"])
def test_an_unreadable_control_is_never_a_success(controls, control, answer):
    c = controls(power="255")
    c.answers[getattr(c, control)] = answer
    assert c.set(True) is False
    if control == "power":
        assert c.writes == []


def test_a_device_without_the_supply_switch_still_switches_its_pins(controls):
    c = controls()
    c.power.unlink()
    assert c.set(True) is True and c.set(False) is True
    assert not c.power.exists() and c.writes == [("usb", "255"), ("usb", "0")]


@pytest.mark.parametrize("part", ["power", "switch"])
def test_a_status_error_on_retry_keeps_the_route_uncertain_and_can_recover(controls, monkeypatch, part):
    c = controls(power="255")
    port = c.port()
    c.stuck.add(c.switch)
    port.set(True)
    assert not port.on and port.uncertain and port._tries == 1

    c.stuck.clear()
    c.power.write_text("0")
    c.writes.clear()
    original_stat, failing = Path.stat, [True]

    def stat(path, *args, **kwargs):
        if path == getattr(c, part) and failing[0]:
            raise OSError(errno.EIO, "control status unavailable")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    c.now += topusb.RETRY_SECONDS
    port.sync()
    assert not port.on and port.uncertain and port._tries == 2
    assert c.writes == []

    failing[0] = False
    c.now += topusb.RETRY_SECONDS
    port.sync()
    assert port.on and not port.uncertain and port._tries == 3
    assert c.writes == [("5v", "255"), ("usb", "255")]


@pytest.mark.parametrize("part", ["power", "switch"])
def test_a_failed_usb_request_recovers_at_a_later_look(controls, part):
    c = controls()
    port = c.port()
    c.stuck.add(getattr(c, part))
    port.set(True)
    assert not port.on and port.uncertain
    c.stuck.clear()
    asked = list(c.writes)
    port.sync()
    assert c.writes == asked                             # not before the pause is over
    c.now += topusb.RETRY_SECONDS
    port.sync()
    assert port.on and not port.uncertain
    assert c.switch.read_text() == "255" and c.power.read_text() == "255"
    asked = list(c.writes)
    c.now += 60
    port.sync()
    assert c.writes == asked                             # a switch that worked is left alone
    assert ("5v", "0") not in c.writes


def test_a_failed_return_to_gpio_is_tried_again(controls):
    c = controls()
    port = c.port()
    port.set(True)
    c.stuck.add(c.switch)
    port.set(False)
    assert port.on and port.uncertain and c.switch.read_text() == "255"
    c.stuck.clear()
    c.now += topusb.RETRY_SECONDS
    port.sync()
    assert not port.on and c.switch.read_text() == "0" and c.power.read_text() == "255"


def test_off_is_written_after_a_usb_request_that_could_not_be_confirmed(controls):
    c = controls()
    port = c.port()
    c.answers[c.switch] = OSError("gone")                # the write got through, only the answer is missing
    port.set(True)
    assert not port.on and c.writes[-1] == ("usb", "255")
    c.answers.clear()
    port.set(False)
    assert c.switch.read_text() == "0" and not port.uncertain


def test_retries_end_until_the_setting_is_chosen_again(controls):
    c = controls(power="255")
    port = c.port()
    c.stuck.add(c.switch)
    port.set(True)
    for _ in range(50):
        c.now += topusb.RETRY_SECONDS
        port.sync()
    assert c.writes == [("usb", "255")] * topusb.TRIES
    c.stuck.clear()
    port.set(True)
    assert port.on and len(c.writes) == topusb.TRIES + 1


def test_a_retry_waits_for_a_cap_probe_and_gives_way_to_a_cap(controls):
    c = controls(power="255")
    port = c.port()
    c.stuck.add(c.switch)
    port.set(True)
    c.stuck.clear()
    c.writes.clear()
    c.now += topusb.RETRY_SECONDS
    c.cap._thread = SimpleNamespace(is_alive=lambda: True)
    port.sync()
    c.cap._thread, c.cap.state = None, sx1262.CHECKING
    port.sync()
    assert c.writes == []
    c.cap.state = sx1262.FOUND
    port.sync()
    assert c.writes == [("usb", "0")] and port.held
    c.now += topusb.RETRY_SECONDS
    port.sync()
    assert c.writes == [("usb", "0")]


def test_a_port_reserved_after_a_failure_is_not_touched_again(controls):
    c = controls(power="255")
    port = c.port()
    c.stuck.add(c.switch)
    port.set(True)
    c.writes.clear()
    port.reserved = True
    c.now += topusb.RETRY_SECONDS
    port.sync()
    port.set(False)
    assert c.writes == []


def test_the_running_app_recovers_header_usb_without_another_choice(monkeypatch, tmp_path):
    answers, asked = [False, True], []
    monkeypatch.setattr(hardware, "set_top_usb", lambda on: asked.append(on) or answers.pop(0))
    app = make_app(tmp_path)
    app.cap.cap.state = sx1262.ABSENT
    app.change("top_usb", True)
    assert asked == [True] and not app.top_usb.on and app.cfg["top_usb"] is True
    app.top_usb.clock = lambda: 1e12
    app.watch_cap()
    assert asked == [True, True] and app.top_usb.on
