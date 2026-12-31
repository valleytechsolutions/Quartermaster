"""Manual speaker mute is separate from signal squelch, recording and volume.

All samples and players are synthetic; no receiver, service or speaker is opened.
"""

import sys
import wave
from types import SimpleNamespace

import pytest

from quartermaster.sdr import listen
from quartermaster.ui.keys import Key
from quartermaster.ui.gfx import W, font
from tests.fakes import SkyHardware
from tests.test_listen_screen import listen_app, open_listen
from tests.test_listen import Tools, session, start, want
from tests.test_ui import press, screen_text, wait_for

pytestmark = pytest.mark.usefixtures("no_stray_radios")


def test_fm_exposes_an_explicit_mute_without_changing_saved_controls(tmp_path, drawn):
    app = listen_app(tmp_path, hw=SkyHardware(sdr=False))
    screen = open_listen(app)
    before = dict(app.cfg)
    press(app, "U")
    assert screen.muted is True
    assert screen.volume == "medium" and screen.mode == listen.WFM
    assert app.cfg == before
    press(app, "O")
    assert ("mute_off", "Unmute", "") in app.screen.options
    press(app, "ESC", "U")
    assert screen.muted is False
    press(app, "ESC")
    reopened = open_listen(app)
    assert reopened.muted is False and "listen_muted" not in app.cfg
    app.shutdown()


@pytest.mark.parametrize("mode", listen.MODES)
def test_mute_key_and_stale_menu_actions_do_not_retune_or_change_volume(tmp_path, mode):
    app = listen_app(tmp_path, hw=SkyHardware(sdr=False), listen_mode=mode, listen_hz=121500000,
                     listen_volume="high", listen_squelch=3)
    screen = open_listen(app)
    changes = []
    screen.session = SimpleNamespace(muted=False, tune=lambda value: changes.append(value), volume="high",
                                     told=(0, "", ""))
    before = screen.settings()
    press(app, "U")
    assert screen.muted and screen.session.muted
    screen.handle(Key("U", repeat=True), app)
    assert screen.muted, "holding the key must not toggle repeatedly"
    screen.act(app, "mute_on")
    assert screen.muted, "a previously opened Mute action must not unmute"
    screen.act(app, "mute_off")
    screen.act(app, "mute_off")
    assert not screen.muted and not screen.session.muted
    assert screen.settings() == before and changes == []
    screen.session = None
    app.shutdown()


@pytest.mark.parametrize("size", [320, 128, 240])
def test_mute_status_action_and_complete_fm_footer_fit_each_layout(tmp_path, monkeypatch, drawn, size):
    from tests.fakes import Display
    from tests.test_square_ui import on_hat, words

    if size != 320:
        monkeypatch.setattr(Display, "profile", {128: "st7735-128", 240: "st7789-240"}[size], raising=False)
        monkeypatch.setattr(Display, "width", size, raising=False)
        monkeypatch.setattr(Display, "height", size, raising=False)
    app = listen_app(tmp_path, hw=SkyHardware(sdr=False))
    screen = open_listen(app)
    screen.job = SimpleNamespace(over=False)
    screen.session = SimpleNamespace(muted=False, recording=False, told=(0, "", ""), view=listen.View(
        listen.PLAYING, screen.hz, screen.mode, 0.5, True, "auto", "", None))
    press(app, "U")
    found = screen_text(app, drawn) if size == 320 else words(on_hat(app, monkeypatch))
    assert "Speaker muted" in found
    if size == 320:
        for muted in (False, True):
            screen.muted = muted
            hints = screen.hints(app)
            assert ("U", "Unmute" if muted else "Mute") in hints
            assert not any(label == "Squelch" for _, label in hints)
            x = 4
            for key, label in hints:
                x += int(font("monob", 8).getlength(key)) + 9 + font("ui", 9).getlength(label)
                assert x <= W
                x += 8
    screen.muted = True
    press(app, "O")
    options = app.screen.options
    assert ("mute_off", "Unmute", "") in options
    while app.screen.options[app.screen.index][0] != "mute_off":
        press(app, "DOWN")
    found = screen_text(app, drawn) if size == 320 else words(on_hat(app, monkeypatch))
    assert "Unmute" in found, "the full action label stays visible after scrolling to it"
    press(app, "ENTER")
    assert not screen.muted and not screen.session.muted
    screen.job = screen.session = None
    app.shutdown()


@pytest.mark.skipif(sys.platform == "win32", reason="synthetic rtl_fm uses Linux pipes")
@pytest.mark.parametrize("mode", listen.MODES)
def test_muting_at_dispatch_silences_queued_pcm_but_keeps_recording_and_cleanup(tmp_path, monkeypatch, mode):
    heard, closed, recorded_while_muted = [], [], []
    made = session(tmp_path, want(mode=mode), volume="high")
    original_put = listen.Recorder.put

    def recording(recorder, sound, opened=True):
        if made.muted and any(sound):
            recorded_while_muted.append(len(sound))
        return original_put(recorder, sound, opened)

    class SilentPlayer:
        def __init__(self, hold, binary):
            self.proc = None
            self.gain = 1.0

        def play(self, piece, rate, gain, now):
            heard.append((made.muted, piece, rate, gain))
            return True

        def shut(self):
            closed.append(True)

    monkeypatch.setattr(listen, "Speaker", SilentPlayer)
    monkeypatch.setattr(listen.Recorder, "put", recording)
    tools = Tools()
    made.record(True)
    stick, made, job = start(tmp_path, tools, made)
    try:
        wait_for(lambda: any(any(piece) for _, piece, _, _ in heard) and made._recorder is not None)
        wanted, loudness = made.want, made.volume
        made.muted = True
        wait_for(lambda: sum(flag for flag, _, _, _ in heard) >= 15 and recorded_while_muted)
        muted_pieces = [piece for flag, piece, _, _ in heard if flag]
        assert muted_pieces and all(piece and not any(piece) for piece in muted_pieces)
        resumed_at = len(heard)
        made.muted = False
        wait_for(lambda: any(any(piece) for _, piece, _, _ in heard[resumed_at:]))
        assert made.want == wanted and made.volume == loudness == "high"
        assert len(tools.radios) == 1 and not tools.sinks, "mute must not reopen a receiver or player"
        assert stick.holder == listen.NAME and job.error == ""
    finally:
        stick.stop()
        wait_for(lambda: job.over)
        stick.close()
    assert closed and stick.holder == "" and all(radio.stdout.closed for radio in tools.radios)
    saved = listen.recordings(tmp_path / "listen")
    assert len(saved) == 1
    with wave.open(str(saved[0]["path"]), "rb") as source:
        assert source.getnframes() > 0 and any(source.readframes(source.getnframes()))


@pytest.mark.skipif(sys.platform == "win32", reason="synthetic rtl_fm uses Linux pipes")
def test_stopping_and_restarting_keeps_current_screen_muted_but_reopening_does_not(tmp_path):
    from tests.test_listen_screen import playing, stopped

    app = listen_app(tmp_path)
    screen = open_listen(app)
    try:
        playing(app, screen)
        press(app, "U", "ENTER")
        stopped(app, screen)
        press(app, "ENTER")
        playing(app, screen)
        assert screen.muted and screen.session.muted
        assert screen.volume == app.cfg["listen_volume"] == "medium"
        press(app, "ESC")
        wait_for(lambda: not app.sticks.holder)
        reopened = open_listen(app)
        playing(app, reopened)
        assert not reopened.muted and not reopened.session.muted
    finally:
        app.shutdown()
