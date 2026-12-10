import json

import pytest

from quartermaster.alerts import drive_watch, tones
from quartermaster.system import config
from tests.fakes import Clock
from tests.test_alert_reliability import player_rig
from tests.test_drive_watch import AXON_BLE, FLIPPER_BLE, META_BLE, watch, wifi


@pytest.mark.parametrize("saved", [None, {}, {"drive_alert_volume": "low"}, {"drive_alert_pacing": "unknown"}])
def test_immediate_is_the_default_for_new_and_existing_settings(tmp_path, saved):
    path = tmp_path / "config.json"
    if saved is not None:
        path.write_text(json.dumps(saved))
    loaded = config.load(path)
    assert loaded["drive_alert_pacing"] == config.DEFAULTS["drive_alert_pacing"] == "immediate"
    if saved and "drive_alert_volume" in saved:
        assert loaded["drive_alert_volume"] == saved["drive_alert_volume"]


def test_a_chosen_pacing_survives_save_and_reload(tmp_path):
    path = tmp_path / "config.json"
    settings = config.load(path)
    settings["drive_alert_pacing"] = "calm"
    config.save(settings, path)
    assert config.load(path)["drive_alert_pacing"] == "calm"
    settings["drive_alert_pacing"] = "immediate"
    config.save(settings, path)
    assert config.load(path)["drive_alert_pacing"] == "immediate"


@pytest.mark.parametrize("profile,width,height", [("cardputer", 320, 170), ("st7735-128", 128, 128),
                                                  ("st7789-240", 240, 240)])
def test_pacing_can_be_changed_on_the_cardputer_and_both_hat_screens(tmp_path, monkeypatch, profile, width, height):
    from tests.fakes import Display
    from tests.test_ui import make_app, press
    from quartermaster.ui import screens

    monkeypatch.setattr(Display, "profile", profile, raising=False)
    monkeypatch.setattr(Display, "width", width, raising=False)
    monkeypatch.setattr(Display, "height", height, raising=False)
    app = make_app(tmp_path)
    try:
        app.home()
        app.push(screens.Settings(diy=bool(app.square)))
        app.screen.index = next(i for i, item in enumerate(app.screen.items) if item[0] == "drive_alert_pacing")
        assert app.screen.value(app, "drive_alert_pacing") == "Immediate"
        press(app, "RIGHT")
        assert app.cfg["drive_alert_pacing"] == "calm"
        assert config.load(tmp_path / "config.json")["drive_alert_pacing"] == "calm"
        press(app, "RIGHT")
        assert app.cfg["drive_alert_pacing"] == "immediate"
    finally:
        app.shutdown()


def test_fresh_drives_sound_selected_tones_immediately_without_a_saved_pacing_key(tmp_path):
    watched = watch(tmp_path, fresh=True, drive_alert_sounds={"flock": "owl", "axon": "yelp", "glasses": "wrist"})
    watched.offer_wifi([wifi("B4:1E:52:00:00:01")])
    watched.offer_ble(AXON_BLE)
    watched.offer_ble(META_BLE)
    watched.drain()
    assert watched.player.calls == [("owl", "flock"), ("yelp", "axon"), ("wrist", "glasses")]
    assert all(a["tone"] for a in watched.alert_list())


@pytest.mark.parametrize("cardputer", [False, True])
def test_distinct_same_kind_devices_keep_their_tones_while_the_speaker_is_busy(tmp_path, monkeypatch, cardputer):
    player, clock, started = player_rig(tmp_path / "tones", monkeypatch, cardputer=cardputer)
    watched = watch(tmp_path, clock, player=player, fresh=True, drive_alert_sounds={"flock": "owl"})
    devices = [wifi("B4:1E:52:00:00:%02X" % i) for i in range(3)]
    watched.offer_wifi(devices[:1])
    watched.drain()
    assert player.step() == "flock"
    clock.advance(0.1)
    watched.offer_wifi(devices[1:])
    watched.drain()
    assert player.step() is None and len(started) == 1 and len(player.queue.pending) == 2
    for _ in range(2):
        started[-1].code = 0
        assert player.step() == "flock"
    assert len(started) == 3 and all("owl-medium" in child.argv[-1] for child in started)
    started[-1].code = 0
    watched.offer_wifi(devices)     # repeat observations are still the same three devices
    watched.drain()
    assert player.step() is None and len(started) == 3 and len(watched.alert_list()) == 3


def test_immediate_has_no_startup_category_hourly_or_flood_suppression(tmp_path):
    clock = Clock()
    watched = watch(tmp_path, clock, fresh=True, drive_alert_types=["hacker", "axon"], drive_alert_min="low")
    for i in range(40):
        watched.offer_ble(dict(FLIPPER_BLE, address="80:E1:26:44:56:%02X" % i, address_type=0))
        watched.offer_ble(dict(AXON_BLE, address="11:22:33:44:56:%02X" % i, address_type=0))
        watched.drain()
        clock.advance(0.5)
    assert watched.player.calls == [("blip", "hacker"), ("siren", "axon")] * 40
    assert len(watched.alert_list()) == 80 and not any(a.get("flood") for a in watched.alert_list())


def test_repeated_beacons_do_not_repeat_an_immediate_alert(tmp_path):
    watched = watch(tmp_path, fresh=True)
    for _ in range(100):
        watched.offer_wifi([wifi("B4:1E:52:00:00:01")])
        watched.offer_ble(AXON_BLE)
        watched.drain()
    assert watched.player.calls == [("caw", "flock"), ("siren", "axon")]
    assert len(watched.alert_list()) == 2


def test_immediate_shows_a_new_body_camera_without_the_five_minute_banner_rest(tmp_path):
    clock = Clock()
    watched = watch(tmp_path, clock, fresh=True)
    watched.offer_ble(dict(AXON_BLE, address_type=0))
    watched.drain()
    clock.advance(drive_watch.AXON_BANNER_SECONDS + 1)
    assert watched.banner() is None
    second = dict(AXON_BLE, address="11:22:33:44:55:67", address_type=0)
    watched.offer_ble(second)
    watched.drain()
    assert watched.banner()["alert"]["address"] == second["address"]
    assert watched.player.calls == [("siren", "axon")] * 2


@pytest.mark.parametrize("setting", [{"drive_alert_tones": False}, {"drive_alert_volume": "off"},
                                     {"drive_alert_mute": ["flock"]}, {"drive_alert_types": ["axon"]},
                                     {"drive_alert_sounds": {"flock": "silent"}},
                                     {"drive_alert_skip": ["B4:1E:52:00:00:01"]},
                                     {"drive_alert_floor": -75}, {"drive_alerts": False}])
def test_immediate_still_obeys_explicit_alert_controls(tmp_path, setting):
    watched = watch(tmp_path, fresh=True, **setting)
    watched.offer_wifi([wifi("B4:1E:52:00:00:01", rssi=-80)])
    watched.drain()
    assert watched.player.calls == []


def test_silencing_one_immediate_device_preserves_another_of_the_same_kind(tmp_path, monkeypatch):
    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    watched = watch(tmp_path, clock, player=player, fresh=True)
    watched.offer_wifi([wifi("B4:1E:52:00:00:%02X" % i) for i in range(3)])
    watched.drain()
    assert player.step() == "flock"
    third = next(a for a in watched.alert_list() if a["address"] == "B4:1E:52:00:00:02")
    assert watched.silence(third) and len(player.queue.pending) == 1
    assert not started[0].ended
    started[0].code = 0
    assert player.step() == "flock"
    started[1].code = 0
    assert player.step() is None and len(started) == 2


def test_silencing_an_old_calm_alert_cannot_cancel_a_new_immediate_device(tmp_path, monkeypatch):
    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    watched = watch(tmp_path, clock, player=player, fresh=True, drive_alert_pacing="calm")
    watched.offer_wifi([wifi("B4:1E:52:00:00:01")])
    watched.drain()
    earlier = watched.alert_list()[0]
    watched.configure({"drive_alert_pacing": "immediate"})
    watched.offer_wifi([wifi("B4:1E:52:00:00:02")])
    watched.drain()
    assert watched.silence(earlier)
    assert player.step() == "flock" and len(started) == 1


@pytest.mark.parametrize("action", ["quiet", "stop"])
def test_manual_quiet_or_stop_cancels_all_immediate_events(tmp_path, monkeypatch, action):
    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    watched = watch(tmp_path, clock, player=player, fresh=True)
    watched.offer_wifi([wifi("B4:1E:52:00:00:%02X" % i) for i in range(3)])
    watched.drain()
    assert player.step() == "flock"
    getattr(watched, action)()
    assert started[0].ended and not player.queue.pending
    assert player.step() is None and len(started) == 1


def test_category_mute_cancels_every_distinct_event_but_keeps_a_preview(tmp_path, monkeypatch):
    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    watched = watch(tmp_path, clock, player=player, fresh=True)
    watched.offer_wifi([wifi("B4:1E:52:00:00:%02X" % i) for i in range(3)])
    watched.drain()
    assert player.play("wrist", preview=True)
    watched.configure({"drive_alert_mute": ["flock"]})
    assert player.step() == "preview" and len(player.queue.pending) == 0
    assert len(started) == 1 and "wrist-high" in started[0].argv[-1]


@pytest.mark.parametrize("setting", ["drive_alert_skip", "ignore"])
@pytest.mark.parametrize("entry", ["B4:1E:52:00:00:01", "Camera 1"])
def test_new_device_filters_cancel_already_queued_immediate_audio(tmp_path, monkeypatch, setting, entry):
    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    watched = watch(tmp_path, clock, player=player, fresh=True)
    watched.offer_wifi([wifi("B4:1E:52:00:00:01", "Camera 1")])
    watched.drain()
    assert player.queue.pending
    watched.configure({setting: [entry]})
    assert player.step() is None and not started and not player.queue.pending


def test_drive_filter_changes_preserve_recon_audio_and_previews(tmp_path, monkeypatch):
    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    watched = watch(tmp_path, clock, player=player, fresh=True)
    watched.offer_wifi([wifi("B4:1E:52:00:00:01")])
    watched.drain()
    assert player.play("caw", kind="recon-flock", distinct=True) and player.play("wrist", preview=True)
    watched.configure({"ignore": ["B4:1E:52:00:00:01"]})
    assert player.step() == "preview"
    started[-1].code = 0
    assert player.step() == "recon-flock"
    started[-1].code = 0
    assert player.step() is None and len(started) == 2


@pytest.mark.parametrize("setting", [{"drive_alert_min": "high"}, {"drive_alert_floor": -50}])
def test_stricter_evidence_or_signal_filters_cancel_pending_audio(tmp_path, monkeypatch, setting):
    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    watched = watch(tmp_path, clock, player=player, fresh=True)
    watched.offer_wifi([wifi("B4:1E:52:00:00:01", rssi=-60)])
    watched.drain()
    assert player.queue.pending
    watched.configure(setting)
    assert player.step() is None and not started


def test_removing_a_watch_pattern_cancels_its_waiting_my_alert(tmp_path, monkeypatch):
    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    watched = watch(tmp_path, clock, player=player, fresh=True, drive_watch=["Patrol*"])
    watched.offer_wifi([wifi("00:11:22:33:44:55", "Patrol 1")])
    watched.drain()
    assert player.queue.pending
    watched.configure({"drive_watch": []})
    assert player.step() is None and not started


@pytest.mark.parametrize("setting,expected", [("ignore", "mine"), ("drive_alert_skip", None)])
def test_queued_my_alerts_keep_the_ignore_override_but_obey_device_silence(tmp_path, monkeypatch, setting, expected):
    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    watched = watch(tmp_path, clock, player=player, fresh=True, drive_watch=["Patrol"])
    watched.offer_wifi([wifi("00:11:22:33:44:55", "Patrol")])
    watched.drain()
    watched.configure({"drive_watch": ["Patrol"], setting: ["Patrol"]})
    assert player.step() == expected
    assert len(started) == (1 if expected else 0)


def test_urgent_audio_does_not_erase_the_distinct_tone_it_interrupts(tmp_path, monkeypatch):
    player, clock, started = player_rig(tmp_path, monkeypatch)
    assert player.play("owl", kind="flock", priority=90, distinct=True) and player.step() == "flock"
    clock.advance(0.1)
    assert player.play("yelp", kind="axon", priority=99, distinct=True) and player.step() == "axon"
    assert started[0].ended
    started[1].code = 0
    assert player.step() == "flock" and started[2].argv == started[0].argv


def test_distinct_audio_retry_keeps_the_original_thirty_second_deadline(tmp_path, monkeypatch):
    player, clock, started = player_rig(tmp_path, monkeypatch)
    assert player.play("owl", kind="flock", distinct=True) and player.step() == "flock"
    started[0].code = 1
    clock.advance(tones.EXPIRE_SECONDS + 1)
    assert player.step() is None
    clock.advance(tones.RETRY_SECONDS[0])
    assert player.step() == "flock" and started[1].argv == started[0].argv
    started[1].code = 1
    clock.advance(tones.DISTINCT_EXPIRE_SECONDS)
    assert player.step() is None and not player.queue.pending


def test_a_large_distinct_burst_has_bounded_memory_and_keeps_priority(tmp_path):
    queue = tones.ToneQueue()
    for _ in range(10 * tones.MAX_PENDING):
        assert queue.request("flock", ("caw", "medium"), 90, 0, distinct=True)
        assert len(queue.pending) <= tones.MAX_PENDING
    assert queue.dropped == 9 * tones.MAX_PENDING
    assert queue.request("axon", ("siren", "medium"), 99, 0, distinct=True)
    key, _, sound = queue.take(0)
    assert queue.kind(key) == "axon" and sound == ("siren", "medium") and not queue.last
    queue.best(tones.DISTINCT_EXPIRE_SECONDS + 1)
    assert not queue.pending


def test_switching_from_calm_to_immediate_uses_the_new_policy_at_once(tmp_path):
    watched = watch(tmp_path, fresh=True, drive_alert_pacing="calm")
    watched.offer_wifi([wifi("B4:1E:52:00:00:01")])
    watched.drain()
    assert watched.player.calls == []
    watched.configure({"drive_alert_pacing": "immediate"})
    watched.offer_wifi([wifi("B4:1E:52:00:00:02")])
    watched.drain()
    assert watched.player.calls == [("caw", "flock")]


def test_recon_uses_immediate_distinct_tones_and_still_deduplicates_devices(tmp_path, monkeypatch):
    from quartermaster.modes.recon_engine import AlertSound
    from tests.test_recon import make

    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    mode = make(tmp_path, {"drive_alert_sounds": {"flock": "owl"}}, clock=clock)
    mode.sound = AlertSound(player)
    mode.start()
    try:
        devices = [wifi("B4:1E:52:00:00:%02X" % i) for i in range(3)]
        mode.observe("wifi", devices[0])
        assert player.step() == "recon-flock"
        clock.advance(0.1)
        for device in devices:
            mode.observe("wifi", device)
        assert len(mode.alerts) == 3 and len(player.queue.pending) == 2
        for _ in range(2):
            started[-1].code = 0
            assert player.step() == "recon-flock"
        assert len(started) == 3 and all("owl-medium" in child.argv[-1] for child in started)
    finally:
        mode.stop()


def test_recon_reads_changed_pacing_and_stop_cancels_its_backlog(tmp_path, monkeypatch):
    from quartermaster.modes.recon_engine import AlertSound
    from tests.test_recon import make

    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    mode = make(tmp_path, {"drive_alert_pacing": "calm"}, clock=clock)
    mode.sound = AlertSound(player)
    mode.start()
    try:
        mode.observe("wifi", wifi("B4:1E:52:00:00:00"))
        mode.observe("wifi", wifi("B4:1E:52:00:00:01"))
        assert len(player.queue.pending) == 1 and not mode.sound.immediate
        assert player.step() == "recon-flock"
        mode.cfg["drive_alert_pacing"] = "immediate"
        mode.observe("wifi", wifi("B4:1E:52:00:00:02"))
        mode.observe("wifi", wifi("B4:1E:52:00:00:03"))
        assert len(player.queue.pending) == 2 and mode.sound.immediate
        assert player.play("wrist", preview=True)
        mode.stop()
        assert started[0].ended and len(player.queue.pending) == 1
        assert player.step() == "preview"
    finally:
        mode.stop()


@pytest.mark.parametrize("key,value", [("recon_sound", False), ("drive_alert_volume", "off"),
                                     ("drive_alert_volume", "low"), ("drive_alert_pacing", "calm"),
                                     ("recon_display_min", "high"), ("recon_alert_min", "high")])
def test_live_recon_audio_controls_cancel_current_and_waiting_sounds(tmp_path, monkeypatch, key, value):
    from quartermaster.modes.recon_engine import AlertSound
    from tests.test_ui import make_app

    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    app = make_app(tmp_path)
    app.recon.sound = AlertSound(player)
    app.start_recon()
    try:
        app.recon.observe("wifi", wifi("B4:1E:52:00:00:01"))
        assert player.step() == "recon-flock"
        app.recon.observe("wifi", wifi("B4:1E:52:00:00:02"))
        assert player.play("caw", kind="flock", distinct=True) and player.play("wrist", preview=True)
        app.change("theme", "light")
        assert not started[0].ended and len(player.queue.pending) == 3
        app.change(key, value)
        assert started[0].ended and len(player.queue.pending) == 2
        assert player.step() == "preview"
        started[-1].code = 0
        assert player.step() == "flock"
        started[-1].code = 0
        assert player.step() is None
    finally:
        app.shutdown()


@pytest.mark.parametrize("setting", ["mute", "tone", "watch list"])
def test_live_recon_category_changes_preserve_other_sounds(tmp_path, monkeypatch, setting):
    from quartermaster.modes.recon_engine import AlertSound
    from tests.test_ui import make_app

    player, clock, started = player_rig(tmp_path / "tones", monkeypatch)
    app = make_app(tmp_path)
    app.recon.sound = AlertSound(player)
    app.start_recon()
    try:
        app.recon.observe("wifi", wifi("B4:1E:52:00:00:01"))
        assert player.step() == "recon-flock"
        app.recon.observe("wifi", wifi("B4:1E:52:00:00:02"))
        app.recon.observe("ble", AXON_BLE)
        assert player.play("caw", kind="flock", distinct=True) and player.play("wrist", preview=True)
        if setting == "mute":
            app.change("drive_alert_mute", ["flock"])
        elif setting == "tone":
            app.change("drive_alert_sounds", {"flock": "owl"})
        else:
            app.change("recon_categories", [kind for kind in app.cfg["recon_categories"] if kind != "flock"])
        assert started[0].ended and len(player.queue.pending) == 3
        for expected in ("preview", "recon-axon", "flock"):
            assert player.step() == expected
            started[-1].code = 0
        assert player.step() is None
    finally:
        app.shutdown()
