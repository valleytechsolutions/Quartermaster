"""UI lifecycle uses synthetic sessions; no radio or speaker is opened."""
import threading
import pytest
from quartermaster.sdr import hackrf_listen, listen, listen_devices
from quartermaster.ui import listen_screens, screens
from tests.fakes import SkyHardware
from tests.test_listen_screen import listen_app, open_listen, stopped
from tests.test_ui import press, screen_text, wait_for

pytestmark = pytest.mark.usefixtures("no_stray_radios")
DEVICE = dict(port="1-4", serial="a"*32, label="HackRF Pro", kind="hackrf")


@pytest.fixture
def synthetic_session(monkeypatch):
    made = []
    class Session(listen.Session):
        def __init__(self, *args, hackrf_serial, total_gain, deemphasis, pro, **kwargs):
            super().__init__(*args, **kwargs)
            self.options = (hackrf_serial, total_gain, deemphasis, pro)
            self.finished = threading.Event()
            made.append(self)
        def body(self, hold):
            try:
                while not hold.wait(0.01):
                    self.view = listen.View(listen.PLAYING, self.want.hz, self.want.mode, 0.4, True, "32 dB", "", None)
                return ""
            finally:
                self.finished.set()
    monkeypatch.setattr(hackrf_listen, "Session", Session)
    return made


def app_with_hackrf(tmp_path, both=False, **cfg):
    hw = SkyHardware(sdr=both)
    hw.hackrfs = [dict(DEVICE)]
    return listen_app(tmp_path, hw=hw, **cfg)


def test_hackrf_listen_requires_no_rtl_and_leaves_aircraft_monitor_and_gps_settings(tmp_path, synthetic_session, drawn):
    app = app_with_hackrf(tmp_path, adsb_source="rtl", deep_scan=True)
    before = dict(app.cfg)
    screen = open_listen(app)
    wait_for(lambda: synthetic_session and screen.session.view.state == listen.PLAYING)
    assert screen.session.options == (DEVICE["serial"], 32, 75, True)
    assert "HackRF receive audio" in screen_text(app, drawn)
    assert screen.device["kind"] == "hackrf" and "amradio" in [b.key for b in screen.presets()]
    screen.act(app, "receiver")
    assert app.toast_text == "Stop Listen before changing its receiver"
    screen.chose(app, "amradio")
    assert screen.hz == 1_000_000 and screen.mode == "am"
    press(app, "ESC")
    assert synthetic_session[0].finished.wait(2)
    wait_for(lambda: not app.sticks.holder)
    assert app.cfg["listen_receiver"] == "hackrf:"+DEVICE["serial"]
    assert {k: v for k, v in app.cfg.items() if not k.startswith("listen_")} == \
           {k: v for k, v in before.items() if not k.startswith("listen_")}
    app.shutdown()


def test_multiple_receivers_require_choice_and_unplug_never_falls_back(tmp_path, synthetic_session):
    app = app_with_hackrf(tmp_path, both=True)
    screen = open_listen(app)
    assert not synthetic_session and screen.failed == listen_devices.CHOOSE
    screen.act(app, "receiver")
    assert isinstance(app.screen, screens.Picker) and len(app.screen.options) == 3
    press(app, "ESC")
    screen.set_receiver(app, "hackrf:"+DEVICE["serial"])
    screen.begin(app)
    wait_for(lambda: synthetic_session and screen.session.view.state == listen.PLAYING)
    screen.stop(app)
    stopped(app, screen)
    app.hw.hackrfs = []
    screen.begin(app)
    assert screen.failed == listen_devices.MISSING and len(synthetic_session) == 1
    app.shutdown()


def test_wardrive_cancels_listen_before_it_can_claim_radio(tmp_path, synthetic_session):
    app = app_with_hackrf(tmp_path)
    screen = open_listen(app)
    wait_for(lambda: synthetic_session and screen.session.view.state == listen.PLAYING)
    app.start_wardrive()
    assert synthetic_session[0].finished.wait(2)
    wait_for(lambda: not app.sticks.holder)
    app.step(0)
    assert "wardrive comes first" in listen_screens.why_not(app).lower()
    app.stop_wardrive()
    app.shutdown()


def test_receiver_disappearing_between_preflight_and_selection_is_explained(tmp_path, synthetic_session, monkeypatch):
    app = app_with_hackrf(tmp_path, listen_receiver="hackrf:"+DEVICE["serial"])
    calls = [0]
    original = listen_devices.inventory
    def changing(app):
        calls[0] += 1
        # __init__ selection and why_not see it; begin's selection loses it.
        return original(app) if calls[0] <= 2 else []
    monkeypatch.setattr(listen_devices, "inventory", changing)
    screen = listen_screens.ListenScreen(app)
    assert screen.failed == listen_devices.MISSING and not screen.running() and not synthetic_session
    app.shutdown()
