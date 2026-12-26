"""Availability examples are synthetic and restore the renderer's application."""

import pytest

from quartermaster.system import diagnostics, wifi_regulatory
from tools import render_screens


@pytest.mark.parametrize("display,dimensions", [(None, (320, 170)),
    (render_screens.Hat("st7735-128", 128), (128, 128)),
    (render_screens.Hat("st7789-240", 240), (240, 240))])
def test_wifi_availability_previews_are_offline_and_restore_state(tmp_path, monkeypatch, display, dimensions):
    monkeypatch.setattr(render_screens.tones, "find_player", lambda: None)
    app = render_screens.build(tmp_path, display)
    cfg, adapters, stack, collect = dict(app.cfg), app.hw.adapters, tuple(app.stack), diagnostics.collect
    shots = {}

    def forbid(*args, **kwargs):
        pytest.fail("Availability preview must not probe or start a scan")

    monkeypatch.setattr(wifi_regulatory, "snapshot", forbid)
    monkeypatch.setattr(app.recon, "start", forbid)
    monkeypatch.setattr(app.nodes, "begin_channel_shares", forbid)

    def shot(name):
        shots[name] = app.compose()
        assert shots[name].size == dimensions

    try:
        render_screens.wifi_availability_screens(app, shot)
        assert tuple(shots) == ("hardware-wifi-availability", "diagnostics-wifi-availability",
                                "diagnostics-wifi-bands")
        assert len({image.tobytes() for image in shots.values()}) == 3
        assert app.cfg == cfg and app.hw.adapters is adapters and tuple(app.stack) == stack
        assert diagnostics.collect is collect
    finally:
        app.shutdown()


def test_wifi_availability_fixture_restores_state_after_failed_capture(tmp_path, monkeypatch):
    monkeypatch.setattr(render_screens.tones, "find_player", lambda: None)
    app = render_screens.build(tmp_path)
    cfg, adapters, stack, collect = dict(app.cfg), app.hw.adapters, tuple(app.stack), diagnostics.collect
    try:
        with pytest.raises(RuntimeError, match="capture"):
            render_screens.wifi_availability_screens(app, lambda _: (_ for _ in ()).throw(RuntimeError("capture")))
        assert app.cfg == cfg and app.hw.adapters is adapters and tuple(app.stack) == stack
        assert diagnostics.collect is collect
    finally:
        app.shutdown()
