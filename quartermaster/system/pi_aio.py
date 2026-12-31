"""Explicit DIY profile for the HackerGadgets Raspberry Pi AIO HAT.

The unmodified Waveshare HATs conflict electrically with the AIO HAT. This
profile describes an isolated display interposer, not software pin remapping
for a directly stacked HAT. Loading a configuration never opens GPIO, SPI,
UART or I2C, changes boot configuration, or starts a receiver.
"""

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
from types import MappingProxyType


PROFILES = ("st7735-128", "st7789-240")
MODEL = Path("/proc/device-tree/model")
DEV = Path("/dev")
DEFAULT_CONFIG = Path("/etc/quartermaster/pi-aio.json")
WIRING = "isolated-waveshare-v1"
REQUIRED_SWITCHES_OFF = (2, 4, 5, 6)
DISPLAY_PINS = MappingProxyType({"dc": 4, "rst": 27, "backlight": 12})
BUTTONS = MappingProxyType({6: "UP", 17: "DOWN", 5: "LEFT", 22: "RIGHT", 13: "ENTER",
                            23: "ENTER", 7: "ESC", 16: "HAT_HOME"})
STICK = (6, 17, 5, 22)
HOME_PIN = 16
SPI_PORT, SPI_DEVICE = 0, 0
GPS_DEVICE, GPS_BAUD = "/dev/ttyAMA0", 9600
LORA_SPI = "/dev/spidev1.0"
LORA_PINS = MappingProxyType({"nss": 18, "busy": 24, "reset": 25, "irq": 26,
                             "sck": 21, "mosi": 20, "miso": 19})
# The vendor's Meshtastic DIO3_TCXO_VOLTAGE:true means 1800 mV in its parser.
# It is a board profile value, not the Cardputer LoRa Cap's 3.0 V setting.
TCXO_VOLTAGE = 1.8
TCXO_VOLTAGES = (1.6, 1.7, 1.8, 2.2, 2.4, 2.7, 3.0, 3.3)
MAX_CONFIG_BYTES = 16384
_FIELDS = {"selected", "wiring", "wiring_confirmed", "switches_off", "tcxo_voltage"}
_MODEL = re.compile(r"Raspberry Pi 5(?: Model B)?(?: Rev [0-9.]+)?\Z")


@dataclass(frozen=True)
class Assessment:
    """A cached configuration assessment, never evidence of live reception."""

    selected: bool = False
    available: bool = False
    ready: bool = False
    code: str = "disabled"
    reason: str = "Pi AIO is disabled"
    tcxo_voltage: float | None = None

    @property
    def lora_ready(self):
        return self.ready and self.tcxo_voltage is not None

    def status(self):
        return {"title": "HG Pi AIO", "detail": self.reason,
                "selected": self.selected, "ready": self.ready,
                "lora_ready": self.lora_ready}


def _model_supported(model):
    try:
        name = Path(model).read_text(encoding="ascii").rstrip("\x00\n\r")
    except (OSError, UnicodeError):
        return False
    return _MODEL.fullmatch(name) is not None


def supported(profile, *, model=MODEL):
    """Check the real device-tree board name, not a display-selection alias."""
    return profile in PROFILES and _model_supported(model)


def evaluate(profile, *, selected=False, wiring="stock", wiring_confirmed=False,
             switches_off=(), tcxo_voltage=TCXO_VOLTAGE, model=MODEL, dev=DEV):
    """Validate an explicit setup before the display can claim any GPIO.

    Invalid selected configurations raise instead of falling back to unsafe
    stock Waveshare pins. Missing SPI/GPS devices are reported by the existing
    individual receivers; SPI0 CE1 must be absent because GPIO7 is a button.
    A returned ``ready`` describes configuration only, not electrical or RF
    acceptance. The operator must have fitted and checked the interposer.
    """
    if type(selected) is not bool:
        raise ValueError("Pi AIO selected must be true or false")
    if not selected:
        return Assessment()
    if profile not in PROFILES:
        raise ValueError("Pi AIO requires a DIY Waveshare display profile")
    if not _model_supported(model):
        raise ValueError("Pi AIO requires Raspberry Pi 5 hardware")
    if wiring != WIRING or wiring_confirmed is not True:
        raise ValueError("Pi AIO needs the isolated Waveshare wiring; a directly stacked display conflicts")
    if not isinstance(switches_off, (list, tuple)) or any(
            type(switch) is not int or not 1 <= switch <= 6 for switch in switches_off):
        raise ValueError("Pi AIO switches_off must list SW1 positions as integers")
    if len(set(switches_off)) != len(switches_off):
        raise ValueError("Pi AIO switches_off contains duplicate positions")
    if not set(REQUIRED_SWITCHES_OFF).issubset(switches_off):
        raise ValueError("Pi AIO needs SW1-2, SW1-4, SW1-5 and SW1-6 OFF")
    if tcxo_voltage is not None and (type(tcxo_voltage) not in (int, float)
                                    or not math.isfinite(tcxo_voltage)
                                    or tcxo_voltage not in TCXO_VOLTAGES):
        raise ValueError("Pi AIO TCXO voltage must be an SX1262 voltage or null")
    # On kernels with two SPI0 chip selects this node normally owns GPIO7.
    # Do not start a button reader on a chip-select line. Actual line ownership
    # is additionally enforced by the GPIO implementation when opened.
    for node, control in (("spidev0.1", "Escape"), ("spidev1.1", "Down"), ("spidev1.2", "Home")):
        if (Path(dev) / node).exists():
            raise ValueError("Pi AIO needs SPI0/SPI1 single-CS; %s conflicts with the %s button" % (node, control))
    reason = "Isolated display configured; receiver tests required"
    if tcxo_voltage is None:
        reason = "Isolated display configured; LoRa TCXO voltage is unset"
    return Assessment(True, True, True, "configured", reason,
                      None if tcxo_voltage is None else float(tcxo_voltage))


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate Pi AIO configuration key: %s" % key)
        result[key] = value
    return result


def load(path=DEFAULT_CONFIG, profile="", *, model=MODEL, dev=DEV):
    """Load a small explicit configuration file; absence leaves AIO disabled."""
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(MAX_CONFIG_BYTES + 1)
    except FileNotFoundError:
        return Assessment()
    except OSError as exc:
        raise ValueError("Cannot read Pi AIO configuration: %s" % exc) from exc
    if len(data) > MAX_CONFIG_BYTES:
        raise ValueError("Pi AIO configuration is too large")
    try:
        config = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid Pi AIO JSON configuration") from exc
    if not isinstance(config, dict):
        raise ValueError("Pi AIO configuration must be a JSON object")
    unknown = set(config) - _FIELDS
    if unknown:
        raise ValueError("Unknown Pi AIO configuration fields: %s" % ", ".join(sorted(unknown)))
    return evaluate(profile, model=model, dev=dev, **config)
