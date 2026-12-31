import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quartermaster.ui import hat


@pytest.mark.parametrize("chip", [0, 4, 15])
@pytest.mark.parametrize("previous", [None, "9"])
def test_actual_rp1_is_selected_before_setmode_and_environment_restored(monkeypatch, chip, previous):
    monkeypatch.setattr(hat, "_aio_chip", lambda: chip)
    if previous is None:
        monkeypatch.delenv("RPI_LGPIO_CHIP", raising=False)
    else:
        monkeypatch.setenv("RPI_LGPIO_CHIP", previous)
    gpio = SimpleNamespace(lgpio=Mock(), _chip=None, BCM=11)
    observed = []
    gpio.setmode = lambda mode: observed.append((mode, os.environ["RPI_LGPIO_CHIP"]))
    monkeypatch.setitem(sys.modules, "RPi", SimpleNamespace(GPIO=gpio))
    monkeypatch.setitem(sys.modules, "RPi.GPIO", gpio)
    assert hat._aio_display_gpio() is gpio
    assert observed == [(11, str(chip))]
    assert os.environ.get("RPI_LGPIO_CHIP") == previous


def test_failure_restores_chip_override(monkeypatch):
    monkeypatch.setattr(hat, "_aio_chip", lambda: 15)
    monkeypatch.setenv("RPI_LGPIO_CHIP", "4")
    gpio = SimpleNamespace(lgpio=Mock(), _chip=None, BCM=11, setmode=Mock(side_effect=OSError("denied")))
    monkeypatch.setitem(sys.modules, "RPi", SimpleNamespace(GPIO=gpio))
    monkeypatch.setitem(sys.modules, "RPi.GPIO", gpio)
    with pytest.raises(OSError, match="denied"):
        hat._aio_display_gpio()
    assert os.environ["RPI_LGPIO_CHIP"] == "4"


@pytest.mark.parametrize("name,label,allowed", [("gpiochip15", "pinctrl-rp1", True),
                                              ("gpiochip4", "pinctrl-rp1", False),
                                              ("gpiochip15", "pinctrl-bcm2711", False)])
def test_existing_handle_is_verified_before_mode(monkeypatch, name, label, allowed):
    monkeypatch.setattr(hat, "_aio_chip", lambda: 15)
    # lgpio documents four fields: status, line count, name, label.
    gpio = SimpleNamespace(lgpio=SimpleNamespace(gpio_get_chip_info=Mock(return_value=[0, 54, name, label])),
                           _chip=201, BCM=11, setmode=Mock())
    monkeypatch.setitem(sys.modules, "RPi", SimpleNamespace(GPIO=gpio))
    monkeypatch.setitem(sys.modules, "RPi.GPIO", gpio)
    if allowed:
        assert hat._aio_display_gpio() is gpio
        gpio.setmode.assert_called_once_with(11)
    else:
        with pytest.raises(OSError, match="different controller"):
            hat._aio_display_gpio()
        gpio.setmode.assert_not_called()


def test_old_rpi_gpio_is_refused(monkeypatch):
    monkeypatch.setattr(hat, "_aio_chip", lambda: 15)
    gpio = SimpleNamespace(BCM=11, setmode=Mock())
    monkeypatch.setitem(sys.modules, "RPi", SimpleNamespace(GPIO=gpio))
    monkeypatch.setitem(sys.modules, "RPi.GPIO", gpio)
    with pytest.raises(OSError, match="python3-rpi-lgpio"):
        hat._aio_display_gpio()
    gpio.setmode.assert_not_called()


@pytest.mark.parametrize("existing_handle", [None, 17])
def test_dependency_failure_closes_only_a_fresh_gpio_handle(monkeypatch, existing_handle):
    gpio = SimpleNamespace(_chip=existing_handle, cleanup=Mock())
    monkeypatch.setitem(sys.modules, "RPi", SimpleNamespace(GPIO=gpio))
    monkeypatch.setitem(sys.modules, "RPi.GPIO", gpio)
    monkeypatch.setitem(sys.modules, "spidev", None)

    def open_gpio():
        gpio._chip = 17
        return gpio

    monkeypatch.setattr(hat, "_aio_display_gpio", open_gpio)
    with pytest.raises(OSError, match="spidev"):
        hat.HatDisplay("st7735-128", wiring=SimpleNamespace(ready=True))
    if existing_handle is None:
        gpio.cleanup.assert_called_once_with()
    else:
        gpio.cleanup.assert_not_called()
