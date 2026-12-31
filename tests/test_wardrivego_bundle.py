"""The Wardrive Go worker starts from what the package carries, with no new system dependency."""
import hashlib
from pathlib import Path
import subprocess
import sys

import pytest

from quartermaster.ui import gfx
from tests.test_ui import Display, make_app
from tools import build_deb

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "quartermaster/assets/dbus-next"
WHEEL = BUNDLE / "dbus_next-0.2.3-py3-none-any.whl"


def test_wheel_is_the_pinned_upstream_file():
    digest = hashlib.sha256(WHEEL.read_bytes()).hexdigest()
    assert digest in (BUNDLE / "ORIGIN.md").read_text()
    assert "Permission is hereby granted, free of charge" in (BUNDLE / "LICENSE").read_text()


def test_worker_loads_the_bundled_library_as_an_isolated_script():
    worker = ROOT / "quartermaster/radio/wardrivego_ble.py"
    check = ("import runpy; m = runpy.run_path(%r, run_name='worker'); "
             "import dbus_next; print(dbus_next.__file__); print(m['MessageBus'].__name__)" % str(worker))
    result = subprocess.run([sys.executable, "-I", "-S", "-c", check], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(WHEEL / "dbus_next/__init__.py"), "MessageBus"]


def test_packages_ask_for_no_new_dependency():
    assert "dbus-next" not in build_deb.DEPENDS


@pytest.mark.parametrize("profile, width, height", [("cardputer", 320, 170), ("st7735-128", 128, 128),
                                                    ("st7789-240", 240, 240)])
def test_every_display_shows_when_sharing_is_active(tmp_path, monkeypatch, profile, width, height):
    monkeypatch.setattr(Display, "profile", profile, raising=False)
    monkeypatch.setattr(Display, "width", width, raising=False)
    monkeypatch.setattr(Display, "height", height, raising=False)
    app = make_app(tmp_path)
    drawn, put = [], gfx.Canvas.put

    def record(canvas, xy, text, *args, **kwargs):
        drawn.append(str(text))
        return put(canvas, xy, text, *args, **kwargs)
    monkeypatch.setattr(gfx.Canvas, "put", record)
    assert app.start_wardrive(ask=False)
    try:
        app.compose()
        assert "SHARE" not in drawn
        app.wardrive_go._sharing = True
        app.compose()
        assert "SHARE" in drawn
        app.wardrive_go._sharing = False
        drawn.clear()
        app.compose()
        assert "SHARE" not in drawn
    finally:
        app.shutdown()
