"""The sound of a fox hunt: short beeps that come faster and higher the closer the hunted device is.

The cadence follows the two fox hunts Quartermaster learned from. POOM's Fox Hunt (MIT, THE POOM) gives each heat
level its own beep rate and pitch; ChimeraBLE by Matthew Kukanich (GPL-3.0) glides the rate and pitch with the
signal, like a Geiger counter. Here every level has its own rate and pitch and the signal glides between them, so
a step closer is heard at once and a new level is heard as a new sound.

One aplay stays open for the whole hunt and is fed raw samples a few hundredths of a second ahead of the speaker,
so a beep lands on time without starting a new process for each one.
"""

import importlib.util
import math
import shutil
import subprocess
import threading
import time

RATE = 22050
CHUNK = 0.02
LEAD = 0.06
BEEP_SECONDS = 0.03
VOLUMES = {"high": 0.75, "medium": 0.45, "low": 0.22, "off": 0.0}
ORDER = ("medium", "high", "low", "off")
RETRY_SECONDS = 5.0
# Per heat level, from very cold to holy moly: (seconds between beeps, pitch in Hz).
CADENCE = ((1.5, 1000), (1.1, 1250), (0.8, 1500), (0.56, 1800), (0.36, 2150), (0.2, 2550), (0.085, 3000))
HOLY_PITCHES = (3000, 3400)
# Within HOLY MOLY! the beeps keep closing in, to nearly a steady tone and a step higher almost touching it.
CLOSEST_GAP, CLOSEST_RISE = 0.04, 500
FLOURISH = (2400, 2900, 3400, 3900)


def beep_plan(level, within=0.0):
    """(seconds between beeps, pitch) for a heat level and how far through that level the signal is, 0 to 1."""
    level = max(0, min(len(CADENCE) - 1, int(level)))
    within = max(0.0, min(1.0, within))
    gap, pitch = CADENCE[level]
    if level + 1 < len(CADENCE):
        next_gap, next_pitch = CADENCE[level + 1]
        gap = gap * (next_gap / gap) ** (0.6 * within)
        pitch = pitch + (next_pitch - pitch) * 0.6 * within
    else:
        gap = gap * (CLOSEST_GAP / gap) ** within
        pitch = pitch + CLOSEST_RISE * within
    return gap, pitch


def blip(pitch, seconds=BEEP_SECONDS, level=1.0, rate=RATE):
    """One beep as floats from -1 to 1: a sine with a little of its octave, so a small speaker still sounds clear,
    and soft edges so it never clicks."""
    import numpy as np
    n = max(1, int(rate * seconds))
    angle = 2 * math.pi * pitch * np.arange(n) / rate
    wave = (np.sin(angle) + 0.25 * np.sin(2 * angle)) / 1.25
    fade = max(1, min(int(rate * 0.004), n // 2))
    ramp = np.arange(n)
    return wave * np.minimum(1.0, np.minimum(ramp / fade, (n - ramp) / fade)) * level


class Score:
    """When each beep falls and how it sounds, from the latest heat. Pure timing, so it can be tested without
    sound: `due(now)` returns the beeps to start now as (pitch, seconds)."""

    def __init__(self):
        self.level, self.within, self.live = 0, 0.0, False
        self.last_at = None
        self.beat = 0
        self.flourish = False

    def set(self, level, within, live):
        if live and level == len(CADENCE) - 1 and (not self.live or self.level < level):
            self.flourish = True
        self.level, self.within, self.live = level, within, live

    def due(self, now):
        """The beeps that start now. The gap is that of the heat now, so a sudden step closer is heard at once."""
        if not self.live:
            self.last_at = None
            return []
        if self.flourish:
            self.flourish = False
            self.last_at = now + 0.3
            return [(pitch, 0.05, 0.065 * i) for i, pitch in enumerate(FLOURISH)]
        gap, pitch = beep_plan(self.level, self.within)
        if self.last_at is not None and now - self.last_at < gap:
            return []
        if self.level == len(CADENCE) - 1:
            pitch = HOLY_PITCHES[self.beat % 2] + CLOSEST_RISE * max(0.0, min(1.0, self.within))
        self.beat += 1
        self.last_at = now if self.last_at is None or now - self.last_at > gap + CHUNK else self.last_at + gap
        return [(pitch, BEEP_SECONDS, 0.0)]


class FoxSound:
    """Plays the score through one long-running aplay. Missing numpy, aplay or a speaker leaves it silent."""

    def __init__(self, volume="medium", popen=subprocess.Popen, clock=time.monotonic):
        self.volume = volume if volume in VOLUMES else "medium"
        self.popen, self.clock = popen, clock
        self.score = Score()
        self.command = shutil.which("aplay")
        self.child = None
        self.failed_at = None
        self.started = False
        self.unheard = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._voices = []

    def available(self):
        return bool(self.command) and importlib.util.find_spec("numpy") is not None

    def start(self):
        if self._thread is not None or not self.available():
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="fox-sound")
        self._thread.start()
        return True

    def set(self, level, within, live):
        with self._lock:
            self.score.set(level, within, live)

    def set_volume(self, volume):
        self.volume = volume if volume in VOLUMES else "medium"

    def stop(self):
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
        self._close()

    def _open(self):
        try:
            self.child = self.popen([self.command, "-q", "-t", "raw", "-f", "S16_LE", "-c", "1", "-r", str(RATE),
                                     "-B", "80000"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
            self.unheard = False
            return True
        except OSError:
            self.child, self.failed_at, self.unheard = None, self.clock(), True
            return False

    def _close(self):
        child, self.child = self.child, None
        if child is None:
            return
        try:
            child.stdin.close()
        except (OSError, ValueError, AttributeError):
            pass
        if child.poll() is None:
            try:
                child.terminate()
                child.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    child.kill()
                except OSError:
                    pass

    def _run(self):
        import numpy as np
        written = None
        while not self._stop.is_set():
            now = self.clock()
            if self.child is None or self.child.poll() is not None:
                if self.child is not None:
                    self._close()
                    self.failed_at, self.unheard = now, True
                if self.failed_at is not None and now - self.failed_at < RETRY_SECONDS:
                    self._stop.wait(0.2)
                    continue
                if not self._open():
                    continue
                written = None
            if written is None or written < now:
                written = now
            if written - now >= LEAD:
                self._stop.wait(CHUNK / 2)
                continue
            chunk = self.render(written, CHUNK, np)
            try:
                self.child.stdin.write(chunk)
                self.child.stdin.flush()
            except (OSError, ValueError, AttributeError):
                self._close()
                self.failed_at, self.unheard = now, True
                continue
            written += CHUNK

    def render(self, at, seconds, np=None):
        """The samples from `at` for `seconds`, as signed 16-bit bytes, starting the beeps that fall due."""
        if np is None:
            import numpy as np
        n = int(round(RATE * seconds))
        out = np.zeros(n)
        with self._lock:
            started = self.score.due(at)
        for pitch, length, delay in started:
            self._voices.append([blip(pitch, length), int(RATE * delay)])
        kept = []
        for voice in self._voices:
            samples, offset = voice
            if offset >= n:
                voice[1] = offset - n
                kept.append(voice)
                continue
            take = min(len(samples), n - offset)
            out[offset:offset + take] += samples[:take]
            if take < len(samples):
                kept.append([samples[take:], 0])
        self._voices = kept
        peak = 32767 * VOLUMES.get(self.volume, 0.45)
        return np.clip(out * peak, -32767, 32767).astype("<i2").tobytes()
