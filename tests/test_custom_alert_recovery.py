"""Custom-file failures stay bounded and never silently consume an alert."""

import subprocess
import threading
import types
import wave

import numpy as np
import pytest

from quartermaster.alerts import tones
from tests.fakes import Clock
from tests.test_drive_watch import Child
from tests.test_my_sounds import wav


@pytest.fixture
def custom(tmp_path, monkeypatch):
    sounds = tmp_path / "sounds"
    sounds.mkdir()
    source = sounds / "custom.mp3"
    source.write_bytes(b"ID3 fixture")
    monkeypatch.setattr(tones, "_folder", sounds)
    monkeypatch.setattr(tones, "_ffmpeg", ["ffmpeg"])
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    return source


def test_mp3_decode_is_single_threaded_and_finishes_before_alert_expiry(custom, monkeypatch):
    calls = []
    clock = Clock(0)

    class Stuck:
        stdout = None
        returncode = None
        waits = []

        def communicate(self, timeout):
            self.waits.append(timeout)
            if self.returncode is not None:
                return b"", None
            clock.advance(timeout)
            raise subprocess.TimeoutExpired("ffmpeg", timeout)

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9

    child = Stuck()

    def timed_out(argv, **kwargs):
        calls.append((argv, kwargs))
        return child

    monkeypatch.setattr(tones.subprocess, "Popen", timed_out)
    monkeypatch.setattr(tones, "time", types.SimpleNamespace(monotonic=clock))
    with pytest.raises(ValueError, match="ffmpeg could not play it"):
        tones.read_sound(custom)
    argv, _ = calls[0]
    assert clock() == pytest.approx(tones.MY_DECODE_TIMEOUT)
    assert tones.MY_DECODE_TIMEOUT < tones.EXPIRE_SECONDS
    assert child.returncode == -9 and child.waits[-1] == .25
    assert max(child.waits[:-1]) <= .1
    assert argv.index("-t") > argv.index("-i")
    assert all(argv[i + 1] == "1" for i, arg in enumerate(argv) if arg == "-threads")


@pytest.mark.parametrize("cardputer", [False, True])
def test_decode_failure_plays_bounded_fallback_at_selected_volume(custom, tmp_path, monkeypatch, cardputer):
    calls = []

    def fail(path, **kwargs):
        calls.append(path)
        raise ValueError("invalid fixture")

    monkeypatch.setattr(tones, "read_sound", fail)
    player = tones.Player(tmp_path / "cache", Child, Clock(), cardputer=cardputer, streaming=False,
                          gain=lambda: None)
    player._thread = object()
    assert player.play("my:custom", "low", kind="detected")
    assert player.step() == "detected"
    with wave.open(player._child.argv[-1], "rb") as source:
        samples = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
    levels = tones.CARDPUTER_VOLUMES if cardputer else tones.PLAIN_VOLUMES
    assert 0 < np.max(np.abs(samples)) <= 32767 * levels["low"]
    assert player._child_job[2] == ("my:custom", "low")  # selection is not rewritten
    assert player.path("my:custom", "high").name == "beep-high.wav"
    assert len(calls) == 1  # another volume does not defeat source-level backoff
    assert player.audio_status()["custom_decode_failures"] == 1
    assert player.audio_status()["custom_fallbacks"] == 2
    assert not list((tmp_path / "cache").rglob(".*.wav.*"))


def test_failure_cooldown_retries_and_replaced_source_recovers_immediately(custom, tmp_path, monkeypatch):
    calls = []
    healthy = False

    def decode(path, **kwargs):
        calls.append(path)
        if not healthy:
            raise ValueError("invalid fixture")
        return tones.read_wav(wav(seconds=.2))

    monkeypatch.setattr(tones, "read_sound", decode)
    clock = Clock()
    player = tones.Player(tmp_path / "cache", Child, clock)
    assert player.path("my:custom", "high").name == "beep-high.wav"
    clock.advance(tones.MY_RETRY_SECONDS - .1)
    player.path("my:custom", "high")
    assert len(calls) == 1
    clock.advance(.2)
    player.path("my:custom", "high")
    assert len(calls) == 2
    healthy = True
    custom.write_bytes(b"ID3 replacement fixture with different size")
    recovered = player.path("my:custom", "high")
    assert recovered.name.startswith("my-v2-") and recovered.exists()
    assert len(calls) == 3
    assert player.path("my:custom", "high") == recovered and len(calls) == 3


def test_playback_does_not_wait_or_decode_twice_behind_warmup(custom, tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def held_decode(path, **kwargs):
        calls.append(path)
        entered.set()
        assert release.wait(3)
        return tones.read_wav(wav(seconds=.2))

    monkeypatch.setattr(tones, "read_sound", held_decode)
    player = tones.Player(tmp_path / "cache", Child, Clock())
    worker = player.prepare([("my:custom", "high")])
    assert entered.wait(2)
    player._thread = object()  # drive playback synchronously while warm-up owns decoding
    try:
        assert player.play("my:custom", "low", kind="detected")
        assert player.step() == "detected"
        assert player._child.argv[-1].endswith("beep-low.wav")
        assert len(calls) == 1 and worker.is_alive()
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive() and len(calls) == 1
    assert player.path("my:custom", "high").name.startswith("my-v2-")
    assert len(calls) == 1


def test_one_bad_custom_file_does_not_prevent_later_builtin_preparation(custom, tmp_path, monkeypatch):
    monkeypatch.setattr(tones, "read_sound", lambda path, **kwargs: (_ for _ in ()).throw(ValueError("bad fixture")))
    player = tones.Player(tmp_path / "cache", Child, Clock())
    worker = player.prepare([("my:custom", "high"), ("chirp", "high")])
    worker.join(3)
    assert not worker.is_alive()
    assert (tmp_path / "cache" / "beep-high.wav").exists()
    assert (tmp_path / "cache" / "chirp-high.wav").exists()
    assert player.audio_status()["custom_decode_failures"] == 1


def test_stop_during_custom_decode_never_starts_late_fallback(custom, tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def held_decode(path, **kwargs):
        entered.set()
        assert release.wait(3)
        raise ValueError("bad fixture")

    monkeypatch.setattr(tones, "read_sound", held_decode)
    player = tones.Player(tmp_path / "cache", Child)
    assert player.play("my:custom") and entered.wait(2)
    worker = player._thread
    try:
        # Simulate the bounded shutdown join returning while the decoder finishes.
        # A real ffmpeg invocation itself has MY_DECODE_TIMEOUT as its outer bound.
        with monkeypatch.context() as patch:
            patch.setattr(worker, "join", lambda timeout: None)
            player.stop()
        assert not player.play("beep")
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive() and player._thread is None
    assert player._child is None and player.played == 0 and not player.queue.pending
    assert not player._custom_busy


def test_stop_cancels_and_reaps_a_warmup_decoder(custom, tmp_path, monkeypatch):
    entered = threading.Event()

    class Decoder:
        returncode = None
        stdout = None
        killed = False
        reaped = False

        def communicate(self, timeout):
            if self.killed:
                self.reaped = True
                return b"", None
            entered.set()
            # Wait until Stop sets the cancellation flag, without burning CPU.
            player._decode_stop.wait(timeout)
            raise subprocess.TimeoutExpired("ffmpeg", timeout)

        def poll(self):
            return self.returncode

        def kill(self):
            self.killed = True
            self.returncode = -9

    decoder = Decoder()
    monkeypatch.setattr(tones.subprocess, "Popen", lambda *args, **kwargs: decoder)
    player = tones.Player(tmp_path / "cache", Child)
    worker = player.prepare([("my:custom", "high")])
    assert entered.wait(2)
    player.stop()
    assert not worker.is_alive() and decoder.killed and decoder.reaped
    assert not player._custom_busy and player._prepare_thread is None
    assert player.audio_status()["custom_decode_failures"] == 0
    assert player.audio_status()["custom_fallbacks"] == 0


def test_restart_cannot_reuse_an_unfinished_warmup_with_a_new_cancel_token(custom, tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    player = tones.Player(tmp_path / "cache", Child)
    original_path = player.path
    old_token = player._decode_stop

    def held_path(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return original_path(*args, **kwargs)

    monkeypatch.setattr(player, "path", held_path)
    monkeypatch.setattr(tones.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("cancelled warm-up decoded"))
    worker = player.prepare([("my:custom", "high")])
    assert entered.wait(2)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(worker, "join", lambda timeout: None)
            player.stop()
        assert not player.play("beep")
        assert player.prepare([("chirp", "high")]) is None
        assert player._decode_stop is old_token and old_token.is_set()
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive() and player._prepare_thread is None
    assert not player._prepare_pending and not player._custom_busy
    assert player.audio_status()["custom_decode_failures"] == 0
    monkeypatch.setattr(player, "path", original_path)
    assert player.start()
    assert player._decode_stop is not old_token and not player._decode_stop.is_set()
    player.stop()


def test_missing_after_queueing_uses_fallback_but_silent_and_off_never_do(custom, tmp_path, monkeypatch):
    player = tones.Player(tmp_path / "cache", Child, Clock())
    player._thread = object()
    assert not player.play("silent") and not player.play("my:custom", "off")
    assert player.audio_status()["custom_fallbacks"] == 0
    assert player.play("my:custom", "medium")
    custom.unlink()
    assert player.step() == "my:custom"
    assert player._child.argv[-1].endswith("beep-medium.wav")
    assert player.audio_status()["custom_fallbacks"] == 1


def test_fallback_failure_does_not_recurse_or_leave_decoder_claimed(custom, tmp_path, monkeypatch):
    calls = []

    def fail(tone, *args, **kwargs):
        calls.append(tone)
        raise ValueError("bad fixture")

    monkeypatch.setattr(tones, "wav_bytes", fail)
    player = tones.Player(tmp_path / "cache", Child, Clock())
    with pytest.raises(ValueError):
        player.path("my:custom", "high")
    assert calls == ["my:custom", tones.MY_FALLBACK]
    assert not player._custom_busy


@pytest.mark.parametrize("state", ["missing", "busy", "cooldown"])
def test_cancelled_custom_preparation_never_looks_up_or_renders_a_fallback(custom, tmp_path, monkeypatch, state):
    player = tones.Player(tmp_path / "cache", Child, Clock())
    if state == "missing":
        custom.unlink()
    elif state == "busy":
        player._custom_busy.add("existing-preparation")
    else:
        player._custom_retry_at["failed-preparation"] = player.clock() + tones.MY_RETRY_SECONDS
    player.stop()
    before = player.audio_status()
    monkeypatch.setattr(tones, "my_path", lambda *args: pytest.fail("cancelled preparation looked up a file"))
    monkeypatch.setattr(tones, "wav_bytes", lambda *args, **kwargs: pytest.fail("cancelled preparation rendered"))
    with pytest.raises(tones.SoundCancelled):
        player.path("my:custom", "high")
    assert player.audio_status() == before
    assert not (tmp_path / "cache").exists()


def converter(monkeypatch, seconds, clock=None):
    """ffmpeg that takes this many seconds, and the list of its runs."""
    runs = []

    class Converter:
        stdout = None
        returncode = None

        def __init__(self, argv, **kwargs):
            runs.append(argv)
            self.left = seconds[0]

        def communicate(self, timeout):
            if self.returncode is None and self.left > timeout:
                self.left -= timeout
                clock.advance(timeout)
                raise subprocess.TimeoutExpired("ffmpeg", timeout)
            self.returncode = self.returncode or 0
            return wav(seconds=.2), None

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(tones.subprocess, "Popen", Converter)
    if clock is not None:
        monkeypatch.setattr(tones, "time", types.SimpleNamespace(monotonic=clock))
    return runs


def test_a_converted_mp3_survives_a_restart_without_ffmpeg(custom, tmp_path, monkeypatch):
    runs = converter(monkeypatch, [0])
    first = tones.Player(tmp_path / "before", Child, Clock()).path("my:custom", "high")
    after = tones.Player(tmp_path / "after", Child, Clock())      # a restart empties the tone cache
    again = after.path("my:custom", "high")
    assert again.name.startswith("my-v2-") and again.read_bytes() == first.read_bytes()
    assert len(runs) == 1 and after.audio_status()["custom_fallbacks"] == 0
    assert list(tones.my_files()) == ["custom"]


def test_a_sound_too_slow_for_an_alert_is_ready_for_the_next_one(custom, tmp_path, monkeypatch):
    clock = Clock(0)
    runs = converter(monkeypatch, [40], clock)
    player = tones.Player(tmp_path / "cache", Child, clock)
    assert player.path("my:custom", "high").name == "beep-high.wav"
    worker = player._prepare_thread
    if worker is not None:
        worker.join(5)
    assert player.path("my:custom", "high").name.startswith("my-v2-")
    assert len(runs) == 2


def test_the_warmup_waits_for_a_slow_mp3_but_not_forever(custom, tmp_path, monkeypatch):
    clock = Clock(0)
    runs = converter(monkeypatch, [tones.MY_PREPARE_TIMEOUT + 1], clock)
    player = tones.Player(tmp_path / "cache", Child, clock, cardputer=True)
    player.prepare([("my:custom", "high"), ("chirp", "high")]).join(5)
    assert clock() == pytest.approx(tones.MY_PREPARE_TIMEOUT) and len(runs) == 1
    assert list((tmp_path / "cache").rglob("chirp-high.wav"))


def test_a_damaged_or_outdated_copy_is_made_again_and_a_deleted_sound_leaves_none(custom, monkeypatch):
    runs = converter(monkeypatch, [0])
    tones.read_sound(custom)
    copy, = (custom.parent / tones.CONVERTED).iterdir()
    copy.write_bytes(b"cut short")
    tones.read_sound(custom)
    assert len(runs) == 2 and len(tones.read_wav(copy.read_bytes()))
    custom.write_bytes(b"ID3 another sound under the same name")
    tones.read_sound(custom)
    assert len(runs) == 3
    newer, = (custom.parent / tones.CONVERTED).iterdir()
    assert newer != copy
    tones.delete_sound(custom)
    assert not custom.exists() and not list((custom.parent / tones.CONVERTED).iterdir())


def test_a_card_that_cannot_keep_the_copy_still_plays_the_sound(custom, monkeypatch):
    runs = converter(monkeypatch, [0])
    (custom.parent / tones.CONVERTED).write_bytes(b"a file is in the way")
    assert len(tones.read_sound(custom)) and len(tones.read_sound(custom))
    assert len(runs) == 2
