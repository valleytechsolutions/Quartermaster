"""The D+ and D- pins of the CardputerZero's top port as a USB port, for a USB board fitted there.

A Cap LoRa-1262 uses the same two pins as GPIO lines. An existing cap owner keeps
them, and USB activation waits for any running cap probe to release its resources.
Selected or active header USB must not be borrowed by automatic LoRa detection;
the Cap and its driver enforce that ownership before probing.
"""

import threading
import time

from quartermaster.lora import sx1262
from quartermaster.system import hardware

# A switch that fails is tried again by a later sync, this many times in all and this many seconds apart. Choosing
# the setting again, or a change of what the pins are needed for, starts over.
TRIES, RETRY_SECONDS = 3, 5.0


class TopUsb:
    def __init__(self, cap, switch=None, *, reserved=False, clock=time.monotonic):
        self.cap, self.switch, self.clock = cap, switch, clock
        self.reserved = reserved
        self.want = False
        self.on = False             # what the last switch that worked selected
        self.uncertain = False      # a switch failed since, so the pins can be either way
        self._target, self._tries, self._next = None, 0, 0.0
        self.fitted = None          # with LoRa switched off nothing looks for the cap, so one look is made here
        self._probe = None
        self._lock = threading.Lock()

    @property
    def held(self):
        """Wanted, and left off because a Cap LoRa-1262 is fitted."""
        return self.want and not self.on and (self.cap.state == sx1262.FOUND or self.fitted is True)

    def set(self, want):
        with self._lock:
            self.want = bool(want)
            self._target = None
        self.sync()

    def sync(self):
        """Called when the setting changes and every time the cap is looked at."""
        if self.reserved or not getattr(self.cap, "cardputer", True):
            return
        with self._lock:
            # Switching LoRa Off can change its state before its current probe
            # releases GPIO/SPI. Never enable USB over that still-live owner.
            probe = getattr(self.cap, "_thread", None)
            if self.want and probe is not None and probe.is_alive():
                return
            state = self.cap.state
            if not self.want:
                target = False
            elif state == sx1262.CHECKING:
                return
            elif state == sx1262.FOUND:
                target = False
            elif state == sx1262.OFF and getattr(self.cap, "cardputer", True):
                if self.fitted is None:
                    if self._probe is None:
                        self._probe = threading.Thread(target=self._look, daemon=True, name="top-usb")
                        self._probe.start()
                    return
                target = not self.fitted
            else:
                target = True
            if target != self.on or self.uncertain:
                self._apply(target)

    def _apply(self, target):
        """Switch the pins under self._lock, and remember the new route only when that worked."""
        now = self.clock()
        if target != self._target:
            self._target, self._tries, self._next = target, 0, now
        if self._tries >= TRIES or now < self._next:
            return
        self._tries += 1
        self._next = now + RETRY_SECONDS
        self.uncertain = True
        if (self.switch or hardware.set_top_usb)(target) is not False:
            self.on, self.uncertain = target, False

    def _look(self):
        fitted = False
        try:
            radio = self.cap.radio()
            try:
                radio.open()
                fitted = True
            finally:
                radio.close()
        except Exception:
            fitted = False
        self.fitted = fitted
        self.sync()

    def wait(self, seconds):
        if self._probe is not None:
            self._probe.join(seconds)
