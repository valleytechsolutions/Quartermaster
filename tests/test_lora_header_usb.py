"""Header LoRa discovery must not take an active or selected USB route."""

from copy import deepcopy
from functools import partial
from pathlib import Path
import threading

import pytest

from quartermaster.lora import radios, sx1262, topusb
from quartermaster.modes.engine import Wardrive
from quartermaster.nodes import scout_route
from quartermaster.system import config
from quartermaster.ui import screens
from tests.fakes import ADAPTERS, FIX, FakeRadio, Fleet, Gps, NoBle
from tests.test_lora import Chip
from tests.test_lora_usb import MESHSTICK
from tests import test_ui


BOOT = "6e06147b-72ce-4f05-b3a2-108f84648fe7"
BEFORE_BOOT = "968ace3c-496d-4caa-baf8-fc02773b90db"


def controls(monkeypatch, chip):
    writes, modules = [], []
    write_text, load_modules = Path.write_text, sx1262._modules

    def write(path, text, *args, **kwargs):
        if path in (chip.mux, chip.supply):
            writes.append((path.name, text))
        return write_text(path, text, *args, **kwargs)

    def load():
        modules.append(True)
        return load_modules()

    monkeypatch.setattr(Path, "write_text", write)
    monkeypatch.setattr(sx1262, "_modules", load)
    return writes, modules


def cap_for(chip):
    return sx1262.Cap(chip.rails, spi=chip.spi_path, supply=chip.supply, mux=chip.mux)


@pytest.mark.parametrize("mux", ["1", "255"])
def test_periodic_wardrive_probe_never_takes_active_header_usb(monkeypatch, tmp_path, mux):
    chip = Chip(monkeypatch, tmp_path)
    chip.mux.write_text(mux)
    chip.supply.write_text("255")
    chip.transfer = lambda data: [0] * len(data)  # No LoRa cap fitted.
    cap = cap_for(chip)
    cap.state, cap._looked = sx1262.ABSENT, 0.0
    wrapped = radios.Lora(cap, find=lambda: [])
    wrapped.start(True)
    wrapped.wait(5)
    cap.state, cap._looked = sx1262.ABSENT, 0.0
    writes, modules = controls(monkeypatch, chip)
    drive = Wardrive(dict(config.DEFAULTS, lora="auto"), Gps(FIX), root=tmp_path,
                     adapters=ADAPTERS, ble=NoBle(), fleet=Fleet, cap=wrapped, guard=None)
    drive._follow_mesh()
    cap.wait(5)
    assert writes == [], "Discovery must not temporarily disable or restore header USB"
    assert modules == [], "Refuse before GPIO/SPI/I2C or supply acquisition"
    assert chip.mux.read_text() == mux and chip.supply.read_text() == "255"
    assert not cap.found and drive.mesh is None


def test_standalone_radio_rechecks_route_after_construction(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    chip.mux.write_text("0")
    radio = chip.radio()
    chip.mux.write_text("255")
    writes, modules = controls(monkeypatch, chip)
    with pytest.raises(sx1262.RadioError):
        radio.open()
    assert writes == [] and modules == [] and chip.sent == []


@pytest.mark.parametrize("settings", [
    {"top_usb": True},
    {"top_usb": False, "top_connector_mode": "usb", "top_connector_previous": "gpio",
     "top_connector_after_boot": BEFORE_BOOT},
])
def test_selected_usb_blocks_detection_even_before_the_mux_is_enabled(monkeypatch, tmp_path, settings):
    chip = Chip(monkeypatch, tmp_path)
    chip.mux.write_text("0")
    cap = cap_for(chip)
    monkeypatch.setattr(scout_route, "boot_id", lambda *_: BOOT)
    monkeypatch.setattr(test_ui, "App", partial(test_ui.App, cap=cap))
    app = test_ui.make_app(tmp_path, lora="auto", **settings)
    before, fix = deepcopy(app.cfg), app.gps.snapshot()
    writes, modules = controls(monkeypatch, chip)
    switched = []
    app.top_usb.switch = switched.append
    app.cap.start(True)
    app.cap.wait(5)
    app.top_usb.sync()
    assert writes == [] and modules == [] and not cap.found
    assert switched == [True] and not app.top_usb.reserved
    assert app.cfg == before and app.gps.snapshot() == fix


def test_lora_off_usb_probe_cannot_borrow_an_active_mux(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    chip.mux.write_text("255")
    cap = cap_for(chip)
    cap.start(False)
    writes, modules = controls(monkeypatch, chip)
    switch = []
    port = topusb.TopUsb(cap, switch=switch.append)
    port.set(True)
    port.wait(5)
    assert writes == [] and modules == []
    assert switch == [True] and not port.held


@pytest.mark.parametrize("route", ["missing", "", "garbage", "-1", "read-error"])
def test_unknown_header_route_refuses_before_any_hardware_access(monkeypatch, tmp_path, route):
    chip = Chip(monkeypatch, tmp_path)
    if route == "missing":
        chip.mux.unlink()
    elif route == "read-error":
        read_text = Path.read_text

        def read(path, *args, **kwargs):
            if path == chip.mux:
                raise PermissionError("Header route unreadable")
            return read_text(path, *args, **kwargs)
        monkeypatch.setattr(Path, "read_text", read)
    else:
        chip.mux.write_text(route)
    writes, modules = controls(monkeypatch, chip)
    with pytest.raises(sx1262.RadioError, match=sx1262.USB_UNKNOWN):
        chip.radio().open()
    assert writes == [] and modules == [] and not chip.sent
    assert chip.supply.read_text() == "0"


def test_missing_spi_exits_before_route_or_hardware_access(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    chip.spi_path.unlink()
    chip.mux.write_text("255")
    writes, modules = controls(monkeypatch, chip)
    with pytest.raises(sx1262.RadioError, match=sx1262.ABSENT):
        chip.radio().open()
    cap = cap_for(chip)
    cap.start()
    assert cap.state == sx1262.ABSENT and cap._thread is None
    assert not cap.look_again() and writes == [] and modules == []


def test_pending_usb_selection_does_not_claim_the_current_gpio_route(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    monkeypatch.setattr(scout_route, "boot_id", lambda *_: BOOT)
    monkeypatch.setattr(test_ui, "App", partial(test_ui.App, cap=cap))
    app = test_ui.make_app(tmp_path, top_usb=False, top_connector_mode="usb",
                          top_connector_previous="gpio", top_connector_after_boot=BOOT)
    assert app._top_connector_effective == "gpio" and not app.top_usb.want
    app.cap.start()
    app.cap.wait(5)
    assert cap.found and chip.mux.read_text() == "0"


def test_explicit_gpio_ignores_a_stale_legacy_usb_preference(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    monkeypatch.setattr(scout_route, "boot_id", lambda *_: BOOT)
    monkeypatch.setattr(test_ui, "App", partial(test_ui.App, cap=cap))
    app = test_ui.make_app(tmp_path, top_usb=True, top_connector_mode="gpio",
                          top_connector_previous="usb", top_connector_after_boot=BEFORE_BOOT)
    assert app._top_connector_effective == "gpio" and not app.top_usb.want
    app.cap.start()
    app.cap.wait(5)
    assert cap.found and chip.mux.read_text() == "0" and app.cfg["top_usb"] is True


def test_legacy_usb_off_releases_only_its_own_lora_reservation(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    monkeypatch.setattr(test_ui, "App", partial(test_ui.App, cap=cap))
    app = test_ui.make_app(tmp_path, top_usb=True)
    switched = []
    app.top_usb.switch = switched.append
    app.cap.start()
    app.top_usb.sync()
    assert cap.state == sx1262.USB_ACTIVE and not cap.found
    app.change("top_usb", False)
    assert not cap.usb_selected and cap.state == sx1262.ABSENT
    app.cap.look()
    assert cap.found and switched == [True, False]
    # Retain the old conflict behavior: an existing LoRa owner is not stolen.
    app.change("top_usb", True)
    assert app.top_usb.held and cap.found and switched == [True, False]


def test_header_usb_selection_still_allows_usb_lora_receiver(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    cap.usb_selected = True
    receiver = FakeRadio()
    wrapped = radios.Lora(cap, find=lambda: [MESHSTICK], radio_class=lambda _: receiver)
    writes, modules = controls(monkeypatch, chip)
    wrapped.start()
    wrapped.wait(5)
    assert wrapped.found and wrapped.kind == "stick" and cap.state == sx1262.USB_ACTIVE
    assert writes == [] and modules == []


@pytest.mark.parametrize("fault", [False, True])
def test_lora_cleanup_never_restores_over_a_later_route_owner(monkeypatch, tmp_path, fault):
    chip = Chip(monkeypatch, tmp_path)
    radio = chip.radio()
    wake = radio._wake

    def changed(stack, profile):
        chip.mux.write_text("255")
        if fault:
            raise OSError("Receiver disappeared")
        return wake(stack, profile)
    monkeypatch.setattr(radio, "_wake", changed)
    if fault:
        with pytest.raises(sx1262.RadioError):
            radio.open()
    else:
        radio.open().close()
    assert chip.mux.read_text() == "255", "Cleanup must not restore an obsolete mux snapshot"


@pytest.mark.parametrize("usb", [False, True])
def test_c5_serial_and_gps_ownership_remain_unchanged(monkeypatch, tmp_path, usb):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    monkeypatch.setattr(scout_route, "boot_id", lambda *_: BOOT)
    monkeypatch.setattr(scout_route, "legacy_present", lambda *_: False)
    monkeypatch.setattr(test_ui, "App", partial(test_ui.App, cap=cap))
    app = test_ui.make_app(tmp_path, top_port="node", gps_source="/dev/ttyUSB0", top_usb=usb)
    before, gps = deepcopy(app.cfg), app.gps.snapshot()
    assert app._top_serial_enabled and app.gps.allow_uart is False
    app.cap.start()
    app.cap.wait(5)
    assert cap.found is not usb
    assert app.cfg == before and app.gps.snapshot() == gps and app._top_serial_enabled


@pytest.mark.parametrize("found", [False, True])
def test_legacy_usb_enable_waits_for_an_already_running_gpio_probe(monkeypatch, tmp_path, found):
    chip = Chip(monkeypatch, tmp_path)
    if not found:
        chip.transfer = lambda data: [0] * len(data)
    cap = cap_for(chip)
    entered, release = threading.Event(), threading.Event()
    make_radio = cap.radio_class

    def radio(*args):
        item = make_radio(*args)
        wake = item._wake

        def held(stack, profile):
            entered.set()
            assert release.wait(5)
            return wake(stack, profile)
        item._wake = held
        return item
    cap.radio_class = radio
    monkeypatch.setattr(test_ui, "App", partial(test_ui.App, cap=cap))
    app = test_ui.make_app(tmp_path, top_usb=False)
    switches = []
    app.top_usb.switch = switches.append
    app.cap.start()
    try:
        assert entered.wait(5)
        cap.start(False)
        app.change("top_usb", True)
        app.top_usb.wait(1)
        assert switches == [] and chip.released == 0
    finally:
        release.set()
        cap.wait(5)
    assert chip.released == 1 and cap.state == (sx1262.FOUND if found else sx1262.ABSENT)
    app.top_usb.sync()
    if found:
        assert switches == [] and app.top_usb.held and cap.found
        cap.radio().open().close()
    else:
        assert switches == [True] and not cap.found


@pytest.mark.parametrize("mux,state,words", [
    ("255", sx1262.USB_ACTIVE, "Header USB is active"),
    ("invalid", sx1262.USB_UNKNOWN, "Header USB route unavailable"),
])
def test_header_route_failure_has_an_exact_hardware_reason(monkeypatch, tmp_path, mux, state, words):
    chip = Chip(monkeypatch, tmp_path)
    chip.mux.write_text(mux)
    cap = cap_for(chip)
    monkeypatch.setattr(test_ui, "App", partial(test_ui.App, cap=cap))
    app = test_ui.make_app(tmp_path, top_usb=False, lora=True)
    before, fix = deepcopy(app.cfg), app.gps.snapshot()
    app.cap.start()
    app.cap.wait(5)
    assert cap.state == state
    assert screens.Hardware.lora_card(app, None)["detail"] == words
    assert app.cfg == before and app.gps.snapshot() == fix


def test_command_line_probe_honors_selected_header_usb(monkeypatch, tmp_path, capsys):
    from quartermaster import __main__ as entry
    from quartermaster.lora import usbstick
    from quartermaster.system import hardware

    chip = Chip(monkeypatch, tmp_path)
    cfg = dict(config.DEFAULTS, top_connector_mode="usb", top_connector_previous="gpio",
               top_connector_after_boot=BEFORE_BOOT, top_usb=False)
    before = deepcopy(cfg)
    original = sx1262.Cap
    monkeypatch.setattr(scout_route, "boot_id", lambda *_: BOOT)
    monkeypatch.setattr(config, "load", lambda: cfg)
    monkeypatch.setattr(entry.os, "umask", lambda _: None)
    monkeypatch.setattr(hardware, "wifi_adapters", lambda: [])
    monkeypatch.setattr(hardware, "stalled_usb_adapters", lambda: [])
    monkeypatch.setattr(hardware, "gps_candidates", lambda **_: [])
    monkeypatch.setattr(usbstick, "find", lambda: [])
    monkeypatch.setattr(sx1262, "Cap", lambda **kwargs: original(
        chip.rails, spi=chip.spi_path, supply=chip.supply, mux=chip.mux, **kwargs))
    writes, modules = controls(monkeypatch, chip)
    assert entry.main(["--probe"]) == 0
    assert "Header USB is active" in capsys.readouterr().out
    assert writes == [] and modules == [] and cfg == before


def test_usb_selected_between_probe_check_and_radio_creation_is_reported(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    cap = cap_for(chip)
    radio = cap.radio

    def selected():
        cap.usb_selected = True
        return radio()
    monkeypatch.setattr(cap, "radio", selected)
    writes, modules = controls(monkeypatch, chip)
    cap.start()
    cap.wait(5)
    assert cap.state == sx1262.USB_ACTIVE and not cap._thread.is_alive()
    assert writes == [] and modules == []
