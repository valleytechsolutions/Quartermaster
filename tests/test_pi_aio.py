import json

import pytest

from quartermaster.system import pi_aio


def configuration(**overrides):
    return {"selected": True, "wiring": pi_aio.WIRING, "wiring_confirmed": True,
            "switches_off": list(pi_aio.REQUIRED_SWITCHES_OFF), **overrides}


def board(tmp_path, **overrides):
    model = tmp_path / "model"
    model.write_bytes(b"Raspberry Pi 5 Model B Rev 1.0\x00")
    config = tmp_path / "aio.json"
    config.write_text(json.dumps(configuration(**overrides)), encoding="utf-8")
    return config, model


@pytest.mark.parametrize("profile", pi_aio.PROFILES)
def test_both_panels_use_explicit_isolated_configuration(tmp_path, profile):
    config, model = board(tmp_path)
    state = pi_aio.load(config, profile, model=model, dev=tmp_path)
    assert state.selected and state.ready and state.available and state.lora_ready
    assert state.tcxo_voltage == 1.8
    assert "receiver tests required" in state.status()["detail"]
    # The immutable assessment is cached: rendering never rereads hardware.
    model.unlink()
    assert state.status()["ready"]


def test_missing_or_disabled_configuration_does_not_read_model_or_devices(tmp_path, monkeypatch):
    monkeypatch.setattr(pi_aio, "_model_supported", lambda *_: pytest.fail("unexpected model access"))
    assert not pi_aio.load(tmp_path / "missing", "cardputer").selected
    path = tmp_path / "aio.json"
    path.write_text('{"selected": false}')
    assert not pi_aio.load(path, "st7735-128").ready
    assert not pi_aio.evaluate("st7789-240").selected


@pytest.mark.parametrize("profile", ["cardputer", "r36max", "desktop", "", "scout", "st7789"])
def test_aio_cannot_be_selected_on_other_platforms(tmp_path, profile):
    config, model = board(tmp_path)
    with pytest.raises(ValueError, match="DIY Waveshare"):
        pi_aio.load(config, profile, model=model, dev=tmp_path)


@pytest.mark.parametrize("name", ["Raspberry Pi 4 Model B Rev 1.4", "Raspberry Pi Zero 2 W Rev 1.0",
                                  "Raspberry Pi Compute Module 5 Rev 1.0", "Raspberry Pi 500 Rev 1.0",
                                  "Raspberry Pi 5 garbage", "", "CardputerZero"])
def test_display_choice_cannot_spoof_real_pi5(tmp_path, name):
    config, model = board(tmp_path)
    model.write_text(name)
    assert not pi_aio.supported("st7789-240", model=model)
    with pytest.raises(ValueError, match="Raspberry Pi 5 hardware"):
        pi_aio.load(config, "st7789-240", model=model, dev=tmp_path)


@pytest.mark.parametrize("wiring,confirmed", [("stock", True), (pi_aio.WIRING, False),
                                            (pi_aio.WIRING, "true"), (pi_aio.WIRING, 1)])
def test_selected_unmodified_or_unconfirmed_wiring_fails_before_gpio(tmp_path, wiring, confirmed):
    config, model = board(tmp_path, wiring=wiring, wiring_confirmed=confirmed)
    with pytest.raises(ValueError, match="directly stacked"):
        pi_aio.load(config, "st7735-128", model=model, dev=tmp_path)


@pytest.mark.parametrize("position", pi_aio.REQUIRED_SWITCHES_OFF)
def test_each_optional_hat_signal_must_be_physically_disconnected(tmp_path, position):
    config, model = board(tmp_path, switches_off=[n for n in pi_aio.REQUIRED_SWITCHES_OFF if n != position])
    with pytest.raises(ValueError, match="OFF"):
        pi_aio.load(config, "st7735-128", model=model, dev=tmp_path)


@pytest.mark.parametrize("positions", [[True, 2, 4, 5, 6], [2, 4, 5, 6, 6], [0, 2, 4, 5, 6],
                                      [2, 4, 5, 6, 7], "2456", None, [2.0, 4, 5, 6]])
def test_switch_confirmation_is_not_coerced(tmp_path, positions):
    config, model = board(tmp_path, switches_off=positions)
    with pytest.raises(ValueError, match="switches_off"):
        pi_aio.load(config, "st7789-240", model=model, dev=tmp_path)


@pytest.mark.parametrize("node", ["spidev0.1", "spidev1.1", "spidev1.2"])
def test_extra_spi_chip_select_blocks_button_claim(tmp_path, node):
    config, model = board(tmp_path)
    (tmp_path / node).touch()
    with pytest.raises(ValueError, match="single-CS"):
        pi_aio.load(config, "st7735-128", model=model, dev=tmp_path)


def test_pending_radio_voltage_does_not_prevent_isolated_display(tmp_path):
    config, model = board(tmp_path, tcxo_voltage=None)
    state = pi_aio.load(config, "st7789-240", model=model, dev=tmp_path)
    assert state.ready and not state.lora_ready
    assert "TCXO voltage is unset" in state.reason


@pytest.mark.parametrize("voltage", [True, False, "1.8", -1, 0, 1.9, float("nan"), float("inf"), [], {}])
def test_bad_voltage_cannot_enable_lora(tmp_path, voltage):
    config, model = board(tmp_path, tcxo_voltage=voltage)
    with pytest.raises(ValueError, match="TCXO voltage"):
        pi_aio.load(config, "st7735-128", model=model, dev=tmp_path)


def test_pin_map_has_no_shared_gpio_with_hat_when_switches_are_off():
    hat_fixed = set(pi_aio.LORA_PINS.values()) | {2, 3, 14, 15}
    display = set(pi_aio.DISPLAY_PINS.values()) | {8, 10, 11}
    buttons = set(pi_aio.BUTTONS)
    assert not hat_fixed & (display | buttons)
    assert not display & buttons
    assert len(pi_aio.DISPLAY_PINS) == len(set(pi_aio.DISPLAY_PINS.values()))
    assert len(buttons) == 8
    assert pi_aio.HOME_PIN in buttons
    assert set(pi_aio.STICK) <= buttons
    # GPIO7 is intentionally reused only when SPI0 CE1 is disabled.
    assert pi_aio.BUTTONS[7] == "ESC"


@pytest.mark.parametrize("content", ['[]', 'null', '{', '{"selected": true, "selected": false}',
                                    '{"pin": 25}', '{"selected": "false"}', '{"selected": 0}'])
def test_bad_config_is_rejected_instead_of_selecting_stock_wiring(tmp_path, content):
    config = tmp_path / "aio.json"
    config.write_text(content)
    with pytest.raises(ValueError):
        pi_aio.load(config, "st7735-128", model=tmp_path / "missing", dev=tmp_path)


def test_oversize_or_invalid_utf8_config_is_rejected(tmp_path):
    config = tmp_path / "aio.json"
    config.write_bytes(b" " * (pi_aio.MAX_CONFIG_BYTES + 1))
    with pytest.raises(ValueError, match="too large"):
        pi_aio.load(config, "st7735-128")
    config.write_bytes(b"\xff")
    with pytest.raises(ValueError, match="Invalid Pi AIO JSON"):
        pi_aio.load(config, "st7735-128")


def test_constants_cannot_be_mutated_by_a_caller():
    with pytest.raises(TypeError):
        pi_aio.DISPLAY_PINS["dc"] = 25
    with pytest.raises(TypeError):
        pi_aio.BUTTONS[24] = "UP"
