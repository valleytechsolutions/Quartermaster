"""Failed tuner setup never masquerades as reception; synthetic tones preserve their pitch."""

import signal
import wave

import pytest

from quartermaster.sdr import listen, runner
from tests.test_listen import OPENED, Tools, pcm, posix, samples, session, start, want
from tests.test_ui import wait_for

np = pytest.importorskip("numpy")
pytestmark = pytest.mark.usefixtures("no_stray_radios")

REJECTIONS = (("WARNING: Failed to set center freq.\n", listen.NO_TUNE),
              ("WARNING: Failed to set sample rate.\n", listen.NO_RATE))


@pytest.mark.parametrize("diagnostic,error", REJECTIONS)
def test_setup_failure_survives_partial_reads_and_bounded_history(tmp_path, diagnostic, error):
    path = tmp_path / "listen.err"
    path.write_text(diagnostic[:-5])
    ear = listen.Ear(path)
    ear.read()
    # The key phrase may be complete before the newline; detection must never
    # depend on receiving an entire stderr write in a single read.
    with path.open("a") as handle:
        handle.write(diagnostic[-5:] + "diagnostic line\n" * 1500)
    ear.read()
    assert ear.failure == error and len(ear.text) == 16384
    assert diagnostic not in ear.text


@posix
@pytest.mark.parametrize("mode", listen.MODES)
@pytest.mark.parametrize("diagnostic,error", REJECTIONS)
def test_rejected_setup_cannot_play_or_save_pcm(tmp_path, mode, diagnostic, error):
    tools = Tools(said=OPENED + diagnostic)
    made = session(tmp_path, wanted=want(mode=mode))
    made.record(True)
    stick, made, job = start(tmp_path, tools, made)
    try:
        wait_for(lambda: job.over)
        assert job.state == runner.FAILED and job.error == error
        assert made.view.state == listen.TUNING
        assert tools.sinks == [] and not listen.recordings(tmp_path / "listen")
        assert stick.holder == "" and tools.radios[0].signals == [signal.SIGTERM]
    finally:
        stick.close()
        tools.close()


@posix
@pytest.mark.parametrize("diagnostic,error", REJECTIONS)
def test_rejected_setup_without_pcm_reports_actual_rejection(tmp_path, diagnostic, error):
    tools = Tools(said=OPENED + diagnostic, sound=b"")
    stick, made, job = start(tmp_path, tools)
    try:
        wait_for(lambda: job.over)
        assert job.error == error and tools.sinks == [] and stick.holder == ""
        assert listen.ended_words(diagnostic, True, False) == error
        assert listen.ended_words(diagnostic, False, False) == listen.UNPLUGGED
    finally:
        stick.close()
        tools.close()


@posix
@pytest.mark.parametrize("diagnostic,error", REJECTIONS)
def test_late_setup_failure_stops_stream_and_finishes_existing_recording(tmp_path, diagnostic, error):
    tools = Tools()
    made = session(tmp_path)
    made.record(True)
    stick, made, job = start(tmp_path, tools, made)
    try:
        wait_for(lambda: made._recorder is not None and made._recorder.seconds > 0)
        with (tmp_path / "run" / "listen.err").open("a") as handle:
            handle.write(diagnostic)
        wait_for(lambda: job.over)
        assert job.state == runner.FAILED and job.error == error
        assert made._recorder is None and not made.recording
        assert stick.holder == "" and tools.radios[0].signals == [signal.SIGTERM]
        assert all(sink.stdin.closed for sink in tools.sinks)
        kept = listen.recordings(tmp_path / "listen")
        assert len(kept) == 1
        with wave.open(str(kept[0]["path"])) as recording:
            assert recording.getnframes() > 0
            assert recording.getframerate() == listen.RATES[made.want.mode]
    finally:
        stick.close()
        tools.close()


@posix
def test_retune_setup_failure_does_not_play_new_frequency_or_keep_stick(tmp_path):
    tools = Tools()
    stick, made, job = start(tmp_path, tools)
    try:
        wait_for(lambda: made.view.state == listen.PLAYING and tools.sinks)
        tools.said = OPENED + REJECTIONS[0][0]
        made.tune(want(98100000, listen.WFM))
        wait_for(lambda: job.over)
        assert job.error == listen.NO_TUNE and len(tools.radios) == 2
        assert len(tools.sinks) == 1, "the rejected WFM tune never opens a new-rate player"
        assert all(radio.signals == [signal.SIGTERM] for radio in tools.radios)
        assert stick.holder == ""
    finally:
        stick.close()
        tools.close()


@posix
def test_pll_or_gain_diagnostic_before_successful_tune_remains_advisory(tmp_path):
    tools = Tools(said="[R82XX] PLL not locked!\nWARNING: Failed to set tuner gain.\n" + OPENED)
    stick, made, job = start(tmp_path, tools)
    try:
        wait_for(lambda: made.view.state == listen.PLAYING and tools.sinks)
        assert not job.over and made.view.note == listen.NO_TUNE
        stick.stop()
        wait_for(lambda: job.over)
        assert job.error == ""
    finally:
        stick.close()
        tools.close()


@pytest.mark.parametrize("mode", listen.MODES)
def test_synthetic_test_tone_keeps_pitch_and_duration_through_fragmented_pcm(mode):
    """This is a generated 1 kHz measurement tone, never captured broadcast audio."""
    rate = listen.RATES[mode]
    expected = np.sin(2 * np.pi * 1000 * np.arange(rate * 2) / rate)
    raw = pcm(12000 + 3000 * expected if mode == listen.AM else 5000 * expected)
    chain = listen.Chain(mode, np)
    played, recorded = [], []
    sizes = (128, 511, 2048, 97)
    at, piece = 0, 0
    while at < len(raw):
        end = min(len(raw), at + 2 * sizes[piece % len(sizes)])
        level, opened, speaker, kept = chain.feed(raw[at:end], 0, 0.2)
        assert 0.0 <= level <= 1.0 and opened
        played.append(speaker)
        recorded.append(kept)
        at, piece = end, piece + 1
    for output in (b"".join(played), b"".join(recorded)):
        signal = samples(output).astype(np.float64)
        assert len(output) == len(raw), "processing preserves duration and complete 16-bit samples"
        assert np.corrcoef(expected, signal)[0, 1] > 0.99
        spectrum = np.abs(np.fft.rfft(signal))
        peak_hz = int(np.argmax(spectrum)) * rate / len(signal)
        assert peak_hz == 1000, "mode-specific playback rate preserves pitch"
