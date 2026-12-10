"""Exercise user-supplied sounds with synthetic PCM and a local decoder stand-in."""
import io
import os
import threading
import wave
from types import SimpleNamespace

import pytest

from quartermaster.alerts import tones
from tests.fakes import Clock
from tests.test_drive_watch import Child


def wav_bytes(*, seconds=0.1, rate=8000, channels=1, width=2, period=8):
    """A repeating two-level signal with a known period and no recording of real audio."""
    level = 1 << (width * 8 - 3)
    signal = []
    for i in range(period):
        value = level if i < period // 2 else -level
        if width == 1:
            value += 128
        signal.append(value.to_bytes(width, "little", signed=width > 1) * channels)
    frames = int(seconds * rate)
    period_bytes = b"".join(signal)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((channels, width, rate, 0, "NONE", "not compressed"))
        wav.writeframes((period_bytes * (1 + frames // period))[:frames * channels * width])
    return buffer.getvalue()


@pytest.fixture
def library(tmp_path, monkeypatch):
    folder = tmp_path / "library"
    folder.mkdir()
    monkeypatch.setattr(tones, "_folder", None)
    tones.use_folder(folder)
    return folder


def player(tmp_path, monkeypatch, *, cardputer=False):
    monkeypatch.setattr(tones, "find_player", lambda: "aplay")
    clock, started = Clock(), []

    def launch(argv, **kwargs):
        child = Child(argv)
        started.append(child)
        return child

    p = tones.Player(tmp_path / "rendered", launch, clock, cardputer=cardputer,
                     gain=lambda: ("pw-play", 1.5))
    p._thread = object()  # Step manually, without opening a speaker.
    return p, clock, started


@pytest.mark.parametrize("channels,width,rate", [(1, 1, 8000), (2, 2, 44100), (2, 3, 48000), (1, 4, 44100)])
def test_custom_pcm_is_normalized_to_bounded_mono_rate_and_duration(channels, width, rate):
    import numpy as np

    samples = tones.read_wav(wav_bytes(seconds=6.4, rate=rate, channels=channels, width=width))
    assert samples.shape == (int(6 * tones.RATE),)
    assert np.isfinite(samples).all() and samples[0] == samples[-1] == 0
    assert .98 <= np.max(np.abs(samples)) <= 1.0


def test_library_lists_only_regular_audio_within_the_file_limit(library, monkeypatch):
    monkeypatch.setattr(tones, "ffmpeg", lambda: None)
    own = library / "Example.wav"
    own.write_bytes(wav_bytes())
    (library / ".hidden.wav").write_bytes(wav_bytes())
    (library / "Folder.wav").mkdir()
    with (library / "Too big.wav").open("wb") as out:
        out.truncate(tones.MY_BYTES + 1)
    (library / "Decoder missing.mp3").write_bytes(b"example")
    assert tones.my_files() == {"Example": own} and tones.my_tones() == ("my:Example",)
    assert tones.my_path("my:../Example") is None


@pytest.mark.skipif(os.name != "posix", reason="Linux sound libraries can contain symbolic links and FIFOs")
def test_sound_library_ignores_links_and_pipes(library):
    own = library / "Example.wav"
    own.write_bytes(wav_bytes())
    (library / "Linked.wav").symlink_to(own)
    os.mkfifo(library / "Stream.wav")
    assert tones.my_files() == {"Example": own}
    assert tones.my_path("my:Linked") is None and tones.my_path("my:Stream") is None


def test_library_selection_is_stable_and_prefers_wav_for_duplicate_names(library, monkeypatch):
    monkeypatch.setattr(tones, "ffmpeg", lambda: "fixture-ffmpeg")
    for number in reversed(range(25)):
        (library / f"Sound {number:02}.wav").write_bytes(wav_bytes())
    (library / "Sound 00.mp3").write_bytes(b"decoder stand-in")
    selected = tones.my_files()
    assert list(selected) == [f"Sound {number:02}" for number in range(tones.MY_LIMIT)]
    assert selected["Sound 00"] == library / "Sound 00.wav"


@pytest.mark.parametrize("mode", ["unsupported", "empty", "silent", "oversized"])
def test_unusable_wav_input_reports_a_decode_error(mode):
    if mode == "silent":
        data = wav_bytes()
        data = data[:44] + bytes(len(data) - 44)
    elif mode == "empty":
        data = wav_bytes(seconds=0)
    elif mode == "oversized":
        data = wav_bytes() + bytes(tones.MY_BYTES)
    else:
        data = b"not a WAV file"
    with pytest.raises(ValueError):
        tones.read_wav(data)


def test_decoder_uses_only_local_stdin_and_six_seconds_of_mono_pcm(library, monkeypatch):
    import numpy as np

    path = library / "Fixture.mp3"
    original = b"synthetic decoder input"
    path.write_bytes(original)
    monkeypatch.setattr(tones, "ffmpeg", lambda: "fixture-ffmpeg")
    calls = []

    def decode(args, **kwargs):
        calls.append(args)
        assert args[0] == "fixture-ffmpeg" and args[args.index("-i") + 1] == "pipe:0"
        assert args[args.index("-protocol_whitelist") + 1] == "pipe"
        assert "mp3" in args and "s16le" in args and args[-1] == "pipe:1"
        assert float(args[args.index("-t") + 1]) == tones.MY_SECONDS
        assert str(path) not in args and kwargs["input"] == original and not kwargs.get("shell", False)
        assert 0 < kwargs["timeout"] <= 30
        raw = np.tile(np.array([-2000, 2000], dtype="<i2"), tones.RATE // 2).tobytes()
        return SimpleNamespace(returncode=0, stdout=raw)

    monkeypatch.setattr(tones.subprocess, "run", decode)
    assert len(tones.read_sound(path)) == tones.RATE and len(calls) == 1
    monkeypatch.setattr(tones, "ffmpeg", lambda: None)
    with pytest.raises(ValueError):
        tones.read_sound(path)
    assert len(calls) == 1


def test_named_file_replacement_updates_audio_with_a_bounded_cache(library, tmp_path, monkeypatch):
    p, _, _ = player(tmp_path, monkeypatch)
    path = library / "Fixture.wav"
    path.write_bytes(wav_bytes(period=8))
    stamp = path.stat().st_mtime_ns
    before = p.path("my:Fixture", "low").read_bytes()
    for i in range(25):
        path.write_bytes(wav_bytes(period=16 if i % 2 == 0 else 8))
        os.utime(path, ns=(stamp, stamp))
        rendered = p.path("my:Fixture", "low")
        assert (rendered.read_bytes() == before) == (i % 2 == 1)
    assert len(list((tmp_path / "rendered").rglob("*.wav"))) <= tones.MY_LIMIT


def test_custom_volume_variants_share_a_bounded_cache(library, tmp_path, monkeypatch):
    p, _, _ = player(tmp_path, monkeypatch)
    fixture = wav_bytes()
    for i in range(tones.MY_LIMIT):
        (library / f"Fixture {i}.wav").write_bytes(fixture)
    for i in range(tones.MY_LIMIT):
        for volume in ("low", "medium"):
            assert p.path(f"my:Fixture {i}", volume).is_file()
    assert len(list((tmp_path / "rendered").rglob("*.wav"))) <= tones.MY_LIMIT
    assert p.path("my:Fixture 0", "low").read_bytes() == tones.wav_bytes("my:Fixture 0", "low")


def test_selected_custom_tone_uses_its_volume_on_both_player_routes(library, tmp_path, monkeypatch):
    import numpy as np

    (library / "Fixture.wav").write_bytes(wav_bytes())
    p, clock, started = player(tmp_path, monkeypatch, cardputer=True)
    assert p.play("my:Fixture", "low", preview=True) and p.step() == "preview"
    assert started[0].argv[0] == "pw-play"
    with wave.open(started[0].argv[-1], "rb") as wav:
        assert wav.getnchannels() == 1 and wav.getframerate() == tones.RATE
        gain = np.abs(np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")).max()
    assert abs(gain - 32767 * tones.CARDPUTER_VOLUMES["low"]) <= 2
    started[0].code = 1
    assert p.step() is None
    clock.advance(tones.RETRY_SECONDS[0])
    assert p.step() == "preview" and started[-1].argv[0] == "aplay"
    with wave.open(started[-1].argv[-1], "rb") as wav:
        gain = np.abs(np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")).max()
    assert abs(gain - 32767 * tones.PLAIN_VOLUMES["low"]) <= 2


def test_removed_custom_tone_drops_only_its_request(library, tmp_path, monkeypatch):
    path = library / "Fixture.wav"
    path.write_bytes(wav_bytes())
    p, _, started = player(tmp_path, monkeypatch)
    assert p.play("my:Fixture", "medium", preview=True)
    path.unlink()
    assert p.step() is None and not started and p.available()
    assert p.play("ping", "low", preview=True) and p.step() == "preview"
    assert len(started) == 1 and started[0].argv[-1].endswith("ping-low.wav")


def test_queueing_a_custom_sound_does_not_touch_its_directory(library, tmp_path, monkeypatch):
    (library / "Fixture.wav").write_bytes(wav_bytes())
    p, _, started = player(tmp_path, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(tones, "my_path", lambda *args: pytest.fail("sound lookup on caller"))
        patch.setattr(tones, "my_files", lambda *args: pytest.fail("directory scan on caller"))
        assert p.play("my:Fixture", "medium", preview=True)
    assert p.step() == "preview" and len(started) == 1


def test_cancelling_during_custom_sound_preparation_never_starts_it(library, tmp_path, monkeypatch):
    (library / "Fixture.wav").write_bytes(wav_bytes())
    p, _, started = player(tmp_path, monkeypatch)
    entered, finish, cancelled = (threading.Event() for _ in range(3))
    original = p.path

    def slow_path(*args, **kwargs):
        entered.set()
        if not finish.wait(5):
            raise RuntimeError("custom sound preparation timed out")
        return original(*args, **kwargs)

    def hush():
        p.hush()
        cancelled.set()

    monkeypatch.setattr(p, "path", slow_path)
    assert p.play("my:Fixture", "medium", preview=True)
    worker = threading.Thread(target=p.step)
    worker.start()
    assert entered.wait(2)
    control = threading.Thread(target=hush)
    control.start()
    try:
        assert cancelled.wait(2)
    finally:
        finish.set()
        worker.join(3)
        control.join(3)
    assert not worker.is_alive() and not control.is_alive() and not started
    assert p.play("ping", "low", preview=True) and p.step() == "preview"
