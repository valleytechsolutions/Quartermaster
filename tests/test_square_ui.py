import pytest

from quartermaster.alerts import drive_watch, recon
from quartermaster.online import accounts, uploads
from quartermaster.system import powerguard
from quartermaster.ui import gfx, recon_screens, screens
from quartermaster.ui.keys import Key
from tests.fakes import Display, NO_FIX
from tests.test_core import NOW
from tests.test_ui import make_app, press, screen_text, settle, typed
from tests.test_uploads import KEYS
from tools import render_screens


@pytest.fixture(params=[128, 240])
def app(request, monkeypatch, tmp_path):
    monkeypatch.setattr(Display, "profile", {128: "st7735-128", 240: "st7789-240"}[request.param], raising=False)
    monkeypatch.setattr(Display, "width", request.param, raising=False)
    monkeypatch.setattr(Display, "height", request.param, raising=False)
    return make_app(tmp_path)


def on_hat(app, monkeypatch):
    """Each text the HAT draws now, as (text, left edge, right edge, color). The wider panel that a HAT crops
    is left out."""
    found, put = [], gfx.Canvas.put

    def record(canvas, xy, text, f, fill=gfx.TEXT, anchor="la"):
        if canvas.image.size == (app.display.width, app.display.width):
            found.append((text,) + canvas.ink(xy, text, f, anchor) + (fill,))
        return put(canvas, xy, text, f, fill, anchor)
    with monkeypatch.context() as patch:
        patch.setattr(gfx.Canvas, "put", record)
        app.compose()
    assert all(0 <= left and right <= app.display.width for _, left, right, _ in found), found
    return found


def words(found):
    return " ".join(text for text, *_ in found)


def test_hat_menu_and_native_frames(app):
    for index, (_, label, _) in enumerate(screens.Home.TILES):
        assert app.screen.index == index
        img = app.compose()
        assert img.size == (app.display.width, app.display.height)
        if label == "Settings":
            press(app, "ENTER")
            assert isinstance(app.screen, screens.Settings)
            press(app, "DOWN", "ENTER")
            assert isinstance(app.screen, screens.Picker)
            press(app, "ESC", "ESC")
        press(app, "DOWN")
    assert app.screen.index == 0
    app.busy("Starting wardrive…")
    assert app.display.last.size == img.size


def test_hat_uploads_scrolls_all_three_services_without_panning(app, monkeypatch):
    app.open("Uploads")
    status = app.upload_status()
    status.update(auto=False, keys=2, files=5)
    status["services"]["wigle"].update(configured=True, sent=5, last="Five logs received")
    status["services"]["wdgwars"].update(configured=True, blocked=True)
    app.tests["wdgwars"] = (uploads.AUTH, "The service refused the saved key")
    monkeypatch.setattr(app, "upload_status", lambda: status)
    first = words(on_hat(app, monkeypatch))
    assert "Mode: Manual" in first and "WiGLE: KEY SAVED" in first
    scroll = [first]
    for _ in range(24):
        press(app, "DOWN")
        scroll.append(words(on_hat(app, monkeypatch)))
    shown = " ".join(scroll).replace("\u00a0", " ")
    for text in ("5 sent", "Five logs received", "WDGWars: KEY REFUSED", "Wardrift: NO KEY"):
        assert text in shown
    assert "The service refused" in shown and "saved key" in shown
    assert not app.square.mode and not app.sent
    press(app, "ESC")
    assert isinstance(app.screen, screens.Home)


def test_hat_updates_show_the_diy_install_note_and_result_color(app, monkeypatch):
    monkeypatch.setattr(app, "update_state", lambda: ("latest", "You have the latest version."))
    app.push(screens.Updates())
    first = on_hat(app, monkeypatch)
    assert any("latest" in text and color == gfx.GREEN for text, _, _, color in first)
    scroll = [words(first)]
    for _ in range(8):
        press(app, "DOWN")
        scroll.append(words(on_hat(app, monkeypatch)))
    shown = " ".join(scroll)
    assert "Use the DIY package to update your Pi." in shown
    assert "never downloads anything." in shown
    press(app, "ESC")
    assert isinstance(app.screen, screens.Home)


def test_hat_name_row_keeps_a_long_node_name_clear_of_its_label(app, monkeypatch):
    from quartermaster.system.config import NODE_NAME_MAX

    ui, name = app.square, "W" * NODE_NAME_MAX
    canvas = ui.canvas()
    ink = {}

    def record(xy, text, face, color, anchor="la"):
        ink[text] = canvas.ink(xy, text, face, anchor)

    monkeypatch.setattr(canvas, "put", record)
    ui.rows(canvas, [("Name", name, gfx.GOLD)], 0)
    value = next(text for text in ink if text.startswith("W"))
    assert 0 <= ink["Name"][0] < ink["Name"][1] < ink[value][0] < ink[value][1] <= ui.size
    assert value == name or value.endswith("…")


def test_hat_wardrive_actions_and_confirm(app):
    press(app, "ENTER")
    assert app.wardriving
    press(app, "TAB", "ENTER")
    assert app.screen.filter == "wifi"
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Confirm)
    assert app.screen.choice == 1 and app.screen.labels == ("Cancel", "Stop + save", "Stop, don't save")
    press(app, "DOWN")
    assert app.screen.choice == 1
    press(app, "RIGHT")
    assert app.screen.choice == 2
    press(app, "RIGHT")
    assert app.screen.choice == 0
    press(app, "RIGHT", "ENTER")
    assert isinstance(app.screen, screens.Summary)
    assert not app.wardriving


def test_hat_can_quiet_a_drive_before_a_banner_and_open_keys_from_the_summary(app):
    press(app, "ENTER", "TAB")
    assert not app.banners()
    labels = [label for label, _ in app.square.actions]
    assert labels.count("Quiet 10 min") == 1
    press(app, *(["DOWN"] * labels.index("Quiet 10 min")), "ENTER")
    assert app.drive.watch.quiet_left() > 0
    press(app, "TAB")
    labels = [label for label, _ in app.square.actions]
    assert "Quiet 10 min" not in labels
    press(app, *(["DOWN"] * labels.index("End quiet")), "ENTER")
    assert app.drive.watch.quiet_left() == 0
    press(app, "ENTER", "ENTER", "TAB")
    assert isinstance(app.screen, screens.Summary)
    labels = [label for label, _ in app.square.actions]
    press(app, *(["DOWN"] * labels.index("Keys")), "ENTER")
    assert isinstance(app.screen, screens.Keys)


def test_hat_throws_a_wardrive_away_with_the_stick_after_asking_once(app, drawn):
    press(app, "ENTER")
    assert app.wardriving
    press(app, "ENTER")
    text = screen_text(app, drawn).replace("\n", " ")
    assert "‹ Stop + save ›" in text and "The log is saved and sent to your upload sites." in text
    press(app, "RIGHT")
    text = screen_text(app, drawn).replace("\n", " ")
    assert "‹ Stop, don't save ›" in text and app.screen.choice == 2
    assert "The wardrive stops and is thrown away. You are asked once more first." in text
    assert "saved" not in text and "upload" not in text
    press(app, "RIGHT")
    text = screen_text(app, drawn).replace("\n", " ")
    assert "‹ Cancel ›" in text and "The log is saved and sent to your upload sites." in text
    press(app, "LEFT", "ENTER")
    assert app.screen.title == "Throw away this wardrive?" and app.screen.choice == 0 and app.wardriving
    text = screen_text(app, drawn).replace("\n", " ")
    assert "Throw away this wardrive?" in text and "412 networks will be lost." in text
    press(app, "ENTER")
    assert app.wardriving and isinstance(app.screen, screens.Wardrive)
    assert list(app.logs_dir.glob(".quartermaster_*.part"))
    press(app, "ENTER", "RIGHT", "ENTER", "RIGHT", "ENTER")
    assert not app.wardriving and isinstance(app.screen, screens.Home)
    assert app.toast_text == "Wardrive thrown away. Nothing was saved."
    assert [path for path in app.root.rglob("*") if path.is_file() and path.name != "config.json"] == []


def test_optional_battery_and_receivers_on_wardrive(app, drawn, monkeypatch):
    app.hw.battery = None
    assert "%" not in screen_text(app, drawn)
    app.hw.battery = {"percent": 17, "charging": False}
    assert "17%" in screen_text(app, drawn)
    press(app, "ENTER")
    status = app.drive.status()
    status.update(aircraft=23, adapters=status["adapters"] + [{"method": "node"}])
    monkeypatch.setattr(app.drive, "status", lambda: status)
    assert "Aircraft 23 · 1 node" in screen_text(app, drawn)
    press(app, "ENTER", "ENTER")


def test_pi_hardware_choices_and_gps_help(app, drawn):
    app.cfg.update(lora=True, drive_alert_types=["lorawan", "mine"])
    app.hw.gps_ports = []
    app.gps.fix = NO_FIX
    assert "USB GPS" in screens.gps_wait(app, {"gps": NO_FIX, "gps_weak": False})[1]
    app.open("Settings")
    entries = {key: (choices, note) for key, _, choices, note in app.screen.items}
    assert "lora" not in entries and "gps_power" not in entries
    assert "/dev/ttyS0" not in dict(entries["gps_source"][0])
    assert "Cap" not in str(entries["gps_source"])
    assert app.screen.value(app, "drive_alert_types").startswith("1 of ")
    for name in (recon_screens.Categories, recon_screens.AlertTypes):
        screen = name()
        app.push(screen)
        options = drive_watch.TYPES if name is recon_screens.AlertTypes else drive_watch.KINDS
        for i in range(len(options) - 1):
            screen.index = i
            assert "LoRaWAN networks" not in screen_text(app, drawn)
        app.pop()
    app.open("Hardware")
    app.hw.adapters = [dict(app.hw.adapters[0], external=False, bands=["2.4", "5"], band_label="dual-band")]
    cards = app.screen.cards(app)
    assert all(card["tag"] != "LORA" for card in cards)
    assert "gpsd" in next(card["detail"] for card in cards if card["tag"] == "GPS")
    assert "2.4 / 5 GHz" in screen_text(app, drawn)


def test_hat_ok_starts_recon_from_its_start_screen(app):
    app.open("Recon")
    assert isinstance(app.screen, recon_screens.Recon) and not app.recon_running
    press(app, "ENTER")
    assert app.recon_running
    press(app, "ENTER")
    assert app.recon_running
    app.stop_recon()


def test_hat_recon_ready_status_wraps_and_scrolls_before_start(app, monkeypatch):
    app.open("Recon")
    assert "Radios:" in words(on_hat(app, monkeypatch))
    for _ in range(16):
        press(app, "DOWN")
    text = words(on_hat(app, monkeypatch))
    assert "Log: Flagged devices, in quartermaster/recon" in text and "OK start" in text
    press(app, "ENTER")
    assert app.recon_running
    app.stop_recon()


def test_hat_recon_shows_counts_and_keeps_the_selected_row_when_order_changes(app, monkeypatch):
    app.open("Recon")
    press(app, "ENTER")
    screen, r = app.screen, app.recon
    devices = [{"transport": "wifi", "address": "02:00:00:00:00:%02x" % i, "name": "Test %d" % i}
               for i in range(8)]
    monkeypatch.setattr(r, "device_list", lambda all_devices, order: list(devices) if all_devices else [])
    monkeypatch.setattr(r, "summary", lambda: dict(flagged=0, strong=0, wifi=8, ble=0, flagged_total=0))
    app.toast_until = 0
    text = words(on_hat(app, monkeypatch))
    assert "Flagged 0 Strong 0 Wi-Fi 8" in text and "Nothing flagged nearby" in text
    assert "K3 → All for 8 heard." in text
    press(app, "A", "DOWN", "DOWN")
    assert screen.chosen == ("wifi", devices[2]["address"])
    devices.reverse()
    text = words(on_hat(app, monkeypatch))
    assert "Test 2" in text and "OK details" in text and screen.chosen == ("wifi", devices[5]["address"])
    assert "Pan details" in [label for label, key in app.square.options(app)]
    press(app, "ENTER")
    assert isinstance(app.screen, recon_screens.ReconDetail) and app.screen.key == screen.chosen
    app.stop_recon()


def test_hat_can_pan_the_entire_detail_view(app):
    press(app, "H", "TAB", "ENTER")
    assert app.square.mode == "pan"
    press(app, *["RIGHT"] * 8, *["DOWN"] * 8)
    assert app.square.x + app.display.width == 320
    assert app.square.y + app.square.bottom - app.square.top >= 155
    press(app, *["LEFT"] * 8, *["UP"] * 8, "ESC")
    assert app.square.x == 0 and not app.square.mode
    assert isinstance(app.screen, screens.Hardware)
    press(app, "ESC")
    assert isinstance(app.screen, screens.Home)


def test_hat_text_entry_without_an_external_keyboard(app):
    saved = []
    app.push(screens.TextInput("Device name", saved.append))
    press(app, "TAB", "RIGHT", "RIGHT", "RIGHT", "ENTER", "RIGHT", "ENTER")
    assert app.screen.value == "ab"
    press(app, "TAB", "ENTER")
    assert saved == ["ab"]


def test_hat_masks_keys_while_typing(app, drawn):
    app.open("Keys")
    press(app, "DOWN", "DOWN", "ENTER")
    assert isinstance(app.screen, screens.TextInput) and app.screen.secret
    typed(app, "secret-token")
    rendered = screen_text(app, drawn)
    assert "secret-token" not in rendered and "••••" in rendered
    assert app.screen.value == "secret-token"


def test_the_picture_of_both_hats_in_the_diy_guide_comes_from_the_screenshot_tool(tmp_path, drawn):
    from PIL import Image
    from tools import render_screens
    picture = render_screens.hats(tmp_path / "hats")
    with Image.open(render_screens.ROOT / "docs" / "screens" / "waveshare-preview.png") as shipped:
        assert picture.size == shipped.size == (1290, 550)
    assert drawn.count("‹ Stop + save ›") == 2 and "Stop the wardrive?" in drawn
    for line, size in enumerate((128, 240)):
        for column, name in enumerate(render_screens.HAT_TILES):
            assert "%s %d" % (name, size) in drawn
            shown = size * (256 // size)
            tile = picture.crop((column * 258, line * 275, column * 258 + shown, line * 275 + shown))
            assert len(tile.getcolors(100000)) > 8 and tile.getpixel((2, 2)) != render_screens.HAT_GROUND
            assert picture.getpixel((column * 258 + 257, line * 275 + 100)) == render_screens.HAT_GROUND


def test_k3_quiet_and_dismiss_work_after_the_banner_has_gone_and_never_reach_the_screen(app, monkeypatch):
    from quartermaster.ui import app as app_module
    monkeypatch.setattr(app_module, "BANNER_GRACE", 0.0)
    press(app, "ENTER", "ESC")
    assert app.wardriving and isinstance(app.screen, screens.Home)
    watch, clock = app.drive.watch, app.drive.watch.monotonic
    render_screens.flock(app)
    press(app, "TAB")
    labels = [label for label, _ in app.square.actions]
    assert labels[-2:] == ["Dismiss alert", "Quiet 10 min"]
    monkeypatch.setattr(watch, "monotonic", lambda: clock() + 30)
    app.compose()
    assert not app.banners()
    press(app, *["DOWN"] * labels.index("Quiet 10 min"), "ENTER")
    assert isinstance(app.screen, screens.Home) and watch.quiet_left() > 0
    assert app.toast_text == "Quiet for 10 min. Alerts are still listed."
    watch.quiet()
    render_screens.flock(app)
    press(app, "TAB")
    labels = [label for label, _ in app.square.actions]
    press(app, *["DOWN"] * labels.index("Dismiss alert"), "ENTER")
    assert isinstance(app.screen, screens.Home) and recon_screens.drive_alert(app) is None
    assert watch.quiet_left() == 0 and app.running
    press(app, "TAB")
    assert "Dismiss alert" not in [label for label, _ in app.square.actions]


def test_the_hat_wardrive_says_once_what_the_power_guard_did_and_that_no_speaker_was_found(app, drawn):
    press(app, "ENTER")
    app.drive.guard.notice = {"id": 1, "kind": "over", "text": powerguard.WORDS["over"]}
    assert powerguard.WORDS["over"] in screen_text(app, drawn).replace("\n", " ")
    app.toast_until = 0
    app.drive.watch.no_speaker = True
    assert "No speaker found: alerts show on screen only" in screen_text(app, drawn).replace("\n", " ")
    app.toast_until = 0
    text = screen_text(app, drawn).replace("\n", " ")
    assert "No speaker" not in text and "Too many adapters" not in text


def test_hat_keys_say_which_are_saved_and_what_the_last_test_said(app, monkeypatch):
    app.open("Keys")
    assert "Scan a QR code, then paste all your keys in a web page." in words(on_hat(app, monkeypatch))
    press(app, "DOWN")
    assert ("Not set", gfx.MUTED) in [(text, fill) for text, _, _, fill in on_hat(app, monkeypatch)]
    assert "Press K3 and choose Test to check it." in words(on_hat(app, monkeypatch))
    app.save_key("wigle_name", "AID0f1e2d3c4b5a6978")
    app.save_key("wigle_token", "5a4b3c2d1e0f")
    press(app, "TAB")
    labels = [label for label, _ in app.square.actions]
    press(app, *["DOWN"] * labels.index("Test"), "ENTER")
    settle(app)
    app.toast_until = 0
    found = [(text, fill) for text, _, _, fill in on_hat(app, monkeypatch)]
    assert (accounts.masked("AID0f1e2d3c4b5a6978"), gfx.GREEN) in found
    assert "Signed in to wigle" in " ".join(text for text, fill in found if fill == gfx.GREEN)


def test_hat_details_wrap_to_the_screen_in_the_colors_of_their_rows(tmp_path, app, monkeypatch, drawn):
    render_screens.old_logs(tmp_path / "logs app")
    app = make_app(tmp_path / "logs app", keys=KEYS)
    app.open("Logs")
    press(app, "DOWN", "ENTER")
    assert isinstance(app.screen, screens.LogDetail)
    found = []
    for _ in range(12):
        found += on_hat(app, monkeypatch)
        press(app, "DOWN")
    refused = " ".join(text for text, _, _, fill in found if fill == gfx.RED)
    assert "WDGWars refused the file (400): bad header" in refused
    assert "quartermaster_" in words(found) and "↕ scroll · K3 actions" in words(found)
    app.push(screens.Tips())
    assert "↕ scroll · K2 back" in words(on_hat(app, monkeypatch))
    app.start_wardrive()
    render_screens.flock(app)
    app.push(recon_screens.DriveAlertDetail(app.drive.watch.alert_list()[0]))
    found = on_hat(app, monkeypatch)
    assert ("Kind: Flock camera", gfx.RED) in [(text, fill) for text, _, _, fill in found]
    assert "↕ scroll · K3 actions" in words(found)
    app.stop_wardrive()


def heard_closer(app, monkeypatch, beacon=None):
    """A camera heard twelve times in 24 seconds, each time a little stronger."""
    app.start_recon()
    r, now = app.recon, app.recon.clock()
    for step in range(12):
        r.observe("wifi", {"bssid": "B4:1E:52:3A:10:07", "ssid": "Flock-3A1007", "rssi": -74 + step * 2, "channel": 6,
                           "frequency": 2437, "security": "WPA2", "band": "2.4"}, now=now - 24 + step * 2)
    if beacon:
        device = r.device
        monkeypatch.setattr(r, "device", lambda *key: dict(device(*key), beacon=beacon))
    return recon_screens.Finder("wifi", "B4:1E:52:3A:10:07")


def test_the_hat_finder_shows_the_trend_the_peak_and_a_rough_distance(app, monkeypatch):
    app.push(heard_closer(app, monkeypatch, beacon={"measured_power": -59}))
    found = on_hat(app, monkeypatch)
    shown = {text: fill for text, _, _, fill in found}
    assert shown["WARMER"] == gfx.GREEN and shown["-52"] == gfx.GREEN and "peak -52 dBm" in shown
    assert any(text.startswith("≈ ") and text.endswith(" (rough)") for text in shown)
    assert "Flock-3A1007" in shown and "K2 back · K3 actions" in shown
    monkeypatch.setattr(app.recon, "device", lambda *key: None)
    assert "Device lost It has not been heard for a while." in words(on_hat(app, monkeypatch))


def test_the_cardputer_finder_still_draws_what_it_drew_before(tmp_path, monkeypatch):
    app = make_app(tmp_path / "cardputer")
    assert app.square is None
    app.push(heard_closer(app, monkeypatch, beacon={"measured_power": -59}))
    texts = {}
    put = gfx.Canvas.put

    def record(canvas, xy, text, f, fill=gfx.TEXT, anchor="la"):
        texts[text] = (xy, fill, anchor)
        return put(canvas, xy, text, f, fill, anchor)
    monkeypatch.setattr(gfx.Canvas, "put", record)
    app.compose()
    y = screens.TOP + 18
    assert texts["WARMER"] == ((gfx.W - 10, y + 4), gfx.GREEN, "ra")
    assert texts["peak -52 dBm"] == ((gfx.W - 10, y + 24), gfx.MUTED, "ra")
    rough = "≈ %s (rough)" % gfx.human_distance(recon.distance_from_rssi(-52, -59))
    assert texts[rough] == ((gfx.W - 10, y + 36), gfx.FAINT, "ra")


def test_the_hat_summary_shows_every_number_and_where_the_log_goes(app, monkeypatch):
    press(app, "ENTER", "ENTER", "ENTER")
    assert isinstance(app.screen, screens.Summary)
    app.screen.s.update(aircraft=23, files=3)
    found = []
    for _ in range(12):
        found += on_hat(app, monkeypatch)
        press(app, "DOWN")
    text = words(found)
    for label, value in app.screen.rows():
        assert label in text and value.replace("  ", " ") in text.replace("  ", " "), (label, value)
    assert app.screen.sentence(app)[0] in text and "OK menu · K3 actions" in text
    press(app, *["UP"] * 12)
    assert app.square.detail_line == 0


@pytest.mark.parametrize("make", [screens.IgnoreList, recon_screens.MyAlerts, recon_screens.SkipList])
def test_an_empty_list_on_a_hat_says_all_of_what_it_says_on_the_cardputer(app, monkeypatch, make):
    app.cfg.update(ignore=[], drive_watch=[], drive_alert_skip=[])
    app.push(make())
    plain = gfx.Canvas()
    app.screen.render(plain, app)
    title, detail = plain.empty
    assert "%s %s K2 back" % (title, detail) in words(on_hat(app, monkeypatch))


def test_every_pi_setting_says_all_of_its_help_on_a_hat(app, drawn):
    app.open("Settings")
    for index, (key, _, _, help_text) in enumerate(app.screen.items):
        if key is not None:
            app.screen.index = index
            assert help_text in screen_text(app, drawn).replace("\n", " "), key


def test_hat_watch_list_shows_the_selected_name_and_state_without_panning(app, monkeypatch):
    app.cfg["recon_categories"] = []
    screen = recon_screens.Categories()
    app.push(screen)
    names = screens.supported_alerts(app, drive_watch.KINDS)
    for index, name in enumerate(names):
        screen.index = index
        text = words(on_hat(app, monkeypatch))
        assert drive_watch.NAMES[name] in text
        if name in recon.CATEGORIES:
            assert "Off" in text
            press(app, "ENTER")
            assert "On" in words(on_hat(app, monkeypatch))
            press(app, "ENTER")
        else:
            assert "Wardrive only" in text
            press(app, "ENTER")
        assert app.cfg["recon_categories"] == []


def test_hat_alert_menu_shows_the_selected_tone_and_mute_setting(app, monkeypatch):
    screen = recon_screens.AlertTypes()
    app.push(screen)
    names = screens.supported_alerts(app, drive_watch.TYPES)
    for index, name in enumerate(names):
        screen.index = index
        text = words(on_hat(app, monkeypatch))
        assert drive_watch.NAMES[name] in text
        assert recon_screens.tones.name(recon_screens.tone_of(app, name)) in text
    press(app, "T")
    assert "Tone off" in words(on_hat(app, monkeypatch))


def test_the_hat_logs_tell_an_aircraft_log_from_a_wardrive_and_say_when_an_upload_was_refused(tmp_path, app,
                                                                                              monkeypatch):
    app = make_app(tmp_path / "logs app", keys=KEYS)
    app.logs_dir.mkdir(parents=True, exist_ok=True)
    for name in ("quartermaster_20261118-110640.wigle.csv", "quartermaster_20261118-110640.aircraft.json.gz"):
        (app.logs_dir / name).write_bytes(b"x" * 4096)
    app.uploader.ledger.record("quartermaster_20261118-110640.wigle.csv", "wdgwars",
                               uploads.Outcome(uploads.REJECTED, "WDGWars refused the file: bad header"), NOW)
    app.open("Logs")
    found = [(text, fill) for text, _, _, fill in on_hat(app, monkeypatch)]
    assert ("refused", gfx.RED) in found and ("AIR", gfx.GOLD) not in found
    press(app, "DOWN")
    found = [(text, fill) for text, _, _, fill in on_hat(app, monkeypatch)]
    assert ("AIR", gfx.GOLD) in found and ("waiting", gfx.AMBER) in found and ("refused", gfx.RED) not in found


def test_up_scrolls_a_long_question_back_at_once_however_far_down_was_pressed(app, drawn):
    app.confirm("Delete this log?", "The file is removed from this device. Sites that already have it keep their "
                "copy. " * 6, "Delete", lambda: None, danger=True)
    first = screen_text(app, drawn)
    press(app, *["DOWN"] * 30)
    bottom = screen_text(app, drawn)
    press(app, "UP")
    assert screen_text(app, drawn) not in (first, bottom)
    press(app, *["UP"] * 30)
    assert screen_text(app, drawn) == first


def test_holding_the_stick_moves_on_but_a_held_key_never_opens_the_k3_choice(app):
    app.keyboard.queue.extend([Key("DOWN"), Key("DOWN", repeat=True), Key("DOWN", repeat=True)])
    press(app)
    assert app.screen.index == 3 and isinstance(app.screen, screens.Home)
    press(app, "TAB")
    app.keyboard.queue.extend([Key("ENTER", repeat=True)])
    press(app)
    assert app.square.mode == "actions"
