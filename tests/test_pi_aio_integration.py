"""AIO display, startup and UI integration without opening physical receivers."""

from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

from quartermaster import __main__
from quartermaster.lora import sx1262
from quartermaster.system import config, hardware, pi_aio
from quartermaster.ui import hat, screens
from quartermaster.ui.aio_screen import AioStatus
from tests.fakes import Display
from tests.test_hat import panel_drivers as _panel_drivers
from tests.test_ui import make_app, press

PROFILES = (("st7735-128", 128), ("st7789-240", 240))
panel_drivers = _panel_drivers


def configured(tmp_path, profile="st7735-128", *, voltage=1.8):
    model, dev = tmp_path / "model", tmp_path / "dev"
    model.write_text("Raspberry Pi 5 Model B Rev 1.0\x00")
    dev.mkdir(exist_ok=True)
    values = dict(selected=True, wiring=pi_aio.WIRING, wiring_confirmed=True,
                  switches_off=[2, 4, 5, 6], tcxo_voltage=voltage)
    return pi_aio.evaluate(profile, model=model, dev=dev, **values), model, dev, values


@pytest.mark.parametrize("profile,side", PROFILES)
def test_aio_display_uses_isolated_pins_and_releases_only_its_own_lines(tmp_path, monkeypatch, panel_drivers, profile, side):
    wiring, _, _, _ = configured(tmp_path, profile)
    gpio, bus, serial, small, large, hooks = panel_drivers
    monkeypatch.setattr(hat, "_aio_display_gpio", lambda: gpio)
    display = hat.HatDisplay(profile, wiring=wiring)
    options = serial.call_args.kwargs
    assert [options[key] for key in ("port", "device", "gpio_DC", "gpio_RST")] == [0, 0, 4, 27]
    driver = small if side == 128 else large
    assert driver.call_args.kwargs["gpio_LIGHT"] == 12
    frame = Image.new("RGB", (side, side), "blue")
    display.show(frame)
    driver.return_value.display.assert_called_once_with(frame)
    display.close()
    display.close()
    hooks[0]()
    gpio.cleanup.assert_called_once_with([4, 27, 12])
    bus.close.assert_called_once()
    assert not {4, 27, 12} & set(pi_aio.LORA_PINS.values())


def test_aio_buttons_preserve_navigation_without_claiming_lora_lines(tmp_path, monkeypatch):
    wiring, _, _, _ = configured(tmp_path)
    pins = {}

    def device(pin, **kwargs):
        pins[pin] = Mock(spec=["close", "when_activated", "when_deactivated", "when_held"])
        return pins[pin]

    keyboard, factory = Mock(devices={}), Mock()
    keyboard.poll.return_value = []
    monkeypatch.setattr(hat, "EvdevInput", lambda: keyboard)
    monkeypatch.setattr(hat, "_aio_chip", lambda: 15)
    monkeypatch.setitem(sys.modules, "gpiozero", SimpleNamespace(Button=device, DigitalInputDevice=device))
    monkeypatch.setitem(sys.modules, "gpiozero.pins.lgpio", SimpleNamespace(LGPIOFactory=lambda **kwargs: factory))
    inputs = hat.HatInput(wiring=wiring)
    try:
        assert set(pins) == {6, 17, 5, 22, 13, 23, 7, 16}
        assert not set(pins) & set(pi_aio.LORA_PINS.values())
        for pin in (6, 17, 5, 22, 13, 23, 7, 16):
            pins[pin].when_activated()
        pins[16].when_deactivated()
        assert inputs.poll(0) == ["UP", "DOWN", "LEFT", "RIGHT", "ENTER", "ENTER", "ESC", "HAT_HOME"]
        pins[16].when_activated()
        pins[16].when_held()
        pins[16].when_deactivated()
        assert inputs.poll(0) == ["TAB"]
        inputs.set_rotation(90)
        pins[22].when_activated()
        assert inputs.poll(0) == ["UP"]
    finally:
        inputs.close()
        inputs.close()
    keyboard.close.assert_called_once()
    factory.close.assert_called_once()
    for button in pins.values():
        button.close.assert_called_once()


@pytest.mark.parametrize("profile", ["cardputer", "r36max"])
def test_non_diy_launch_rejects_explicit_aio_before_reading_profile(profile, monkeypatch, capsys):
    monkeypatch.setattr(__main__.os, "umask", lambda _: None)
    monkeypatch.setattr(config, "load", lambda: {})
    monkeypatch.setattr(pi_aio, "load", lambda *a, **k: pytest.fail("Non-DIY tried to read AIO configuration"))
    assert __main__.main(["--display", profile, "--pi-aio-config", "/does/not/exist", "--no-splash"]) == 2
    assert "only available on Waveshare DIY" in capsys.readouterr().err


@pytest.mark.parametrize("profile,side", PROFILES)
def test_conflicting_selected_stack_stops_before_display_or_receiver_access(tmp_path, monkeypatch, capsys, profile, side):
    monkeypatch.setattr(__main__.os, "umask", lambda _: None)
    _, model, dev, values = configured(tmp_path, profile)
    values["wiring"] = "stock"
    path = tmp_path / "aio.json"
    path.write_text(json.dumps(values))
    load = pi_aio.load
    monkeypatch.setattr(pi_aio, "load", lambda path, profile: load(path, profile, model=model, dev=dev))
    monkeypatch.setattr(config, "load", lambda: {})
    monkeypatch.setattr(hat, "HatDisplay", lambda *a, **k: pytest.fail("Conflicting pins were opened"))
    monkeypatch.setattr(sx1262, "AioCap", lambda *a, **k: pytest.fail("Conflicting stack started LoRa"))
    assert __main__.main(["--display", profile, "--pi-aio-config", str(path), "--no-splash"]) == 2
    assert "directly stacked display conflicts" in capsys.readouterr().err


@pytest.mark.parametrize("profile,side", PROFILES)
def test_aio_startup_preserves_scan_settings_and_uses_existing_gps_reader(tmp_path, monkeypatch, profile, side):
    from quartermaster.logbook.gnss import GPS
    from quartermaster.modes import engine
    from quartermaster.ui import app as app_module
    from quartermaster.system import update_client

    monkeypatch.setattr(__main__.os, "umask", lambda _: None)
    assessment, model, dev, values = configured(tmp_path, profile)
    path = tmp_path / "aio.json"
    path.write_text(json.dumps(values))
    load = pi_aio.load
    monkeypatch.setattr(pi_aio, "load", lambda path, profile: load(path, profile, model=model, dev=dev))
    cfg = {"gps_source": "auto", "deep_scan": "debug", "wifi_channel_priority": "popular",
           "radio_assignments": {"usb:fixture": "5+6"}, "pi_hat": "none", "lora": "auto", "ble": True}
    before = deepcopy(cfg)
    monkeypatch.setattr(config, "load", lambda: cfg)
    monkeypatch.setattr(__main__.signal, "signal", lambda *_: None)
    monkeypatch.setattr(engine, "DEFAULT_ROOT", tmp_path)
    monkeypatch.setattr(GPS, "run", lambda self, stopped: stopped.wait(5))
    ports = [{"path": "/dev/ttyACM0", "kind": "usb", "label": "USB GPS"}]
    find_ports = Mock(return_value=ports)
    monkeypatch.setattr(hardware, "gps_candidates", find_ports)
    panel, buttons = Mock(profile=profile, width=side, height=side), Mock()
    opened = []

    def open_panel(selected, *, wiring):
        assert selected == profile and wiring == assessment
        assert "LG_WD" not in os.environ
        opened.append(Path.cwd())
        return panel

    def open_buttons(*, wiring):
        assert wiring == assessment
        return buttons

    monkeypatch.setattr(hat, "HatDisplay", open_panel)
    monkeypatch.setattr(hat, "HatInput", open_buttons)
    seen = []

    def create(display, keyboard, gps, settings, **options):
        assert display is panel and keyboard is buttons and settings is cfg
        assert gps.mode == "auto" and not gps.rails.paths
        assert gps.candidates is options["hw"]._gps_ports and gps.candidates() == ports
        find_ports.assert_called_once_with(cardputer=False)
        assert options["pi_aio"] == assessment and isinstance(options["cap"], sx1262.AioCap)
        assert options["cap"].receive_only and not options["cap"].cardputer
        assert options["cap"].setup_reason == ""
        instance = Mock(logs_dir=tmp_path, _update_target=None)
        seen.append(instance)
        return instance

    monkeypatch.setattr(app_module, "App", create)
    monkeypatch.setattr(update_client, "handoff", lambda *args, **kwargs:
                        pytest.fail("Ordinary AIO startup must not start an update"))
    assert __main__.main(["--display", profile, "--pi-aio-config", str(path), "--no-splash"]) == 0
    assert cfg == before and len(seen) == 1 and not opened[0].exists()
    seen[0].run.assert_called_once()
    panel.close.assert_called_once()
    buttons.close.assert_called_once()


def aio_app(tmp_path, monkeypatch, profile, side, *, selected=True, voltage=1.8):
    monkeypatch.setattr(Display, "profile", profile, raising=False)
    monkeypatch.setattr(Display, "width", side, raising=False)
    monkeypatch.setattr(Display, "height", side, raising=False)
    app = make_app(tmp_path, deep_scan=True, wifi_channel_priority="popular", lora_tx=True)
    app.hw.sdr = []
    if selected:
        app.pi_aio = configured(tmp_path, profile, voltage=voltage)[0]
        app.cap = sx1262.AioCap(enabled=True, wiring_ready=True, tcxo_voltage=voltage, spi=tmp_path / "no-spi")
    return app


@pytest.mark.parametrize("profile,side", PROFILES)
@pytest.mark.parametrize("selected", [False, True])
def test_only_selected_diy_aio_offers_status_and_lora_option(tmp_path, monkeypatch, profile, side, selected):
    app = aio_app(tmp_path, monkeypatch, profile, side, selected=selected)
    app.open("Settings")
    names = {row[0] for row in app.screen.items}
    assert ("pi_aio_status" in names) is selected and ("lora" in names) is selected
    assert ("hg_status" in names) is not selected
    if selected:
        before = deepcopy(app.cfg)
        app.change("lora", False)
        before["lora"] = False
        assert app.cfg == before and app.recon.cfg["lora"] is False
        assert config.load(app.config_path)["lora"] is False


@pytest.mark.parametrize("profile", ["cardputer", "r36max"])
def test_aio_options_do_not_appear_on_other_devices(tmp_path, monkeypatch, profile):
    monkeypatch.setattr(Display, "profile", profile)
    monkeypatch.setattr(Display, "width", 240, raising=False)
    monkeypatch.setattr(Display, "height", 240, raising=False)
    app = make_app(tmp_path)
    app.open("Settings")
    assert "pi_aio_status" not in {row[0] for row in app.screen.items}


@pytest.mark.parametrize("profile,side", PROFILES)
def test_aio_status_and_hardware_details_render_at_both_native_sizes(tmp_path, monkeypatch, profile, side):
    app = aio_app(tmp_path, monkeypatch, profile, side, voltage=None)
    app.open("Settings")
    app.screen.index = next(i for i, row in enumerate(app.screen.items) if row[0] == "pi_aio_status")
    assert press(app, "ENTER").size == (side, side)
    assert isinstance(app.screen, AioStatus)
    rows, note = app.screen.rows(app)
    assert "GPS: Locked" in rows and "LoRa: receive only" in rows and "TCXO" in note
    for _ in range(5):
        assert press(app, "PAGEDOWN").size == (side, side)
    assert app.screen.index == len(rows) - 1
    card = screens.Hardware.lora_card(app, None)
    assert card["title"] == "AIO SX1262 for mesh nodes" and card["detail"] == note
    app.open("Hardware")
    assert app.compose().size == (side, side)


@pytest.mark.parametrize("profile,side", PROFILES)
def test_saved_send_setting_cannot_arm_aio_radio(tmp_path, monkeypatch, profile, side):
    app = aio_app(tmp_path, monkeypatch, profile, side)
    app.lora = SimpleNamespace(permit=object())
    monkeypatch.setattr(app, "lora_sending", lambda: pytest.fail("AIO started a transmit identity"))
    app.lora_arm()
    assert app.lora.permit is None and app.cfg["lora_tx"] is True
