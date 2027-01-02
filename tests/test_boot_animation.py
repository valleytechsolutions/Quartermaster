from pathlib import Path
import shutil
import subprocess
import sys
import types
import threading
import time

from PIL import Image, ImageChops
import pytest

from quartermaster.system import config
from quartermaster.ui import compass, display, gfx, screens, splash
from tests.fakes import Display
from tests.test_cap_startup import preference
from tests.test_ui import make_app, press

STYLES = pytest.mark.parametrize("style", [splash.COMPASS, splash.LEGACY])


class Screen(Display):
    def __init__(self, delay=0.0):
        super().__init__()
        self.delay, self.lock, self.first = delay, threading.Lock(), None

    def show(self, image):
        with self.lock:
            if self.first is None:
                self.first = image.copy()
            super().show(image)
        time.sleep(self.delay)


class Typed:
    def __init__(self, *names):
        from quartermaster.ui.keys import Key
        self.queue, self.flushed = [Key(n, n) for n in names], 0

    def poll(self, timeout):
        return [self.queue.pop(0)] if self.queue else []

    def flush(self):
        self.queue.clear()
        self.flushed += 1

    def close(self):
        pass


def wait_for(test, seconds=5):
    deadline = time.monotonic() + seconds
    while not test() and time.monotonic() < deadline:
        time.sleep(0.005)
    return test()


def pictures():
    ramp = Image.new("RGB", (256, 3))
    ramp.putdata([(v, 255 - v, v * 7 % 256) for v in range(256)] + [(v, v, v) for v in range(256)] +
                 [(255 - v, v * 3 % 256, v) for v in range(256)])
    return [ramp, splash.frame(0.6), splash.frame(1.0).convert("RGBA"), compass.frame(1.0)]


def test_the_screen_gets_the_same_bytes_as_numpy_would_make(monkeypatch):
    np = pytest.importorskip("numpy")

    def with_numpy(picture):
        a = np.asarray(picture.convert("RGB"), dtype=np.uint16)
        return (((a[..., 0] >> 3) << 11) | ((a[..., 1] >> 2) << 5) | (a[..., 2] >> 3)).astype("<u2").tobytes()
    assert [display.to_rgb565(p) for p in pictures()] == [with_numpy(p) for p in pictures()]


def test_a_frame_drawn_while_an_alert_tone_is_still_loading_numpy_is_drawn(monkeypatch):
    half_loaded = types.ModuleType("numpy")
    monkeypatch.setitem(sys.modules, "numpy", half_loaded)
    assert [display.to_rgb565(p) for p in pictures()]


def test_drawing_the_screen_does_not_load_numpy(monkeypatch):
    for name in [name for name in sys.modules if name == "numpy" or name.startswith("numpy.")]:
        monkeypatch.delitem(sys.modules, name)
    display.to_rgb565(splash.frame(0.5))
    assert "numpy" not in sys.modules


def test_no_frame_waits_for_a_sail_or_the_name_once_warmed():
    splash.warm()
    made = splash._sail.cache_info().misses, splash._hull.cache_info().misses, gfx.font.cache_info().misses
    for i in range(76):
        splash.frame(i / 75)
    assert (splash._sail.cache_info().misses, splash._hull.cache_info().misses,
            gfx.font.cache_info().misses) == made


def test_a_missing_logo_leaves_a_plain_sail_and_the_ship_still_sails(monkeypatch):
    def broken(name, size=None):
        raise OSError("gone")
    splash._sail.cache_clear()
    monkeypatch.setattr(splash, "image", broken)
    try:
        assert splash.frame(1.0).size == (gfx.W, gfx.H)
    finally:
        splash._sail.cache_clear()


def middle(size=None):
    """The spyglass, without the see-through edge that the rose turns behind, and the name."""
    scene = compass._scene(size or gfx.W, size or gfx.H)
    solid = Image.new("L", scene.page.size)
    solid.paste(scene.front.getchannel("A").point(lambda v: 255 * (v == 255)), (scene.left, scene.top))
    solid.paste(255, (0, scene.top + 2 * scene.half, *scene.page.size))
    return solid


@pytest.mark.parametrize("size", [None, 128, 240])
def test_only_the_rose_turns_behind_the_spyglass_and_the_name(size):
    solid, black = middle(size), Image.new("RGB", (size or gfx.W, size or gfx.H))
    frames = [compass.frame(at, size) for at in (0.0, 1.0, 4.0, 11.0)]
    assert len({f.tobytes() for f in frames}) == 4
    assert len({Image.composite(f, black, solid).tobytes() for f in frames}) == 1


@pytest.mark.parametrize("size", [None, 128, 240])
def test_the_compass_and_its_name_stay_clear_of_the_edges(size):
    wide, high = size or gfx.W, size or gfx.H
    ground = Image.new("RGB", (wide, high), compass.NIGHT)
    for second in range(24):
        left, top, right, bottom = ImageChops.difference(compass.frame(second, size), ground).getbbox()
        assert left >= 2 and right <= wide - 2 and top >= 1 and bottom <= high - 2


def test_the_compass_turns_evenly_and_comes_round_to_north():
    turn = 360 / compass.DEGREES_PER_SECOND
    assert compass.frame(turn).tobytes() == compass.frame(0.0).tobytes() != compass.frame(turn / 4).tobytes()


def test_a_warm_compass_reads_no_file_or_font_and_keeps_few_screens(monkeypatch):
    compass.frame(0.0)

    def never(*args):
        raise AssertionError("read while turning")
    monkeypatch.setattr(compass, "image", never)
    monkeypatch.setattr(compass, "font", never)
    for i in range(120):
        compass.frame(i * splash.FRAME)
    assert compass._scene.cache_info().maxsize <= 2


def test_a_missing_spyglass_leaves_the_compass_turning(monkeypatch):
    def broken(name, size=None):
        raise OSError("gone")
    compass._scene.cache_clear()
    monkeypatch.setattr(compass, "image", broken)
    try:
        assert compass.frame(0.0).tobytes() != compass.frame(1.0).tobytes()
    finally:
        compass._scene.cache_clear()


def test_the_compass_keeps_turning_while_a_slow_start_goes_on():
    screen = Screen()
    intro = splash.Intro(screen)
    assert wait_for(lambda: intro.started is not None)
    intro.started -= splash.SECONDS + splash.HOLD
    drawn, before = screen.frames, screen.last
    assert wait_for(lambda: screen.frames >= drawn + 5)
    assert screen.last.tobytes() != before.tobytes()
    assert intro.stop() is not None and not intro._thread.is_alive()
    drawn = screen.frames
    time.sleep(0.1)
    assert screen.frames == drawn


@pytest.mark.parametrize("style, moves", [(splash.COMPASS, True), (splash.LEGACY, False)])
def test_only_the_compass_moves_while_the_finished_picture_is_held(monkeypatch, style, moves):
    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    shown = screens.Splash(style=style)
    shown.picture()
    now[0] += splash.SECONDS + 0.1
    first = shown.picture().tobytes()
    now[0] += 1.0
    assert (shown.picture().tobytes() != first) is moves and not shown.done()
    now[0] += splash.HOLD
    assert shown.done()


def test_the_style_is_its_own_setting_and_an_animation_switched_off_stays_off(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"splash": false}')
    cfg = config.load(path)
    assert cfg["splash"] is False and cfg["boot_style"] == splash.COMPASS
    assert isinstance(make_app(tmp_path, splash=True).screen, screens.Home)
    cfg.update(splash=True, boot_style=splash.LEGACY)
    config.save(cfg, path)
    assert config.load(path)["boot_style"] == splash.LEGACY
    assert make_app(tmp_path, splash=True).screen.style == splash.LEGACY
    for wrong in ('"ship"', "1", "null", "true"):
        path.write_text('{"boot_style": %s}' % wrong)
        assert config.load(path)["boot_style"] == splash.COMPASS


@pytest.mark.parametrize("profile, size", [("st7735-128", 128), ("st7789-240", 240)])
@STYLES
def test_a_square_screen_shows_the_same_picture_before_and_after_the_app_takes_over(tmp_path, monkeypatch, profile,
                                                                                     size, style):
    monkeypatch.setattr(Display, "profile", profile, raising=False)
    monkeypatch.setattr(Display, "width", size, raising=False)
    monkeypatch.setattr(Display, "height", size, raising=False)
    monkeypatch.setattr(time, "monotonic", lambda: 100.0)
    app = make_app(tmp_path, splash=True, boot_style=style)
    app.screen.started = 98.5
    shown = app.compose()
    assert shown.size == (size, size) and shown.tobytes() == splash.picture(style, 1.5, size).tobytes()


@STYLES
def test_the_intro_draws_at_once_and_the_app_carries_on_from_where_it_got_to(tmp_path, style):
    screen = Screen()
    intro = splash.Intro(screen, style=style)
    assert wait_for(lambda: screen.first is not None and intro.started is not None)
    assert screen.first.tobytes() == splash.picture(style, 0.0).tobytes()
    assert wait_for(lambda: screen.frames >= 5)
    began = intro.started
    app = make_app(tmp_path, splash=True)
    app.stack[-1] = screens.Splash(intro, style)
    app.compose()
    drawn = screen.frames
    time.sleep(0.15)
    assert screen.frames == drawn and app.screen.started == began and not intro._thread.is_alive()


def test_the_ship_holds_its_last_frame_until_the_app_takes_over():
    screen = Screen()
    intro = splash.Intro(screen, style=splash.LEGACY)
    assert wait_for(lambda: intro.started is not None)
    intro.started -= splash.SECONDS + 1
    assert wait_for(lambda: screen.last.tobytes() == splash.frame(1.0).tobytes())
    drawn = screen.frames
    time.sleep(0.15)
    assert screen.frames == drawn
    assert intro.stop() is not None and not intro._thread.is_alive()


@STYLES
def test_on_a_square_screen_the_intro_draws_what_the_square_menus_draw(style):
    screen = Screen()
    intro = splash.Intro(screen, 128, style)
    assert wait_for(lambda: screen.first is not None)
    intro.stop()
    assert screen.first.size == (128, 128)
    assert screen.first.tobytes() == splash.picture(style, 0.0, 128).tobytes()


@pytest.mark.parametrize("flags", [[], ["--no-splash"]])
def test_r36max_launcher_enables_animation_unless_asked_to_skip(tmp_path, monkeypatch, flags):
    source = Path(__file__).resolve().parents[1] / "packaging/r36max/Quartermaster.sh"
    launcher = tmp_path / "Quartermaster.sh"
    shutil.copyfile(source, launcher)
    package = tmp_path / "quartermaster-r36max/quartermaster"
    package.mkdir(parents=True)
    (package / "__main__.py").touch()
    python = tmp_path / "python"
    python.write_text('#!/bin/sh\n[ "$2" = "-" ] || printf "%s\\n" "$@"\n')
    python.chmod(0o755)
    monkeypatch.setenv("QUARTERMASTER_PYTHON", str(python))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))

    subprocess.run(["sh", str(launcher), "-Pports", *flags], check=True)

    log = (tmp_path / "quartermaster-r36max/launch.log").read_text()
    assert log.splitlines() == ["-B", "-m", "quartermaster", "--display", "r36max", *flags]


def test_handheld_discards_the_input_that_started_it(tmp_path, monkeypatch):
    monkeypatch.setattr(Display, "profile", "r36max", raising=False)
    monkeypatch.setattr(Display, "width", 240, raising=False)
    app = make_app(tmp_path, splash=True)
    app.keyboard = Typed("ENTER")
    app.running = False

    app.run()

    assert app.keyboard.flushed == 1


def test_a_screen_that_cannot_be_drawn_on_ends_the_intro_quietly():
    class Broken:
        def show(self, image):
            raise OSError("gone")
    intro = splash.Intro(Broken())
    assert intro.stop() is None and not intro._thread.is_alive()


@STYLES
def test_an_animation_that_fails_goes_quietly_to_the_menu(tmp_path, monkeypatch, style):
    def broken(*args):
        raise MemoryError()
    monkeypatch.setattr(splash, "frame", broken)
    monkeypatch.setattr(compass, "frame", broken)
    app = make_app(tmp_path, splash=True, boot_style=style)
    app.compose()
    app.step(0)
    assert isinstance(app.screen, screens.Home) and "problem" not in app.toast_text


def test_keys_pressed_while_the_app_loads_do_not_skip_the_animation(tmp_path):
    screen = Screen()
    intro = splash.Intro(screen)
    app = make_app(tmp_path, splash=True)
    app.stack[-1] = screens.Splash(intro)
    app._intro, app.keyboard = intro, Typed("ENTER")
    app.running = False
    app.run()
    assert app.keyboard.flushed == 1 and not intro._thread.is_alive()
    app = make_app(tmp_path / "after", splash=True)
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Home)


class Painters(Screen):
    """Remembers which thread drew each frame."""
    def __init__(self):
        super().__init__()
        self.names = []

    def show(self, image):
        super().show(image)
        self.names.append(threading.current_thread().name)


@pytest.fixture(params=["cap", "update"])
def notice(request, monkeypatch):
    """What an interrupted cap change or a failed update leaves for the next start, and the screen that tells of it."""
    from quartermaster.system import cap_preference_state, cap_profile_client, cap_startup, update_client
    from quartermaster.ui.cap_switch import CapSwitch
    monkeypatch.setattr(cap_profile_client, "notice", lambda: None)
    monkeypatch.setattr(cap_profile_client, "pending_notice", lambda: None)
    monkeypatch.setattr(cap_startup, "_startup_failure", "")
    if request.param == "update":
        monkeypatch.setattr(update_client, "notice", update_client.failure)
        return screens.Updates, {}
    monkeypatch.setattr(cap_preference_state, "status", lambda **_: preference(pending=True))
    reason = cap_startup.begin()
    assert reason and not cap_startup.expected_pause(reason)
    return CapSwitch, {"cap_startup_reason": reason}


def starting(tmp_path, monkeypatch, style, **extra):
    """An app as __main__ starts it, with the intro already playing."""
    from tests import test_ui
    screen, real = Painters(), test_ui.App
    intro = splash.Intro(screen, style=style)
    assert wait_for(lambda: intro.started is not None)
    monkeypatch.setattr(test_ui, "App", lambda _, *args, **kwargs: real(screen, *args, intro=intro, **extra, **kwargs))
    app = make_app(tmp_path, splash=True, boot_style=style)
    if "cap_startup_reason" in extra:
        app.cap_profile_status = lambda **_: dict(app.screen.result)
    return app, screen, intro


@STYLES
@pytest.mark.parametrize("late", [False, True])
def test_a_startup_notice_is_not_drawn_over_and_no_animation_follows_it(tmp_path, monkeypatch, style, late, notice):
    kind, extra = notice
    app, screen, intro = starting(tmp_path, monkeypatch, style, **extra)
    if late:
        intro.started -= splash.SECONDS + splash.HOLD
    before = screen.frames
    if style == splash.COMPASS:
        assert wait_for(lambda: screen.frames > before + 2)     # It moves until the app is ready.
    app.keyboard = Typed("ENTER")
    shown = []

    def poll(timeout):
        """Called once for each round of the main loop."""
        shown.append((type(app.screen), screen.frames))
        if len(shown) == 2:
            time.sleep(0.2)
        app.running = len(shown) < 3
        return []
    app.keyboard.poll = poll
    app.run()
    assert app.keyboard.flushed >= 1 and [name for name, _ in shown] == [kind] * 3
    first = screen.names.index("MainThread")
    assert "intro" in screen.names[:first] and "intro" not in screen.names[first:]
    assert not intro._thread.is_alive()


@STYLES
def test_closing_a_startup_notice_leads_to_the_menu(tmp_path, monkeypatch, style, notice):
    kind, extra = notice
    app, screen, intro = starting(tmp_path, monkeypatch, style, **extra)
    app.step(0)
    app.display.show(app.compose())
    assert isinstance(app.screen, kind) and not intro._thread.is_alive()
    press(app, "ESC")
    assert [type(s) for s in app.stack] == [screens.Home]
    app.shutdown()


@STYLES
def test_without_a_notice_the_animation_plays_on_and_auto_start_waits_for_it(tmp_path, monkeypatch, style):
    app, screen, intro = starting(tmp_path, monkeypatch, style)
    started = []
    app.cfg["auto_start"], app._try_auto_start = True, lambda: started.append(type(app.screen))
    app.step(0)
    app.compose()
    assert isinstance(app.screen, screens.Splash) and app.screen.started == intro.started and not started
    app.screen.started -= splash.SECONDS + splash.HOLD
    app.step(0)
    app.step(0)
    assert started == [screens.Home] and not intro._thread.is_alive()
    app.shutdown()


@STYLES
def test_closing_the_app_before_it_draws_stops_the_intro(tmp_path, monkeypatch, style, notice):
    app, screen, intro = starting(tmp_path, monkeypatch, style, **notice[1])
    app.shutdown()
    assert not intro._thread.is_alive()


def test_skipping_the_animation_stops_the_intro(tmp_path):
    intro = splash.Intro(Screen())
    app = make_app(tmp_path, splash=True)
    app.stack[-1] = screens.Splash(intro)
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Home) and not intro._thread.is_alive()


def test_the_animation_off_in_settings_stops_an_intro(tmp_path):
    intro = splash.Intro(Screen())
    from quartermaster.system import config
    from quartermaster.ui.app import App
    from quartermaster.ui.keys import ScriptedInput
    from tests.fakes import Boards, FIX, Gps
    cfg = config.load(tmp_path / "config.json")
    cfg["splash"] = False
    app = App(Display(), ScriptedInput(), Gps(FIX), cfg, root=tmp_path, hw=Boards(), intro=intro,
              accounts_path=tmp_path / "accounts.json", config_path=tmp_path / "config.json")
    assert isinstance(app.screen, screens.Home) and not intro._thread.is_alive()
    app.shutdown()


def test_the_animation_is_on_screen_before_the_rest_of_the_app_loads(tmp_path, monkeypatch):
    from quartermaster import __main__ as entry
    from quartermaster.system import config, faults
    from quartermaster.logbook import gnss, wigle
    from quartermaster.ui import app as app_module, keys
    screen, seen = Screen(), {}

    class Gps:
        def __init__(self, source, candidates=None, rails=None, power=True):
            pass

        def run(self, stopped):
            stopped.wait()

    class App:
        def __init__(self, *args, intro=None, **kwargs):
            seen["intro"], seen["shown"] = intro, screen.frames
            self.logs_dir = tmp_path

        def run(self):
            seen["started"] = seen["intro"] and seen["intro"].stop()

    monkeypatch.setattr(entry.os, "umask", lambda _: None)
    monkeypatch.setattr(display, "FramebufferDisplay", lambda: screen)
    monkeypatch.setattr(keys, "EvdevInput", Typed)
    monkeypatch.setattr(entry.signal, "signal", lambda *_: None)
    monkeypatch.setattr(gnss, "GPS", Gps)
    monkeypatch.setattr(app_module, "App", App)
    monkeypatch.setattr(app_module, "HardwareWatch", lambda **kwargs: None)
    monkeypatch.setattr(config, "load", lambda: dict(config.DEFAULTS))
    monkeypatch.setattr(faults, "path", tmp_path / "errors.log")
    monkeypatch.setattr(wigle, "prune_empty", lambda logs: None)
    monkeypatch.setattr(screen, "delay", 0.05)
    real = splash.Intro

    def intro(*args):
        made = real(*args)
        assert wait_for(lambda: screen.frames > 0)
        return made
    monkeypatch.setattr(splash, "Intro", intro)
    assert entry.main([]) == 0
    assert seen["shown"] > 0 and seen["started"] is not None and not seen["intro"]._thread.is_alive()
    seen.clear()
    assert entry.main(["--no-splash"]) == 0
    assert seen["intro"] is None
