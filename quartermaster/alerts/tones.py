"""Alert tones: a small library of synthesized sounds, played one at a time with aplay off every scan thread.

The tone queue rules come from Dragon Detector (MIT, Valleytech Custom Solutions).
"""

from collections import OrderedDict
import errno
import hashlib
import importlib.util
import io
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import wave

RATE = 22050
# Tone volume: how loud each step sounds next to Loud, the most the speaker gives. Heard loudness goes with about the
# 0.6th power of the sound's amplitude, so a step that sounds 45 % as loud plays at 0.45 ** (1 / 0.6) of it.
LOUDNESS = {"high": 1.0, "kinda": 0.70, "medium": 0.45, "low": 0.20, "off": 0.0}
PEAK = 0.95             # the loudest a tone may peak, kept just under full scale so it never clips
VOLUMES = {name: round(PEAK * share ** (1 / 0.6), 4) for name, share in LOUDNESS.items()}
CARDPUTER_VOLUMES = VOLUMES
# What aplay plays at, as up to 1.4.23. Its sound is turned down by the speaker slider, so only the stream that asks
# back what the slider took plays at the levels above.
PLAIN_VOLUMES = {"high": 0.7, "kinda": 0.55, "medium": 0.4, "low": 0.2, "off": 0.0}
# A boosted player that ends this soon after it started could not play: aplay plays from then on.
EARLY_SECONDS = 2.0
REPEAT_SECONDS, EXPIRE_SECONDS = 4.0, 10.0
DISTINCT_EXPIRE_SECONDS, MAX_PENDING = 30.0, 64
PLAY_TIMEOUT = 10.0      # a custom tone can last six seconds; a stuck player must release the speaker
END_TIMEOUT = 0.1
PREEMPT, PREVIEW = 95, 1000
RETRY_SECONDS = (2.0, 10.0, 60.0)
# A speaker slider under 10 % keeps part of its cut: PipeWire takes stream volumes up to 10.
MAX_GAIN, GAIN_SECONDS, GAIN_TIMEOUT = 10.0, 10.0, 2.0


def _seg(f0, f1, ms, kind="sine", level=1.0, curve="lin"):
    return (f0, f1, ms, kind, level, curve)


def _rest(ms):
    return (0, 0, ms, "sine", 0.0, "lin")


C5 = 523.25


TONES = {
    # A police wail, twice: one unbroken sound that climbs fast, slows near the top, holds a moment and falls away.
    "siren": ("Siren", [_seg(750, 1700, 3400, "wail", 1.0, 2)]),
    "yelp": ("Yelp", [_seg(650, 1650, 170, "tri"), _seg(1650, 650, 170, "tri")] * 4),
    "chirp": ("Chirp", [_seg(2000, 3400, 55), _rest(45)] * 3 + [_seg(3300, 1900, 180, curve="exp")]),
    "caw": ("Crow caw", [_seg(495, 365, 270, "caw"), _rest(155), _seg(470, 330, 310, "caw", 0.9)]),
    "shutter": ("Shutter", [_seg(0, 0, 10, "noise"), _rest(45), _seg(0, 0, 14, "noise", 0.8), _rest(70),
                            _seg(700, 2600, 320, "sine", 0.55, "exp")]),
    "ping": ("Ping", [_seg(2093, 2093, 180, "glass"), _seg(2637, 2637, 320, "glass")]),
    "blip": ("Blip", [_seg(880, 880, 50, level=0.55), _rest(35), _seg(1320, 1320, 70, level=0.55)]),
    "scream": ("Scream", [_seg(300, 440, 1700, "scream")]),
    "hilo": ("Hi-lo", [_seg(932, 932, 220, "tri", 0.8), _seg(698, 698, 220, "tri", 0.8)] * 3),
    "sonar": ("Sonar", [_seg(1340, 1318, 520, "decay"), _seg(1318, 1318, 430, "decay", 0.36),
                        _seg(1318, 1318, 380, "decay", 0.13)]),
    "laser": ("Laser", [_seg(3300, 420, 150, "square", 0.5, "exp"), _rest(60)] * 3),
    "owl": ("Owl hoot", [_seg(585, 540, 180, "hoot"), _rest(95), _seg(585, 540, 180, "hoot"), _rest(270),
                         _seg(560, 480, 430, "hoot")]),
    "horn": ("Ship horn", [_seg(185, 185, 1150, "horn")]),
    "whistle": ("Wolf whistle", [_seg(1000, 2350, 250, "sine", 0.8, "exp"), _rest(120),
                                 _seg(1050, 2500, 540, "sine", 0.8, "arc")]),
    "oolala": ("Oo la la", [_seg(294, 349, 430, "voice", 1.0, "oo"), _rest(35), _seg(440, 440, 170, "voice", 1.0, "la"),
                            _rest(25), _seg(392, 349, 520, "voice", 1.0, "la")]),
    "powerup": ("Power up", [_seg(C5, C5, 120, "chip", 1.0, (step, step + 4, step + 7, step + 12))
                             for step in (0, 2, 4, 6)] + [_seg(C5, C5, 240, "chip", 1.0, (12, 16, 19, 24) * 4),
                                                          _seg(C5, C5, 120, "chip", 0.5, (12, 16, 19, 24) * 2)]),
    "arcade": ("Arcade alarm", [_seg(880, 880, 150, "chip", 1.0, (0, 12) * 5),
                                _seg(659.26, 659.26, 150, "chip", 1.0, (0, 12) * 5)] * 4),
    "sprinter": ("Pixel sprint", [_seg(659, 659, 105, "chip", 0.56, (0,)), _rest(38),
                                  _seg(831, 831, 66, "chip", 0.52, (0,)), _rest(18),
                                  _seg(740, 740, 147, "tri", 0.88), _rest(32),
                                  _seg(1109, 1109, 72, "chip", 0.53, (0,)), _rest(22),
                                  _seg(988, 988, 166, "tri", 0.90),
                                  _seg(1245, 1245, 108, "chip", 0.48, (0,))]),
    "boost": ("Bit boost", [_seg(311, 311, 205, "chip", 0.52, (0, 3, 5, 8)),
                            _seg(311, 311, 185, "chip", 0.55, (7, 10, 12, 17, 19)),
                            _rest(38), _seg(311, 311, 94, "chip", 0.55, (19, 22, 24)),
                            _seg(1245, 1245, 165, "decay", 0.9)]),
    "beacon": ("Beacon fanfare", [_seg(370, 370, 145, "brass"), _rest(38), _seg(554, 554, 195, "brass"),
                                  _rest(55), _seg(494, 494, 94, "brass"), _rest(26),
                                  _seg(659, 659, 142, "brass"), _seg(740, 740, 365, "brass")]),
    "wrist": ("Wrist call", [_seg(1180, 1930, 63, level=0.78), _rest(31),
                              _seg(2075, 1820, 85, level=0.74), _rest(143),
                              _seg(965, 1510, 92, level=0.85), _rest(29),
                              _seg(1700, 1330, 158, "decay", 0.93)]),
    "yesohmy": ("Yes! Oh my God!", []),
}
TONES["silent"] = ("Silent", [])
TONES["beep"] = ("Recon beep", [_seg(1760, 1760, 90, level=0.9), _rest(40), _seg(2349, 2349, 120, level=0.9)])
ORDER = ("siren", "yelp", "chirp", "caw", "shutter", "ping", "blip", "scream", "hilo", "sonar", "laser", "owl",
         "horn", "whistle", "oolala", "powerup", "arcade", "sprinter", "boost", "beacon", "wrist", "yesohmy", "silent")
VOWEL = ((820, 120, 1.0), (1220, 140, 0.85), (2650, 200, 0.5), (3500, 260, 0.3))
# Mouth shapes of a singing voice: (center Hz, width Hz, gain) of its first four formants.
VOICE = {"oo": ((380, 160, 1.0), (950, 200, 0.7), (2700, 300, 0.4), (3600, 400, 0.2)),
         "l": ((380, 160, 0.9), (1300, 200, 0.45), (2900, 300, 0.3), (3700, 400, 0.15)),
         "a": ((850, 180, 1.0), (1220, 200, 0.8), (2810, 300, 0.4), (3700, 400, 0.2))}


# Your own sounds: MP3 and WAV files in the tones folder, named "my:" and the file's name without its ending. Copy
# them in, or add one from the phone setup page, which turns an MP3 or WAV into a WAV there. Only the first
# MY_SECONDS are played. An MP3 needs ffmpeg, which plays it once into the tone cache.
MY = "my:"
MY_SECONDS = 6.0
SOUNDS = "tones"        # the folder, next to logs
MY_LIMIT = 20
MY_BYTES = 4 * 1024 * 1024
MY_ENDINGS = (".wav", ".mp3")       # a WAV wins over an MP3 of the same name
# A name copied in by hand may hold any letters but no slashes, and may not start with a dot (a hidden file).
MY_NAME = re.compile(r"[^\x00-\x1f/\\.][^\x00-\x1f/\\]{0,47}")
_folder = None
_ffmpeg = []


def use_folder(folder):
    """Where your own sounds are: the app's tones folder."""
    global _folder
    _folder = Path(folder) if folder else None


def ffmpeg():
    """The ffmpeg that turns an MP3 into samples, looked for once, or None."""
    if not _ffmpeg:
        _ffmpeg.append(shutil.which("ffmpeg"))
    return _ffmpeg[0]


def my_name(text):
    """A file name made from what was typed, or "": letters, digits, spaces, dots, dashes and underscores."""
    if not isinstance(text, str) or "/" in text or "\\" in text or text.startswith("."):
        return ""
    text = re.sub(r"[^A-Za-z0-9 _.-]+", "", text).strip(" ._-")[:32].strip()
    return text if MY_NAME.fullmatch(text) else ""


def my_files(where=None):
    """Your own sounds' files by name, at most MY_LIMIT, in the tones folder or where. An MP3 counts only when
    ffmpeg can play it."""
    where = Path(where) if where else _folder
    if where is None:
        return {}
    endings = MY_ENDINGS if ffmpeg() else MY_ENDINGS[:1]
    found = {}
    try:
        if where.is_symlink():
            return {}
        with os.scandir(where) as entries:
            for entry in entries:
                path = Path(entry.path)
                ending, stem = path.suffix.lower(), path.stem
                if ending not in endings or not MY_NAME.fullmatch(stem) or not entry.is_file(follow_symlinks=False):
                    continue
                try:
                    size = entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
                if not 0 < size <= MY_BYTES:
                    continue
                kept = found.get(stem)
                if kept is None or endings.index(ending) < endings.index(kept.suffix.lower()):
                    found[stem] = path
                    if len(found) > MY_LIMIT:
                        del found[max(found, key=lambda name: (name.lower(), name))]
    except OSError:
        return {}
    return dict(sorted(found.items(), key=lambda item: (item[0].lower(), item[0])))



def my_path(tone):
    """The file of one of your sounds, or None when tone is not one, or its file is gone."""
    if _folder is None or not isinstance(tone, str) or not tone.startswith(MY):
        return None
    stem = tone[len(MY):]
    return my_files().get(stem) if MY_NAME.fullmatch(stem) else None


def remove_sound(tone, where=None):
    """Remove the preferred file for this sound. Another local format may still be available."""
    if not known(tone) or not tone.startswith(MY):
        return False, "Unknown sound."
    stem = tone[len(MY):]
    path = my_files(where).get(stem)
    if path is None:
        return False, "The sound file is unavailable."
    try:
        path.unlink()
        with os.scandir(path.parent) as entries:
            for entry in entries:
                other = Path(entry.name)
                if other.stem == stem and other.suffix.lower() in MY_ENDINGS and entry.is_file(follow_symlinks=False):
                    return False, "Removed %s. Another file for this sound remains." % path.name
    except OSError:
        return False, "Could not finish deleting the sound."
    return True, "Deleted %s." % stem


def my_tones():
    """Your own sounds, by name, in order."""
    return tuple(MY + stem for stem in my_files())


def known(tone):
    """Accept saved sound IDs without touching storage on a scan or UI event."""
    return isinstance(tone, str) and (tone in TONES or
                                      tone.startswith(MY) and bool(MY_NAME.fullmatch(tone[len(MY):])))


def _file_bytes(path):
    """Read a bounded, regular local sound. Never follow a link or wait on a device or FIFO."""
    path = Path(path)
    if path.is_symlink() or path.parent.is_symlink() or path.suffix.lower() not in MY_ENDINGS:
        raise ValueError("not a local sound file")
    try:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        if os.open in os.supports_dir_fd:
            parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                descriptor = os.open(path.name, flags, dir_fd=parent)
            finally:
                os.close(parent)
        else:
            descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MY_BYTES:
                raise ValueError("not a supported sound file")
            data = stream.read(MY_BYTES + 1)
            if len(data) > MY_BYTES:
                raise ValueError("sound file is too large")
            return data
    except OSError as error:
        raise ValueError("could not read the sound file") from error


def read_sound(path):
    """Decode only the selected local bytes. MP3 decoding is optional."""
    path = Path(path)
    return _decode_file(path, _file_bytes(path))


def _decode_file(path, data):
    if path.suffix.lower() == ".wav":
        return read_wav(data)
    command = ffmpeg()
    if command is None:
        raise ValueError("an MP3 needs ffmpeg")
    try:
        done = subprocess.run([command, "-nostdin", "-v", "error", "-protocol_whitelist", "pipe",
                               "-f", "mp3", "-i", "pipe:0", "-t", "%g" % MY_SECONDS,
                               "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1"],
                              input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("ffmpeg could not play it") from error
    if done.returncode or not 0 < len(done.stdout) <= int(RATE * MY_SECONDS) * 2 or len(done.stdout) % 2:
        raise ValueError("ffmpeg could not play it")
    import numpy as np
    return _normalize(np.frombuffer(done.stdout, dtype="<i2").astype(np.float32))


def choices():
    """Every tone to pick from, in order: the built-in ones, then your own, then Silent."""
    return ORDER[:-1] + my_tones() + ORDER[-1:]


def name(tone):
    if isinstance(tone, str) and tone.startswith(MY):
        return tone[len(MY):]
    return TONES.get(tone, ("?",))[0]


def read_wav(source):
    """A WAV file (a path or bytes) as samples from -1 to 1 at RATE, one channel, at most MY_SECONDS, the loudest
    sample at 1. Raises ValueError for anything that is not a short uncompressed WAV."""
    import numpy as np
    if not isinstance(source, (bytes, bytearray)):
        source = _file_bytes(source)
    if len(source) > MY_BYTES:
        raise ValueError("sound file is too large")
    try:
        with wave.open(io.BytesIO(source), "rb") as w:
            channels, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            if not 1 <= channels <= 2 or width not in (1, 2, 3, 4) or not 4000 <= rate <= 192000:
                raise ValueError("not a sound this can play")
            raw = w.readframes(min(frames, int(rate * MY_SECONDS) + 1))
    except (wave.Error, EOFError, OSError) as error:
        raise ValueError("not a WAV file") from error
    frame_count = len(raw) // (width * channels)
    if not frame_count:
        raise ValueError("an empty sound")
    # Downmix and interpolate in short output blocks. A six-second high-rate PCM24 source may take
    # several MiB on disk; widening that entire source into numeric arrays can exhaust a small board.
    raw = memoryview(raw)[:frame_count * width * channels]
    if width == 3:
        source_frames = np.frombuffer(raw, dtype=np.uint8).reshape(-1, channels, 3)
    else:
        source_frames = np.frombuffer(raw, dtype={1: np.uint8, 2: "<i2", 4: "<i4"}[width]).reshape(-1, channels)

    def mono(indices):
        values = source_frames[indices]
        if width == 3:
            top = values[:, :, 2].view(np.int8).astype(np.int32) << 16
            values = top | values[:, :, 1].astype(np.int32) << 8 | values[:, :, 0]
        mixed = values.mean(axis=1, dtype=np.float32)
        return mixed - 128 if width == 1 else mixed

    count = min(int(RATE * MY_SECONDS), max(1, frame_count * RATE // rate))
    samples = np.empty(count, dtype=np.float32)
    for start in range(0, count, 8192):
        end = min(count, start + 8192)
        positions = np.arange(start, end, dtype=np.int64) * rate
        left, remainder = np.divmod(positions, RATE)
        block = mono(left)
        if rate != RATE:
            block += (mono(np.minimum(left + 1, frame_count - 1)) - block) * (remainder / RATE)
        samples[start:end] = block
    return _normalize(samples)


def _normalize(samples):
    import numpy as np
    loudest = float(np.max(np.abs(samples)))
    if loudest <= 0:
        raise ValueError("a silent sound")
    samples = samples / loudest
    # A short fade at each end, so a cut-off sound never ends in a click.
    fade = min(len(samples) // 2, int(RATE * 0.01))
    if fade:
        ramp = np.linspace(0.0, 1.0, fade)
        samples[:fade] *= ramp
        samples[-fade:] *= ramp[::-1]
    return samples


def _smooth(x):
    import numpy as np
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def _clean_square(angle, freq):
    """A square wave whose edges are smoothed over one sample (polyBLEP), so its high notes keep their pitch at
    RATE instead of folding back into the tones a cheap square wave adds."""
    import numpy as np
    step = np.minimum(0.5, freq / RATE)
    phase = (angle / (2 * math.pi)) % 1.0

    def blep(at):
        before, after = at / step, (at - 1.0) / step
        return np.where(at < step, 2 * before - before * before - 1,
                        np.where(at > 1.0 - step, after * after + 2 * after + 1, 0.0))

    return np.where(phase < 0.5, 1.0, -1.0) + blep(phase) - blep((phase + 0.5) % 1.0)


def _sing(syllable, angle, freq, n, noise):
    """One sung syllable, "oo" or "la": a voice through the formants of its mouth shape. An "l" opens into the
    "a" within 50 ms, a little quieter at first, as a sung "la" does."""
    import numpy as np
    seconds = np.arange(n) / RATE
    start, end = ("l", "a") if syllable == "la" else ("oo", "oo")
    move = _smooth(seconds / 0.05)
    # Every partial at once: a loop of small numpy calls waited for the GIL on each call while other threads ran.
    k = np.arange(1, int(RATE * 0.45 / float(np.max(freq))) + 1, dtype=float)[:, None]
    partial = k * freq
    shape = 0.0
    for (c0, w0, g0), (c1, w1, g1) in zip(VOICE[start], VOICE[end]):
        center, width, gain = c0 + (c1 - c0) * move, w0 + (w1 - w0) * move, g0 + (g1 - g0) * move
        shape = shape + gain / (1 + ((partial - center) / (width / 2)) ** 2)
    voice = np.sum(shape / k ** 0.5 * np.sin(k * angle), axis=0)
    voice = voice / np.max(np.abs(voice)) + 0.04 * noise.uniform(-1.0, 1.0, n)
    voice = voice / np.max(np.abs(voice))
    onset = 0.55 + 0.45 * move if syllable == "la" else np.minimum(1, seconds / 0.06)
    tail = np.minimum(1, (n / RATE - seconds) / 0.08)
    return np.tanh(1.8 * voice) / math.tanh(1.8) * onset * tail


def render(tone, volume="high", *, cardputer=False, plain=False, custom_source=None):
    """The tone as signed 16-bit samples at RATE. plain: for aplay, at the levels it always played at."""
    import numpy as np
    levels = PLAIN_VOLUMES if plain else CARDPUTER_VOLUMES if cardputer else VOLUMES
    peak = 32767 * levels.get(volume, levels["high"])
    if isinstance(tone, str) and tone.startswith(MY):
        if custom_source is None:
            path = my_path(tone)
            if path is None:
                raise ValueError("custom sound is missing")
            samples = read_sound(path)
        else:
            samples = _decode_file(*custom_source)
        return np.clip(samples * peak, -32767, 32767).astype("<i2")
    noise = np.random.default_rng(7)
    out, phase = [], 0.0
    if tone == "yesohmy":
        voice = Path(__file__).resolve().parents[1] / "assets" / "sounds" / "yes-oh-my-god.wav"
        with wave.open(str(voice), "rb") as source:
            out.append(np.frombuffer(source.readframes(source.getnframes()), dtype="<i2") / 32768.0)
    for f0, f1, ms, kind, level, curve in TONES[tone][1]:
        n = int(RATE * ms / 1000)
        if n <= 0:
            continue
        t = np.arange(n) / n
        if kind == "noise":
            wave_ = noise.uniform(-1.0, 1.0, n)
        elif not f0:
            out.append(np.zeros(n))
            continue
        else:
            if kind == "scream":
                rise = np.minimum(1, t / 0.1)
                freq = (f0 * (f1 / f0) ** rise) * (1 - 0.2 * np.maximum(0, (t - 0.72) / 0.28) ** 2)
                seconds = np.arange(n) / RATE
                freq = freq * (1 + 0.012 * np.sin(2 * math.pi * 5.6 * seconds) + 0.006 * np.sin(2 * math.pi * 31 * seconds))
            elif kind == "chip":
                # 8-bit sound: the note changes in whole steps, as an arcade sound chip did, never in a slide.
                steps = np.asarray(curve, dtype=float)
                freq = f0 * 2 ** (steps[np.minimum(len(steps) - 1, np.arange(n) * len(steps) // n)] / 12)
            elif kind == "voice":
                seconds = np.arange(n) / RATE
                if f1 > f0:
                    glide = _smooth(seconds / 0.12)
                elif f1 < f0:
                    glide = _smooth((seconds - (n / RATE - 0.2)) / 0.2)
                else:
                    glide = 0.0
                freq = f0 * (f1 / f0) ** glide * (1 + 0.018 * np.sin(2 * math.pi * 5.6 * seconds) *
                                                  np.minimum(1, seconds / 0.15))
            elif kind == "wail":
                # One segment, never one per sweep: a join between segments fades out and in, and was heard as a
                # skip at the top. Each cycle (curve is how many) climbs for 40 %, holds for 8 % and falls for the
                # rest, down to where the next climb starts.
                cycle = (t * curve) % 1.0
                up = 1 - (1 - np.minimum(1.0, cycle / 0.40)) ** 2
                down = _smooth((cycle - 0.48) / 0.52)
                freq = f0 * (f1 / f0) ** np.where(cycle < 0.48, up, 1 - down)
            elif curve == "arc":
                freq = np.where(t < 0.4, f0 * (f1 / f0) ** (t / 0.4), f1 * (0.8 * f0 / f1) ** ((t - 0.4) / 0.6))
            else:
                freq = f0 * (f1 / f0) ** t if curve == "exp" else f0 + (f1 - f0) * t
            angle = phase + np.cumsum(2 * math.pi * freq / RATE)
            phase = float(angle[-1]) % (2 * math.pi)
            if kind == "tri":
                wave_ = 2 / math.pi * np.arcsin(np.sin(angle))
            elif kind == "square":
                wave_ = np.where(np.sin(angle) >= 0, 1.0, -1.0)
            elif kind == "wail":
                # The hard buzz of a siren horn: a square wave, which at the same peak carries far more sound than
                # a smooth one, with its edges kept clean so the high notes do not fold back.
                wave_ = 0.85 * _clean_square(angle, freq) + 0.15 * np.sin(angle)
                wave_ = np.clip(wave_, -1.0, 1.0) * np.minimum(1, t / 0.006) * np.minimum(1, (1 - t) / 0.02)
            elif kind == "chip":
                wave_ = _clean_square(angle, freq)
            elif kind == "voice":
                wave_ = _sing(curve, angle, freq, n, noise)
            elif kind == "glass":
                wave_ = (np.sin(angle) + 0.35 * np.sin(2.76 * angle)) / 1.35 * np.exp(-5 * t)
            elif kind == "brass":
                bloom = np.minimum(1, t / 0.18)
                wave_ = (0.61 * np.sin(angle) + bloom * (0.26 * np.sin(2 * angle) + 0.13 * np.sin(3 * angle)))
                wave_ *= bloom * np.minimum(1, (1 - t) / 0.24)
            elif kind == "caw":
                # A crow's call has a rough, nasal voice with a short attack and a fading tail.
                voice = (np.sin(angle) + 0.8 * np.sin(2 * angle) + 0.65 * np.sin(3 * angle)
                         + 0.4 * np.sin(4 * angle)) / 2.85
                rasp = 0.75 + 0.25 * np.sin(angle / 8)
                wave_ = voice * rasp * np.minimum(1, t / 0.1) * np.minimum(1, (1 - t) / 0.28)
            elif kind == "scream":
                # A long open "aaaa": a rough voice through the mouth shape of that vowel.
                voice = np.zeros(n)
                for k in range(1, 13):
                    partial = k * freq
                    shape = sum(gain / (1 + ((partial - center) / (width / 2)) ** 2) for center, width, gain in VOWEL)
                    voice += shape / k ** 0.6 * np.sin(k * angle) * (partial < RATE * 0.45)
                voice += 0.12 * np.sin(angle / 2)
                rough = 1 - 0.22 * (0.5 + 0.5 * np.sin(2 * math.pi * 68 * seconds))
                breath = 0.05 * noise.uniform(-1.0, 1.0, n)
                swell = np.minimum(1, t / 0.03) * np.minimum(1, (1 - t) / 0.22) ** 0.7
                wave_ = (voice / np.max(np.abs(voice)) * rough + breath) * swell
            elif kind == "decay":
                wave_ = np.sin(angle) * np.exp(-5.5 * t)
            elif kind == "hoot":
                voice = (np.sin(angle) + 0.28 * np.sin(2 * angle) + 0.08 * np.sin(3 * angle)) / 1.36
                wave_ = voice * np.sin(math.pi / 2 * np.minimum(1, t / 0.25)) ** 2 * \
                    np.sin(math.pi / 2 * np.minimum(1, (1 - t) / 0.4)) ** 2
            elif kind == "horn":
                voice = np.zeros(n)
                for ratio in (1.0, 1.26):
                    for k in range(1, 17):
                        voice += np.sin(k * ratio * angle) / k
                wave_ = voice / np.max(np.abs(voice)) * np.minimum(1, t / 0.1) * np.minimum(1, (1 - t) / 0.2)
            else:
                wave_ = np.sin(angle)
        fade = max(1, min(int(RATE * 0.004), n // 2))
        ramp = np.arange(n)
        envelope = np.minimum(1.0, np.minimum(ramp / fade, (n - ramp) / fade))
        out.append(wave_ * envelope * level)
    samples = np.concatenate(out) if out else np.zeros(0)
    return np.clip(samples * peak, -32767, 32767).astype("<i2")


def wav_bytes(tone, volume="high", *, cardputer=False, plain=False, custom_source=None):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(render(tone, volume, cardputer=cardputer, plain=plain, custom_source=custom_source).tobytes())
    return buffer.getvalue()


def find_player():
    if importlib.util.find_spec("numpy") is None:
        return None
    return shutil.which("aplay")


def speaker_gain(run=subprocess.run):
    """pw-play and how much louder than 1.0 a tone's stream must be to reach its own level, or None for aplay.

    PipeWire scales every stream by the speaker volume, which wpctl shows on a cubic scale: the CardputerZero's
    60 % is 0.216, about a fifth of full, and turned Loud alerts into a whisper in a car. An alert stream asks back
    what the slider took, so Loud is loud whatever the slider says. The CardputerZero's speaker volume is in software
    and PipeWire mixes in floating point, so the louder stream comes out at the tone's own level, unclipped. A muted
    speaker stays muted, and a slider above 100 % keeps its extra."""
    command, wpctl = shutil.which("pw-play"), shutil.which("wpctl")
    if not command or not wpctl:
        return None
    try:
        said = run([wpctl, "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True, text=True,
                   timeout=GAIN_TIMEOUT).stdout or ""
        level = float(said.split()[1]) ** 3 if said.startswith("Volume:") else None
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    if level is None:
        return None
    return command, min(MAX_GAIN, max(1.0, 1.0 / max(level, 1e-6)))


class ToneQueue:
    """A bounded priority queue. Ordinary requests coalesce by kind with a four-second repeat guard and expire
    after ten seconds. Distinct detections keep separate entries for thirty seconds, without that repeat guard."""

    def __init__(self):
        self.pending, self.last = {}, {}
        self.sequence = self.dropped = 0

    @staticmethod
    def kind(key):
        return key[0] if isinstance(key, tuple) else key

    @staticmethod
    def lifetime(key):
        return DISTINCT_EXPIRE_SECONDS if isinstance(key, tuple) else EXPIRE_SECONDS

    def _put(self, key, sound, priority, at):
        if key not in self.pending and len(self.pending) >= MAX_PENDING:
            oldest = min(self.pending, key=lambda k: (self.pending[k][0], self.pending[k][1]))
            self.dropped += 1
            if priority < self.pending[oldest][0]:
                return False
            del self.pending[oldest]
        self.pending[key] = (priority, at, sound)
        return True

    def request(self, kind, sound, priority, now, force=False, distinct=False, event=None):
        self.best(now)
        if not distinct and not force and now - self.last.get(kind, -REPEAT_SECONDS) < REPEAT_SECONDS:
            return False
        if distinct:
            self.sequence += 1
            key = (kind, event if event is not None else self.sequence)
        else:
            key = kind
        held = self.pending.get(key)
        return self._put(key, sound, priority, held[1] if held else now)

    def restore(self, key, sound, priority, at, now):
        if key not in self.pending and now - at <= self.lifetime(key):
            self.best(now)
            return self._put(key, sound, priority, at)
        return False

    def best(self, now):
        for kind in [k for k, (_, at, _) in self.pending.items() if now - at > self.lifetime(k)]:
            del self.pending[kind]
        return max((item[0] for item in self.pending.values()), default=None)

    def take(self, now):
        if self.best(now) is None:
            return None
        kind = max(self.pending, key=lambda k: self.pending[k][0])
        priority, _, sound = self.pending.pop(kind)
        if not isinstance(kind, tuple):
            self.last[kind] = now
        return kind, priority, sound


class Player:
    """Plays tones with aplay on a thread of its own, one at a time. Asking never waits for anything."""

    def __init__(self, directory=None, popen=subprocess.Popen, clock=time.monotonic, *, cardputer=False, gain=None):
        self.command = find_player()
        self.directory = Path(directory) if directory else None
        self._custom_dir = None
        self._custom_cache = OrderedDict()
        self.cardputer = cardputer
        self.popen, self.clock = popen, clock
        self.queue = ToneQueue()
        self.failed = False
        self.played = 0
        self.failures, self.retry_at = 0, 0.0
        self._child, self._child_priority, self._child_boosted = None, 0, False
        self._retiring = None
        self._child_at = 0.0
        self._request = None
        self._generation = 0
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._thread = None
        self._stopping = False
        self.gain = gain
        self._route, self._route_at, self._pipewire = None, None, True

    def available(self):
        return bool(self.command) and not self.failed

    @property
    def unheard(self):
        """Every try of the last tones failed: aplay is there, but the sound device is missing or busy."""
        return self.failures >= len(RETRY_SECONDS)

    def play(self, tone, volume="high", kind=None, priority=50, preview=False, *, distinct=False, event=None):
        if not known(tone) or tone == "silent" or volume == "off" or not self.available():
            return False
        with self._lock:
            if self._stopping and self._thread is not None:
                return False
            if preview:
                self.queue.pending.pop("preview", None)
            accepted = self.queue.request("preview" if preview else (kind or tone), (tone, volume),
                                          PREVIEW if preview else priority, self.clock(), force=preview,
                                          distinct=distinct and not preview, event=event)
            if accepted and self._thread is None:
                self._stopping = False
                self._thread = threading.Thread(target=self._run, daemon=True, name="tones")
                self._thread.start()
        if accepted:
            self._wake.set()
        return accepted

    def stop(self):
        with self._lock:
            thread = self._thread
            self._stopping = True
            self._generation += 1
            self.queue.pending.clear()
            self._end_child()
        self._wake.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
        with self._lock:
            if thread is not None and self._thread is thread and not thread.is_alive():
                self._thread = None

    def hush(self):
        """Drop the tones waiting and cut off the one playing."""
        with self._lock:
            self._generation += 1
            self.queue.pending.clear()
            self._end_child()

    def cancel(self, kinds, *, event=None):
        """Cancel a mode's alerts without stopping an unrelated settings preview."""
        def matches(key):
            return self.queue.kind(key) in kinds and (event is None or isinstance(key, tuple) and key[1] == event)

        with self._lock:
            for key in list(self.queue.pending):
                if matches(key):
                    self.queue.pending.pop(key, None)
            if self._request is not None and matches(self._request[0]):
                self._generation += 1
                self._end_child()

    def _end_child(self):
        child, self._child = self._child, None
        self._request = None
        if child is not None and child.poll() is None:
            self._retiring = child
            try:
                child.terminate()
            except (OSError, subprocess.SubprocessError):
                pass
            self._wake.set()

    def _reap_ended(self):
        """Only the sound worker waits for a player. Finish before starting its replacement."""
        with self._lock:
            child = self._retiring
        if child is None:
            return True
        wait = getattr(child, "wait", None)
        if wait is not None:
            try:
                try:
                    wait(timeout=END_TIMEOUT)
                except subprocess.TimeoutExpired:
                    child.kill()
                    wait(timeout=END_TIMEOUT)
            except (OSError, subprocess.SubprocessError):
                if child.poll() is None:
                    return False
        with self._lock:
            self._retiring = None
        return True

    def _run(self):
        try:
            while not self._stopping:
                with self._lock:
                    active = self.queue.pending or self._child is not None or self._retiring is not None
                self._wake.wait(0.05 if active else None)
                self._wake.clear()
                try:
                    self.step()
                except Exception:
                    from quartermaster.system import faults
                    faults.note("Alert tone")
        finally:
            self._reap_ended()
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None

    def _backoff(self, now):
        self.retry_at = now + RETRY_SECONDS[min(self.failures, len(RETRY_SECONDS) - 1)]
        self.failures += 1

    def _retry(self, request, now):
        """A busy speaker did not play this request. Keep its tone and original expiry, without replacing a newer
        request of the same kind or resetting the four-second repeat guard."""
        if request is not None:
            kind, priority, at, sound = request
            self.queue.restore(kind, sound, priority, at, now)

    def step(self):
        """Start the next tone when the speaker is free. Returns the kind started, if any."""
        with self._lock:
            now = self.clock()
            if self._stopping:
                return None
            child = self._child
            code = child.poll() if child is not None else None
            running = child is not None and code is None
            if running and now - self._child_at >= PLAY_TIMEOUT:
                self._end_child()
                self._backoff(now)
                running = False
                child = None
            if child is not None and not running:
                self._child = None
                request, self._request = self._request, None
                if code:
                    if self._child_boosted and now - self._child_at < EARLY_SECONDS:
                        self._pipewire = False      # retry this tone through aplay while it is still fresh
                    self._backoff(now)
                    self._retry(request, now)
                else:
                    self.failures = 0
            if running:
                best = self.queue.best(now)
                if self.failed or now < self.retry_at or best is None or best < PREEMPT or \
                        best <= self._child_priority and best < PREVIEW:
                    return None
                interrupted = self._request
                self._end_child()
                if best < PREVIEW and interrupted is not None and isinstance(interrupted[0], tuple):
                    self._retry(interrupted, now)
            reap = self._retiring is not None
        if reap and not self._reap_ended():
            return None
        with self._lock:
            now = self.clock()
            if self._stopping or self.failed or now < self.retry_at or self.queue.best(now) is None:
                return None
            at = self.queue.pending[max(self.queue.pending, key=lambda k: self.queue.pending[k][0])][1]
            kind, priority, (tone, volume) = self.queue.take(now)
            request = self._request = (kind, priority, at, (tone, volume))
            generation = self._generation
        route = None
        try:
            route = self.route()
            path = self.path(tone, volume, plain=not route)
            if route:
                argv = [route[0], "--media-role=Notification", "--volume=%.3f" % route[1], str(path)]
            else:
                argv = [self.command, "-q", str(path)]
            # Synthesis and the speaker query may take time. Quiet, stop or a changed alert setting during either
            # must cancel this request before it reaches the speaker. Serialize only the short process launch.
            with self._lock:
                if self._stopping or generation != self._generation:
                    return None
                if self.clock() - at > self.queue.lifetime(kind):
                    self._request = None
                    return None
                child = self.popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                self._child, self._child_priority, self._child_boosted = child, priority, bool(route)
                self._child_at = self.clock()
                self.played += 1
        except ValueError:
            # A user sound may have been removed or replaced since it was queued.
            with self._lock:
                if self._request is request:
                    self._request = None
            return None
        except OSError as error:
            with self._lock:
                if generation != self._generation:
                    return None
                self._request = None
                if route and error.errno in (errno.ENOENT, errno.ENOEXEC, errno.EACCES):
                    self._pipewire = False
                    self._backoff(self.clock())
                    self._retry(request, self.clock())
                elif error.errno in (errno.EAGAIN, errno.ENOMEM, errno.EMFILE, errno.ENFILE,
                                     errno.ENOSPC, errno.EDQUOT):
                    self._backoff(self.clock())
                    self._retry(request, self.clock())
                else:
                    self.failed = True
            return None
        return self.queue.kind(kind)

    def route(self):
        """pw-play and its stream volume, read again every GAIN_SECONDS at most, or None to play with aplay.
        Runs on the tone thread only, so the speaker check never holds up a scan or the screen."""
        if not self._pipewire or not self.cardputer:
            # Only the CardputerZero's speaker volume is in software. Elsewhere the slider may be the sound card's
            # own, and a louder stream would clip: aplay plays at the slider there, as it always did.
            return None
        now = self.clock()
        if self._route_at is None or now - self._route_at >= GAIN_SECONDS:
            self._route, self._route_at = (self.gain or speaker_gain)(), now
        return self._route

    def _custom_path(self, tone, volume, plain):
        source = my_path(tone)
        if source is None:
            raise ValueError("custom sound is missing")
        content = _file_bytes(source)
        version = (source.suffix.lower(), hashlib.sha256(content).digest())
        key = (tone, volume, plain)
        previous = self._custom_cache.get(key)
        if previous and previous[0] == version and previous[1].is_file():
            self._custom_cache.move_to_end(key)
            return previous[1]
        if self._custom_dir is None:
            if self.directory:
                self.directory.mkdir(parents=True, exist_ok=True)
            self._custom_dir = tempfile.TemporaryDirectory(prefix="qm-custom-tones-", dir=self.directory)
        evicted = None
        if previous:
            path = previous[1]
        elif len(self._custom_cache) >= MY_LIMIT:
            evicted = next(iter(self._custom_cache))
            path = self._custom_cache[evicted][1]
        else:
            path = Path(self._custom_dir.name) / ("%d.wav" % len(self._custom_cache))
        data = wav_bytes(tone, volume, cardputer=self.cardputer, plain=plain, custom_source=(source, content))
        temp = path.with_suffix(".tmp")
        try:
            temp.write_bytes(data)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
        if evicted is not None:
            del self._custom_cache[evicted]
        self._custom_cache[key] = (version, path)
        self._custom_cache.move_to_end(key)
        return path

    def path(self, tone, volume, plain=False):
        if not known(tone) or volume not in VOLUMES:
            raise ValueError("unknown tone or volume")
        if tone.startswith(MY):
            return self._custom_path(tone, volume, plain)
        directory = self.directory or Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / (
            "quartermaster-tones-%d-v4" % os.getuid())       # a new name whenever a tone changes
        if self.cardputer:
            directory = directory / "cardputer-v2"
        # Off the CardputerZero aplay always plays, so its tones are the plain ones under their own names.
        path = directory / ("%s-%s%s.wav" % (tone, volume, "-plain" if plain and self.cardputer else ""))
        if not path.exists():
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = path.with_name("." + path.name + ".%d" % threading.get_ident())
            tmp.write_bytes(wav_bytes(tone, volume, cardputer=self.cardputer, plain=plain))
            os.replace(tmp, path)
        return path
