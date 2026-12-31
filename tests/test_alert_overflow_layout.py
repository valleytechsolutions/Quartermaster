"""The overload outcome remains visible on Cardputer and both square displays."""

import pytest

from quartermaster.ui import gfx
from quartermaster.ui.screens.performance import Diagnostics
from tests.fakes import Display
from tests.test_ui import KEYS, make_app, press


@pytest.mark.parametrize("profile,size", [("cardputer", (320,170)), ("st7735-128", (128,128)),
                                         ("st7789-240", (240,240))])
def test_overflow_message_and_counter_labels_are_complete(tmp_path, monkeypatch, profile, size):
    monkeypatch.setattr(Display, "profile", profile)
    monkeypatch.setattr(Display, "width", size[0], raising=False)
    monkeypatch.setattr(Display, "height", size[1], raising=False)
    app = make_app(tmp_path, drive_alerts=False, keys=KEYS)
    press(app, "W")
    monkeypatch.setattr(app.drive, "alert_detection_status", lambda: dict(sweep_pending_observations=8000,
        sweep_dropped=240, sweep_observations_dropped=120000, sweep_unknown_dropped=1))
    drawn = []
    original = gfx.Canvas.put

    def record(canvas, xy, text, face, fill=gfx.TEXT, anchor="la", *, direction=None):
        if canvas.image.size == size:
            drawn.append((str(text), canvas.ink(xy, text, face, anchor, direction=direction)))
        return original(canvas, xy, text, face, fill, anchor, direction=direction)

    monkeypatch.setattr(gfx.Canvas, "put", record)

    def render():
        drawn.clear()
        app.compose()
        assert all(0 <= left <= right <= size[0] for _, (left, right) in drawn)
        return " ".join(text for text, _ in drawn)

    try:
        assert "Some grouped Wi-Fi alert checks skipped" in render()
        app.stop_wardrive()
        render()  # Let the square renderer initialize its new screen's scroll state.
        if app.square:
            app.square.detail_line = 999
        assert "Some grouped Wi-Fi alert checks skipped" in render()
        screen = Diagnostics()
        app.push(screen)
        canvas = gfx.Canvas(size=size)
        if app.square:
            lines = []
            for label, value, *_ in screen.rows(app):
                lines.extend(canvas.wrap("%s: %s" % (label, value) if label else value,
                                         size[0]-10, app.square.small))
            screen.top = next(i for i,line in enumerate(lines) if line.startswith("Grouped Wi-Fi"))
            texts = []
            for offset in range(screen.top, screen.top+16):
                screen.top = offset
                texts.append(render())
            text = " ".join(texts)
        else:
            lines = screen.layout(canvas, app)
            screen.top = next(i for i,row in enumerate(lines) if row[1] == "Grouped Wi-Fi alert checks")
            text = render()
        for sentence in ("Pending observations: 8000", "Checks skipped: 240",
                         "Known observations skipped: 120000", "Checks with uncounted input: 1"):
            assert sentence in text
        assert "…" not in " ".join(part for part, _ in drawn if "observ" in part or "checks" in part)
    finally:
        if app.wardriving:
            app.stop_wardrive()
