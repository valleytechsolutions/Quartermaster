"""Display and controls on Waveshare's 1.44-inch and 1.3-inch Raspberry Pi LCD HATs."""

import os
import select
import socket
import threading
from contextlib import ExitStack
from functools import partial
from pathlib import Path

from quartermaster.ui.keys import EvdevInput, Key
from quartermaster.ui import orientation


# BCM numbers. Both HATs have the same joystick and three active-low buttons.
BUTTONS = {6: "UP", 19: "DOWN", 5: "LEFT", 26: "RIGHT", 13: "ENTER",
           21: "ENTER", 20: "ESC", 16: "HAT_HOME"}
STICK = (6, 19, 5, 26)
HELD = 0x80
HOME_PIN = 16
ACTION_HOLD = 0.6
_AIO_STARTUP_LOCK = threading.Lock()


def _aio_chip():
    """Resolve RP1 by its label; Pi 5 gpiochip numbers differ between kernels."""
    import gpiod
    from quartermaster.lora.sx1262 import _rp1_chip
    return int(_rp1_chip(gpiod, Path("/dev")).name.removeprefix("gpiochip"))


def _aio_display_gpio():
    """Select rpi-lgpio's RP1 handle before any display GPIO is claimed."""
    chip = _aio_chip()
    with _AIO_STARTUP_LOCK:
        previous = os.environ.get("RPI_LGPIO_CHIP")
        os.environ["RPI_LGPIO_CHIP"] = str(chip)
        try:
            import RPi.GPIO as gpio
            if "lgpio" not in vars(gpio) or "_chip" not in vars(gpio):
                raise OSError("Pi AIO display requires python3-rpi-lgpio")
            if gpio._chip is not None:
                info = gpio.lgpio.gpio_get_chip_info(gpio._chip)
                if not isinstance(info, (list, tuple)) or len(info) != 4 or \
                        info[0] != 0 or tuple(info[2:]) != ("gpiochip%d" % chip, "pinctrl-rp1"):
                    raise OSError("Display GPIO is already open on a different controller")
            gpio.setmode(gpio.BCM)
            return gpio
        finally:
            if previous is None:
                os.environ.pop("RPI_LGPIO_CHIP", None)
            else:
                os.environ["RPI_LGPIO_CHIP"] = previous


class HatDisplay:
    def __init__(self, profile, *, wiring=None):
        if profile not in ("st7735-128", "st7789-240"):
            raise ValueError("Unknown Waveshare display profile: %s" % profile)
        self.profile = profile
        self.rotation = 0
        self._last = None
        pins = {"dc": 25, "rst": 27, "backlight": 24}
        if wiring is not None:
            from quartermaster.system.pi_aio import DISPLAY_PINS
            if not wiring.ready:
                raise ValueError("AIO display wiring has not been validated")
            pins = DISPLAY_PINS
        acquired_gpio = None
        try:
            import RPi.GPIO as gpio
            if wiring is not None:
                fresh = vars(gpio).get("_chip") is None
                gpio = _aio_display_gpio()
                if fresh and type(vars(gpio).get("_chip")) is int:
                    acquired_gpio = (gpio, gpio._chip)
            from spidev import SpiDev
            from luma.core.interface.serial import spi
            from luma.lcd.device import st7735, st7789

            with ExitStack() as opened:
                self._resources = opened
                gpio.setmode(gpio.BCM)
                # Scope cleanup to the display; the button reader owns different pins.
                opened.callback(gpio.cleanup, [pins["dc"], pins["rst"], pins["backlight"]])
                bus = SpiDev()
                opened.callback(bus.close)
                small = profile == "st7735-128"
                serial = spi(spi=bus, gpio=gpio, port=0, device=0, gpio_DC=pins["dc"], gpio_RST=pins["rst"],
                             reset_hold_time=0.1, reset_release_time=0.12,
                             bus_speed_hz=8000000 if small else 32000000)
                controller = st7735 if small else st7789
                side = 128 if small else 240
                options = dict(width=side, height=side, gpio=gpio, gpio_LIGHT=pins["backlight"], active_low=False)
                if small:
                    # With the joystick at the left the ST7735S glass starts at column 1, row 2.
                    options.update(h_offset=1, v_offset=2, bgr=True)

                class Panel(controller):
                    # Luma registers this hook before initialization finishes. Use the same
                    # idempotent cleanup as the launcher, even if the controller fails to start.
                    cleanup = staticmethod(self.close)

                self.panel = Panel(serial, **options)
                opened.callback(self.panel.backlight, False)
                self.width, self.height = self.panel.size
                self._resources = opened.pop_all()
        except Exception as exc:
            # During startup no other worker uses RPi.GPIO. If this constructor
            # opened its chip but a dependency/controller then failed, release
            # that handle too. Never close a handle supplied by another owner.
            if acquired_gpio is not None:
                owned, handle = acquired_gpio
                if owned._chip == handle:
                    try:
                        owned.cleanup()
                    except Exception:
                        pass
            raise OSError("Cannot open %s on SPI0 CE0: %s" % (profile, exc)) from exc

    def show(self, img):
        """Send the frame, unless the panel shows it already."""
        if img.size != (self.width, self.height):
            raise ValueError("Expected a native %dx%d frame" % (self.width, self.height))
        frame = img if img.mode == "RGB" else img.convert("RGB")
        data = frame.tobytes()
        if data == self._last:
            return
        self._last = None
        self.panel.display(orientation.frame(frame, self.rotation))
        self._last = data

    def set_rotation(self, angle):
        self.rotation = orientation.checked(angle)
        self._last = None

    def close(self):
        self._resources.close()


class HatInput:
    """Deliver button presses even while a frame is being drawn, alongside USB keyboard events."""

    def __init__(self, *, wiring=None):
        self.rotation = 0
        self.buttons, self.stick, self.home_pin = BUTTONS, STICK, HOME_PIN
        if wiring is not None:
            from quartermaster.system import pi_aio
            if not wiring.ready:
                raise ValueError("AIO control wiring has not been validated")
            self.buttons, self.stick, self.home_pin = pi_aio.BUTTONS, pi_aio.STICK, pi_aio.HOME_PIN
        try:
            from gpiozero import Button, DigitalInputDevice

            with ExitStack() as opened:
                options = {}
                if wiring is not None:
                    from gpiozero.pins.lgpio import LGPIOFactory
                    factory = LGPIOFactory(chip=_aio_chip())
                    opened.callback(factory.close)
                    options["pin_factory"] = factory
                self.keyboard = EvdevInput()
                opened.callback(self.keyboard.close)
                self._read, self._write = socket.socketpair()
                opened.callback(self._read.close)
                opened.callback(self._write.close)
                self._read.setblocking(False)
                self._write.setblocking(False)
                self._home_lock = threading.Lock()
                self._home_pending = False
                for pin in self.buttons:
                    if pin == self.home_pin:
                        button = Button(pin, pull_up=True, bounce_time=0.04, hold_time=ACTION_HOLD, hold_repeat=False,
                                        **options)
                        opened.callback(button.close)
                        button.when_activated = self._home_down
                        button.when_held = partial(self._home_finish, True)
                        button.when_deactivated = partial(self._home_finish, False)
                        continue
                    elif pin in self.stick:
                        button = Button(pin, pull_up=True, bounce_time=0.04, hold_time=0.4, hold_repeat=True, **options)
                        button.when_held = partial(self._pressed, pin | HELD)
                    else:
                        button = DigitalInputDevice(pin, pull_up=True, bounce_time=0.04, **options)
                    opened.callback(button.close)
                    button.when_activated = partial(self._pressed, pin)
                self._resources = opened.pop_all()
        except Exception as exc:
            raise OSError("Cannot open the Waveshare joystick and buttons: %s" % exc) from exc

    def _home_down(self):
        with self._home_lock:
            self._home_pending = True

    def _home_finish(self, held):
        # gpiozero reports hold and release on separate threads. Send just one.
        with self._home_lock:
            if self._home_pending:
                self._home_pending = False
                self._pressed(self.home_pin | HELD if held else self.home_pin)

    def _pressed(self, pin):
        try:
            self._write.send(bytes([pin]))
        except OSError:
            # Input can be discarded when the socket is full or the app is closing.
            pass

    def _read_buttons(self):
        try:
            return self._read.recv(4096)
        except BlockingIOError:
            return b""

    def poll(self, timeout):
        ready, _, _ = select.select([self._read, *self.keyboard.devices], [], [], timeout)
        keys = []
        if self._read in ready:
            ready.remove(self._read)
            keys = [Key("TAB") if pin == (self.home_pin | HELD) else Key(self.buttons[pin & ~HELD], repeat=bool(pin & HELD))
                    for pin in self._read_buttons()]
            keys = [orientation.button(key, self.rotation) for key in keys]
        if ready:
            keys.extend(self.keyboard.poll(0))
        return keys

    def set_rotation(self, angle):
        self.rotation = orientation.checked(angle)

    def flush(self):
        with self._home_lock:
            self._home_pending = False
        while self._read_buttons():
            pass
        self.keyboard.flush()

    def close(self):
        self._resources.close()
