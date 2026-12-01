import time

import pytest
from PIL import Image, features

from quartermaster.ui import gfx
from tests.test_diy_pictures import changed
from tools import render_screens

ROOT = render_screens.ROOT
STORE = ("home", "nodes")
README = ("home", "about", "nodes", "node-detail", "flashing", "pairing", "settings")


@pytest.fixture
def utc(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setenv("TZ", "UTC")
        time.tzset()
        yield
    time.tzset()


def below_status(picture):
    picture = picture.convert("RGB").resize((gfx.W, gfx.H), Image.Resampling.NEAREST)
    return picture.crop((0, gfx.STATUS_H, gfx.W, gfx.H))


@pytest.mark.skipif(not features.check("raqm"), reason=render_screens.NO_RAQM)
def test_the_store_screenshots_and_readme_pictures_show_what_the_screens_show_now(tmp_path, utc):
    shots = {}
    render_screens.old_logs(tmp_path)
    app = render_screens.build(tmp_path)
    try:
        render_screens.tour(app, tmp_path, lambda name: shots.__setitem__(name, render_screens.steady(app).copy()))
    finally:
        app.shutdown()
    for folder, names, scale in (("screenshots", STORE, 1), ("docs/screens", README, 2)):
        for name in names:
            with Image.open(ROOT / folder / (name + ".png")) as saved:
                assert not changed(below_status(shots[name]), below_status(saved)), (
                    "%s/%s.png is out of date. Draw it again with python3 tools/render_screens.py --out %s "
                    "--scale %d" % (folder, name, folder, scale))
