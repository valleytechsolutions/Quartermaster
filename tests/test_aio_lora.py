"""AIO radio ownership, safe activation and receive-only behavior on both libgpiod APIs."""

import errno
import sys
import threading
from types import SimpleNamespace

import pytest

from quartermaster.lora import radios, sx1262
from tests.test_lora import Chip, US


class AioChip(Chip):
    def __init__(self, monkeypatch, tmp_path, *, version=2, labels=None, claim_error=None, spi_error=None):
        super().__init__(monkeypatch, tmp_path)
        self.mux.write_text("1")  # DIY AIO must leave unrelated Cardputer controls alone.
        self.root = tmp_path / "dev"
        self.root.mkdir()
        self.spi_path = self.root / "spidev1.0"
        self.spi_path.touch()
        labels = labels or {"gpiochip0": "gpio-brcmstb@107d508500", "gpiochip15": "pinctrl-rp1"}
        for name in labels:
            (self.root / name).touch()
        self.claims, self.gpio_closed, self.resets, self.opened_spi = [], [], [], []
        chip = self

        class Lines:
            def get_value(self, pin):
                return bool(chip.busy) if pin == 24 else bool(pin == 26 and chip.irq & chip.dio_mask)

            def reconfigure_lines(self, config):
                chip.resets.append(config)

            def set_value(self, pin, value):
                chip.resets.append((pin, value))

            def release(self):
                chip.released += 1

        class Line:
            def __init__(self, pin):
                self.pin = pin

            def request(self, **kwargs):
                if claim_error and self.pin == claim_error[0]:
                    raise claim_error[1]
                chip.claims.append(self.pin)

            def get_value(self):
                return Lines().get_value(self.pin)

            def set_direction_output(self, value):
                chip.resets.append((self.pin, value))

            def set_direction_input(self):
                chip.resets.append((self.pin, "input"))

            def set_value(self, value):
                chip.resets.append((self.pin, value))

            def release(self):
                chip.released += 1

        class GpioChip:
            def __init__(self, path):
                self.path = path

            def get_info(self):
                return SimpleNamespace(label=labels[self.path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]], num_lines=54)

            def label(self):
                return labels[self.path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]]

            def num_lines(self):
                return 54

            def get_line(self, pin):
                assert self.label() == "pinctrl-rp1"
                return Line(pin)

            def close(self):
                chip.gpio_closed.append(self.path)

        def request_lines(path, **kwargs):
            assert path.endswith("gpiochip15"), "never assume RP1 is chip 0 or 4"
            if claim_error:
                raise claim_error[1]
            chip.claims.extend(next(iter(kwargs["config"])))
            return Lines()

        gpio = SimpleNamespace(Chip=GpioChip, LINE_REQ_DIR_IN="in")
        if version == 2:
            gpio.request_lines = request_lines
            gpio.LineSettings = lambda **kwargs: kwargs
            gpio.line = SimpleNamespace(Direction=SimpleNamespace(INPUT="in", OUTPUT="out"),
                                        Value=SimpleNamespace(ACTIVE=True, INACTIVE=False))
        else:
            del GpioChip.get_info
        monkeypatch.setitem(sys.modules, "gpiod", gpio)
        # The AIO never needs the Cardputer's antenna expander or SMBus dependency.
        monkeypatch.setitem(sys.modules, "smbus", None)
        monkeypatch.setitem(sys.modules, "smbus2", None)

        class Spi:
            def open(self, bus, device):
                chip.opened_spi.append((bus, device))
                if spi_error:
                    raise spi_error

            def xfer2(self, data):
                return chip.transfer(data)

            def close(self):
                chip.spi_closed += 1

        monkeypatch.setitem(sys.modules, "spidev", SimpleNamespace(SpiDev=Spi))

    def radio(self, **kwargs):
        return sx1262.AioRadio(enabled=True, wiring_ready=True, tcxo_voltage=1.8,
                               spi=self.spi_path, gpio_root=self.root, **kwargs)


@pytest.mark.parametrize("kwargs", [{}, {"enabled": True}, {"enabled": True, "wiring_ready": True},
                                    {"enabled": True, "wiring_ready": True, "tcxo_voltage": True},
                                    {"enabled": True, "wiring_ready": True, "tcxo_voltage": 1.0},
                                    {"enabled": True, "wiring_ready": True, "tcxo_voltage": float("nan")}])
def test_unconfirmed_aio_setup_never_imports_or_opens_hardware(tmp_path, monkeypatch, kwargs):
    spi = tmp_path / "spidev1.0"
    spi.touch()
    monkeypatch.setitem(sys.modules, "gpiod", None)
    monkeypatch.setitem(sys.modules, "spidev", None)
    radio = sx1262.AioRadio(spi=spi, **kwargs)
    with pytest.raises(sx1262.RadioError, match="absent"):
        radio.open()
    cap = sx1262.AioCap(spi=spi, **kwargs)
    cap.start()
    assert cap.state == sx1262.ABSENT and not cap.found and cap._thread is None
    assert not cap.look_again() and cap.setup_reason


@pytest.mark.parametrize("version", [1, 2])
def test_aio_receives_on_spi1_and_rp1_without_touching_cardputer_or_gps(monkeypatch, tmp_path, version):
    chip = AioChip(monkeypatch, tmp_path, version=version)
    radio = chip.radio().open(US[0])
    assert chip.opened_spi == [(1, 0)] and set(chip.claims) == {24, 25, 26}
    assert radio._spi.mode == 0 and radio._spi.max_speed_hz == 1_000_000
    assert b"\x97\x02\x00\x01\x40" in chip.frames and b"\x9d\x01" in chip.frames
    assert chip.supply.read_text() == "0" and chip.mux.read_text() == "1" and chip.bus_closed == 0
    assert chip.expander == {0x01: 0xA2, 0x03: 0x40, 0x05: 0xC0, 0x07: 0x0F}
    assert not set(chip.claims) & {14, 15, 6, 16, 22, 23}, "GPS, RTC and display controls stay independent"
    chip.packet, chip.irq = b"test AIO packet", 0x0002
    assert radio.receive(0) == (b"test AIO packet", -88.5, -2.5, True)
    radio.tune(US[1])
    radio.close()
    radio.close()
    assert chip.spi_closed == 1 and chip.released == (1 if version == 2 else 3)
    assert chip.frames[-1] == b"\x80\x00" and chip.mode == "standby"


@pytest.mark.parametrize("labels", [{"gpiochip0": "gpio-brcmstb"},
                                   {"gpiochip0": "pinctrl-rp1", "gpiochip15": "pinctrl-rp1"}])
def test_missing_or_ambiguous_rp1_never_claims_lines(monkeypatch, tmp_path, labels):
    chip = AioChip(monkeypatch, tmp_path, labels=labels)
    with pytest.raises(sx1262.RadioError, match="absent"):
        chip.radio().open()
    assert chip.claims == [] and chip.opened_spi == [] and chip.resets == []
    assert len(chip.gpio_closed) == len(labels)


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("fault, expected", [(PermissionError(errno.EACCES, "denied"), sx1262.DENIED),
                                            (OSError(errno.EBUSY, "owned"), sx1262.BUSY_ELSEWHERE)])
def test_gpio_ownership_errors_do_not_reset_radio_or_open_spi(monkeypatch, tmp_path, version, fault, expected):
    chip = AioChip(monkeypatch, tmp_path, version=version, claim_error=(24, fault))
    with pytest.raises(sx1262.RadioError, match=expected):
        chip.radio().open()
    assert chip.opened_spi == [] and chip.resets == []
    assert chip.released == (1 if version == 1 else 0), "partial v1 claims are released"


def test_spi_open_failure_releases_gpio_without_reset(monkeypatch, tmp_path):
    chip = AioChip(monkeypatch, tmp_path, spi_error=PermissionError(errno.EACCES, "denied"))
    with pytest.raises(sx1262.RadioError, match="denied"):
        chip.radio().open()
    assert chip.released == 1 and chip.spi_closed == 1 and chip.resets == [] and chip.frames == []


def test_failed_wake_releases_every_claim(monkeypatch, tmp_path):
    chip = AioChip(monkeypatch, tmp_path)
    chip.tx_result = "dead"
    radio = chip.radio()
    with pytest.raises(sx1262.RadioError, match="absent"):
        radio.open()
    assert radio._resources is None and chip.released == chip.spi_closed == 1
    radio.close()
    assert chip.released == chip.spi_closed == 1


def test_aio_transmit_remains_refused_even_if_send_setting_is_enabled(monkeypatch, tmp_path):
    chip = AioChip(monkeypatch, tmp_path)
    radio = chip.radio().open(US[0])
    before = list(chip.frames)
    with pytest.raises(sx1262.TxRefused, match="receive-only"):
        radio.transmit(b"hello", US[0], 10)
    radio._tx_window = True
    for opcode in sx1262.TX_COMMANDS:
        with pytest.raises(sx1262.RadioError):
            radio._command(opcode)
    assert chip.frames == before and radio.receive_only
    radio.close()


def test_aio_presence_closes_probe_then_gives_listener_fresh_native_radio(monkeypatch, tmp_path):
    chip = AioChip(monkeypatch, tmp_path)
    cap = sx1262.AioCap(enabled=True, wiring_ready=True, tcxo_voltage=1.8,
                         spi=chip.spi_path, gpio_root=chip.root)
    cap.start()
    cap.wait(2)
    assert cap.found and chip.released == chip.spi_closed == 1
    either = radios.Lora(cap, find=lambda: [], usb_supported=True)
    assert either.label == "AIO LoRa" and not either.cardputer and either.receive_only
    # A failed presence read must not turn the explicitly selected native HAT into a USB-only host.
    cap.state = sx1262.ABSENT
    radio = either.radio()
    assert isinstance(radio, sx1262.AioRadio)
    radio.open(US[0])
    assert either.found
    radio.close()


def test_switching_aio_off_then_on_starts_a_fresh_probe(monkeypatch, tmp_path):
    chip = AioChip(monkeypatch, tmp_path)
    cap = sx1262.AioCap(enabled=True, wiring_ready=True, tcxo_voltage=1.8,
                         spi=chip.spi_path, gpio_root=chip.root)
    cap.start()
    cap.wait(2)
    assert cap.found
    cap.start(False)
    assert cap.state == sx1262.OFF and not cap.look_again()
    cap.start(True)
    cap.wait(2)
    assert cap.found and chip.spi_closed == 2


def test_switching_off_during_probe_keeps_the_off_status(tmp_path):
    entered, release = threading.Event(), threading.Event()
    closed = []

    class SlowRadio:
        def __init__(self, **kwargs):
            pass

        def open(self):
            entered.set()
            assert release.wait(2)

        def close(self):
            closed.append(True)

    spi = tmp_path / "spidev1.0"
    spi.touch()
    cap = sx1262.AioCap(enabled=True, wiring_ready=True, tcxo_voltage=1.8, spi=spi, radio=SlowRadio)
    cap.start()
    try:
        assert entered.wait(2)
        cap.start(False)
    finally:
        release.set()
        cap.wait(2)
    assert cap.state == sx1262.OFF and not cap.found and closed == [True]
