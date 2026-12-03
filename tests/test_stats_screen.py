"""The Stats tile and its four pages, on the CardputerZero and on both HATs, and Keys under Settings."""

import json
import time

import pytest

from quartermaster import accounts, config, stats
from quartermaster.ui import gfx, screens, stats_screen
from quartermaster.ui.keys import Key
from tests import test_pi_words
from tests.test_pi_words import act
from tests.test_stats import KEYS, NUMBERS, SESSION, Answers, Clock, NoLogos, finish
from tests.test_themes import SAME_IN_EVERY_THEME, Seen
from tests.test_ui import make_app, press, screen_text

device = test_pi_words.device

WEEK = {"wigle": 2607, "wdgwars": 1840, "wardrift": 1312}
BIG = {
    "wigle": {"user": "w" * 40, "wifi": 999999999999999, "wifi_all": 999999999999999, "bluetooth": 888888888888888,
              "cell": 777777777777777, "locations": 999999999999999, "month": 999999999999999,
              "last_month": 999999999999999, "rank": 999999999999999, "month_rank": 999999999999999,
              "prev_rank": 1, "prev_month_rank": 1, "first": "1999-01-01", "last": "2026-12-01"},
    "wdgwars": {"user": "W" * 40, "total": 999999999999999, "wifi": 999999999999999, "ble": 999999999999999,
                "aircraft": 999999999999999, "mesh": 999999999999999, "badges": 999999999999999,
                "gang": "G" * 40, "rank": 999999999999999, "level": 999999999999999, "new_used": 999999999999999,
                "new_cap": 999999999999999, "since": "1999-01-01"},
    "wardrift": {"user": "M" * 40, "hero": "H" * 40, "class": "C" * 40, "faction": "F" * 40,
                 "level": 999999999999999, "coin": 999999999999999, "to_next": 999999999999999,
                 "networks": 999999999999999, "routes": 999999999999999, "threats": 999999999999999,
                 "streak": 999999999999999, "exp": 999999999999999, "since": "1999-01-01"},
}
ODD = {
    "wigle": {"wifi": -5, "month": -3, "last_month": -9, "rank": 0, "prev_rank": -4, "locations": -1},
    "wdgwars": {"total": 0, "new_used": -4, "new_cap": 3, "badges": 0, "level": -1, "gang": "·"},
    "wardrift": {"networks": 0, "exp": -5, "to_next": 0, "level": -3, "streak": 1, "coin": -20},
}
ONLY = {"wigle": {"wifi": 7}, "wdgwars": {"total": 7}, "wardrift": {"networks": 7}}
NAMELESS = {"wigle": {"user": "blackbeard"}, "wdgwars": {"gang": "Night Owls"}, "wardrift": {"hero": "Calico"}}


def linked(tmp_path, keys=KEYS, signed_in=True, path=None):
    """An app whose Stats ask stand-in sites, with a clock the test moves. Not signed in to Wardrift when
    signed_in is False."""
    app = make_app(tmp_path, keys=keys)
    app.clock, app.sites = Clock(), Answers()
    app.stats = stats.Stats(path, clock=app.clock.time, mono=app.clock.mono, fetch=app.sites.fetch(),
                            logos=NoLogos())
    if signed_in:
        app.stats.data["wardrift_session"] = dict(SESSION)
    app.stats.on_change = lambda: app.call_soon(lambda: None)
    return app


def answered(app):
    """Wait for the sites that were asked, and let the screen hear of it."""
    finish()
    app.step(0)
    return app.compose()


def opened(app, page=0):
    """Stats, on one of its pages, with the answers of the sites in."""
    app.open("Stats")
    app.screen.page = page
    app.compose()
    answered(app)
    return app.screen


def grown(app):
    """A week of history under each site's main number, as the sample pictures have it."""
    for service, gain in WEEK.items():
        if service in app.stats.data["history"]:
            app.stats.data["history"][service].insert(
                0, [app.clock.now - 7 * 86400 + 3600, NUMBERS[service][stats.HEADLINE[service]] - gain])


def said(app, drawn):
    return screen_text(app, drawn).split("\n")


def inked(app, monkeypatch):
    """Each text the screen draws now, as (text, left edge, right edge, color), with every edge on the screen."""
    found, put = [], gfx.Canvas.put
    size = (app.display.width, app.display.height) if app.square else (gfx.W, gfx.H)

    def record(canvas, xy, text, f, fill=gfx.TEXT, anchor="la"):
        if canvas.image.size == size:
            found.append((text,) + canvas.ink(xy, text, f, anchor) + (fill,))
        return put(canvas, xy, text, f, fill, anchor)
    with monkeypatch.context() as patch:
        patch.setattr(gfx.Canvas, "put", record)
        app.compose()
    outside = [(text, left, right) for text, left, right, _ in found if left < 0 or right > size[0]]
    assert not outside, outside
    return found


def scrolled(app, drawn):
    """Everything a page says: on a HAT its list is scrolled to the end, on the CardputerZero it is one screen."""
    lines = said(app, drawn)
    if app.square:
        for _ in range(40):
            press(app, "DOWN")
            lines += said(app, drawn)
    return lines


def test_stats_is_on_the_menu_where_keys_was_and_counts_the_linked_sites(device, tmp_path, drawn):
    labels = [label for _, label, _ in screens.Home.TILES]
    assert labels == ["Wardrive", "Recon", "Logs", "Uploads", "Hardware", "Settings", "Stats", "Node"]
    assert screens.Home.TILES[6] == ("T", "Stats", "podium")
    assert not {letter for letter, _, _ in screens.Home.TILES} & set("FXZC")
    for keys, signed_in, words in ((None, False, "0 of 3 linked"), (KEYS, False, "2 of 3 linked"),
                                   (KEYS, True, "3 of 3 linked"), (None, True, "1 of 3 linked")):
        app = linked(tmp_path / words[0] / str(signed_in), keys, signed_in)
        app.screen.index = 6
        lines = said(app, drawn)
        assert "Stats" in lines and words in lines and "Keys" not in lines
        assert app.sites.asked == [], "the menu asks no site"
        press(app, "ENTER")
        assert isinstance(app.screen, stats_screen.StatsPages) and len(app.stack) == 2
        press(app, "ESC")
        assert isinstance(app.screen, screens.Home)
    if device == "cardputer":
        press(app, "T")
        assert isinstance(app.screen, stats_screen.StatsPages)
        press(app, "ESC", "K")
        assert isinstance(app.screen, screens.Home) and len(app.stack) == 1


def test_keys_is_in_settings_directly_above_about_and_says_how_many_are_set(device, tmp_path, drawn):
    section, items = config.SECTIONS[-1]
    assert section == "KEYS AND ABOUT" and [item[0] for item in items] == ["check_updates", "keys", "about"]
    app = linked(tmp_path, dict(KEYS, wardrift_key=""))
    app.open("Settings")
    rows = [item[0] for item in app.screen.items]
    assert rows[-2:] == ["keys", "about"]
    press(app, "UP", "UP")
    assert app.screen.items[app.screen.index][0] == "keys" and app.screen.value(app, "keys") == "2 of 3 set"
    lines = said(app, drawn)
    assert "Keys" in lines and "2 of 3 set" in lines
    assert app.screen.hints(app) == [("OK", "Open"), ("F/X", "Move"), ("Esc", "Back")]
    assert device == "cardputer" or "↕ setting · OK open" in lines
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Keys) and app.screen.index == 0 and len(app.stack) == 3
    app.save_key("wardrift_key", "wdk_live_1234567890")
    press(app, "ESC")
    assert isinstance(app.screen, screens.Settings) and app.screen.items[app.screen.index][0] == "keys"
    assert "3 of 3 set" in said(app, drawn)
    press(app, "DOWN")
    assert app.screen.hints(app)[0] == ("OK", "Open")
    press(app, "ENTER")
    assert isinstance(app.screen, screens.About)
    press(app, "ESC", "DOWN")
    assert app.screen.items[app.screen.index][0] == "wifi_adapters"
    assert app.screen.hints(app) == [("OK", "Change"), ("Z/C", "Step"), ("F/X", "Move"), ("Esc", "Back")]
    assert device == "cardputer" or "↕ setting · OK change" in said(app, drawn)
    scanning = linked(tmp_path / "scanning")
    scanning.start_wardrive()
    scanning.open("Settings")
    press(scanning, "UP", "UP", "ENTER")
    assert isinstance(scanning.screen, screens.Keys), "keys can be added while a wardrive runs"
    scanning.stop_wardrive()


def test_the_first_page_shows_all_three_sites_with_their_main_number(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app)
    assert app.sites.names() == ["wigle", "wdgwars", "wardrift"] and screen.page == 0
    grown(app)
    lines = said(app, drawn)
    for name in ("WiGLE", "WDGWars", "Wardrift"):
        assert name in lines
    if device == "cardputer":
        assert [line for line in lines if line in stats_screen.TABS.values()] == ["ALL", "WiGLE", "WDGWars",
                                                                                 "Wardrift", "WiGLE", "WDGWars",
                                                                                 "Wardrift"]
        for words in ("48,211", "Wi-Fi networks", "39,174", "Total found", "41,077", "Networks",
                      "blackbeard · since 2021", "blackbeard", "Calico · blackbeard", "▲ 2,607 this week",
                      "▲ 1,840 this week", "▲ 1,312 this week"):
            assert words in lines, words
        assert screen.hints(app) == [("Z/C", "Page"), ("OK", "Open"), ("R", "Refresh"), ("Esc", "Back")]
        assert not [line for line in lines if "LIVE" in line], "only a site that is not live says so here"
    else:
        assert "STATS" in lines and "↔ site · OK open" in lines and lines.count("live") == 3
        for words in ("48,211", "Wi-Fi", "39,174", "found", "41,077", "networks"):
            assert words in lines, words
        if device == "st7789-240":
            assert "▲ 2,607 this week" in lines and "▲ 1,312 this week" in lines


def test_up_and_down_choose_a_site_on_the_first_page_and_ok_opens_its_page(device, tmp_path):
    app = linked(tmp_path)
    screen = opened(app)
    assert screen.row == 0
    press(app, "UP")
    assert screen.row == 2 and screen.page == 0
    press(app, "DOWN", "DOWN")
    assert screen.row == 1
    press(app, "ENTER")
    assert screen.page == 2 and screen.service == "wdgwars" and app.screen is screen
    press(app, "LEFT", "LEFT")
    assert screen.page == 0 and screen.row == 1
    screen.handle(Key("ENTER", repeat=True), app)
    assert screen.page == 0, "a held OK opens nothing"


def test_right_and_left_go_through_the_four_pages_and_round(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app)
    seen = []
    for _ in range(5):
        press(app, "RIGHT")
        seen.append(screen.service)
    assert seen == ["wigle", "wdgwars", "wardrift", None, "wigle"]
    press(app, "LEFT", "LEFT")
    assert screen.service == "wardrift"
    screen.top = 3
    screen.handle(Key("RIGHT", repeat=True), app)
    assert screen.service == "wardrift" and screen.top == 3, "a held arrow does not run through the pages"
    press(app, "RIGHT")
    assert screen.page == 0 and screen.top == 0
    if device == "cardputer":
        for letter, page in (("C", 1), ("C", 2), ("Z", 1)):
            app.keyboard.type(letter.lower())
            press(app)
            assert screen.page == page
    press(app, "ESC")
    assert isinstance(app.screen, screens.Home)


@pytest.mark.parametrize("service, words", [
    ("wigle", ["48,211", "Wi-Fi networks", "blackbeard · since 2021", "9,120", "311", "14", "22", "402.1K",
               "49,002", "▲ 2,607 this week"]),
    ("wdgwars", ["39,174", "Total found", "blackbeard", "30,500", "7,400", "1,210", "64", "3", "#212",
                 "812 / 5,000", "New APs today", "▲ 1,840 this week"]),
    ("wardrift", ["41,077", "Networks", "Calico · blackbeard", "96", "12", "5 days", "17", "2,290", "640",
                  "To level 18", "640 exp to go", "▲ 1,312 this week"])])
def test_the_page_of_a_site_shows_every_number_it_gave(device, tmp_path, drawn, service, words):
    app = linked(tmp_path)
    screen = opened(app, stats.SERVICES.index(service) + 1)
    grown(app)
    lines = scrolled(app, drawn)
    for expected in words:
        assert expected in lines, expected
    names = [name for name, _ in stats_screen.tiles(service, NUMBERS[service])]
    assert len(names) == 6 and all(name in lines for name in names)
    if device == "cardputer":
        assert "LIVE" in lines and "just now" in lines
        marks = {"wigle": ["World #1,520 ▲12", "Month #88 ▲3", "Month vs last", "14 / 22"],
                 "wdgwars": ["Night Owls [OWL]", "★ 3 badges"], "wardrift": ["Lv 17 Ranger", "Technocracy"]}
        assert all(mark in lines for mark in marks[service])
        assert screen.hints(app) == [("Z/C", "Page"), ("R", "Refresh")] + (
            [("D", "Sign out")] if service == "wardrift" else []) + [("Esc", "Back")]
    else:
        assert stats_screen.TABS[service] in lines and "live" in lines and "Read" in lines and "just now" in lines
        rows = {"wigle": ["World rank", "#1,520 ▲12", "Month rank", "#88 ▲3", "Month vs last"],
                "wdgwars": ["Gang", "Night Owls [OWL]"], "wardrift": ["Class", "Ranger", "Faction", "Technocracy"]}
        assert all(row in lines for row in rows[service])
        assert "↔ site · ↕ scroll" in lines


def test_the_list_of_a_site_scrolls_on_a_hat_and_stops_at_both_ends(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app, 1)
    if device == "cardputer":
        press(app, "DOWN", "DOWN", "UP")
        assert screen.top == 0 and screen.page == 1, "one screen holds the whole page"
        return
    press(app, "UP")
    assert screen.top == 0
    press(app, *["DOWN"] * 60)
    app.compose()
    last = screen.top
    assert 0 < last < 30 and "Read" in said(app, drawn), "the last row is on the screen at the end"
    press(app, "DOWN", "DOWN")
    app.compose()
    assert screen.top == last
    press(app, "UP")
    app.compose()
    assert screen.top == last - 1
    press(app, "RIGHT")
    assert screen.top == 0 and screen.service == "wdgwars"


def test_a_site_without_its_key_says_so_and_ok_opens_its_row_of_keys(device, tmp_path, drawn):
    app = linked(tmp_path, keys=None, signed_in=False)
    screen = opened(app)
    assert app.sites.asked == []
    lines = said(app, drawn)
    if device == "cardputer":
        assert lines.count("NO KEY") == 2 and lines.count("SIGN IN") == 1 and lines.count("No key yet") == 2
        assert "Not signed in yet" in lines
        assert screen.hints(app) == [("Z/C", "Page"), ("OK", "Open"), ("Esc", "Back")]
    else:
        assert lines.count("No key yet") == 2 and "Not signed in yet" in lines
    for page, row, field in ((1, 1, "WiGLE API name"), (2, 3, "WDGWars API key")):
        screen.page = page
        lines = scrolled(app, drawn)
        text = " ".join(lines)
        name = stats.NAMES[stats.SERVICES[page - 1]]
        if device == "cardputer":
            assert "%s is not linked" % name in lines and "NO KEY" in lines and "Press OK to add your key" in lines
            assert screen.hints(app) == [("Z/C", "Page"), ("OK", "Add key"), ("Esc", "Back")]
        else:
            assert "No key" in lines and "↔ site · OK add key" in lines
        assert "under Settings > Keys." in text and "The same key sends your logs." in text
        press(app, "ENTER")
        assert isinstance(app.screen, screens.Keys) and app.screen.index == row
        assert accounts.FIELDS[row - 1][1] == field
        press(app, "ESC")
        assert app.screen is screen and screen.page == page, "back from Keys is back on the page"


def test_typing_a_key_links_the_site_and_its_page_reads_the_numbers(device, tmp_path, drawn):
    app = linked(tmp_path, keys=None, signed_in=False)
    screen = opened(app, 2)
    press(app, "ENTER", "ENTER")
    assert isinstance(app.screen, screens.TextInput) and app.screen.title == "WDGWars API key"
    app.screen.value = "f" * 64
    app.screen.handle(Key("ENTER"), app)
    press(app, "ESC")
    assert app.screen is screen and app.stats.linked(app.accounts()) == ["wdgwars"]
    answered(app)
    assert app.sites.names() == ["wdgwars"]
    assert "39,174" in said(app, drawn)


def test_a_key_the_site_refuses_shows_no_numbers_and_ok_opens_keys(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app, 1)
    app.clock.move(4 * 3600)
    app.sites.reply["wigle"] = stats.Answer(stats.AUTH, "WiGLE did not accept the name and token")
    answered(app)
    answered(app)
    lines = scrolled(app, drawn)
    text = " ".join(lines)
    assert "48,211" not in lines and "Check the key under Settings > Keys." in text
    if device == "cardputer":
        assert "KEY REFUSED" in lines and "WiGLE did not accept the name and token" in lines
        assert "Press OK to open Keys" in lines
        assert screen.hints(app) == [("Z/C", "Page"), ("OK", "Keys"), ("R", "Refresh"), ("Esc", "Back")]
    else:
        assert "Key refused" in lines and "WiGLE did not accept the name and token." in text
        assert "↔ site · OK keys" in lines
    press(app, "ENTER")
    assert isinstance(app.screen, screens.Keys) and app.screen.index == 1
    press(app, "ESC", "LEFT")
    lines = said(app, drawn)
    if device == "cardputer":
        assert "KEY REFUSED" in lines and "WiGLE did not accept the name and token" in lines
    else:
        assert "Check the key" in lines


def test_wardrift_asks_to_sign_in_and_the_password_goes_nowhere_but_to_wardrift(device, tmp_path, drawn,
                                                                                 monkeypatch):
    path = tmp_path / "stats.json"
    app = linked(tmp_path, signed_in=False, path=path)
    asked = []

    def sign_in(username, password, base):
        asked.append((username, password))
        return stats.Answer(stats.OK, "Signed in to Wardrift as %s" % username), dict(SESSION, username=username)
    monkeypatch.setattr(stats, "sign_in_wardrift", sign_in)
    screen = opened(app, 3)
    lines = scrolled(app, drawn)
    text = " ".join(lines)
    assert "Sign in with your Wardrift account to see your stats." in text
    assert "Your password goes to Wardrift only and is never saved." in text and "41,077" not in lines
    if device == "cardputer":
        assert "Sign in to Wardrift" in lines and "SIGN IN" in lines and "Press OK to sign in" in lines
        assert screen.hints(app) == [("Z/C", "Page"), ("OK", "Sign in"), ("Esc", "Back")]
    else:
        assert "Sign in" in lines and "↔ site · OK sign in" in lines
    press(app, "ENTER")
    box = app.screen
    assert isinstance(box, screens.TextInput) and box.title == "Wardrift username" and box.limit == 80
    assert not box.secret and box.value == ""
    box.value = "  Blackbeard "
    box.handle(Key("ENTER"), app)
    box = app.screen
    assert isinstance(box, screens.TextInput) and box.title == "Wardrift password"
    assert box.secret and box.peek and not box.strip and box.limit == 128
    for letter in " pass word ":
        box.insert(letter)
    box.typed = None
    shown = " ".join(said(app, drawn))
    assert "•" * 11 in shown and "pass word" not in shown and "never saved" in shown
    box.handle(Key("ENTER"), app)
    assert app.screen is screen and app.toast_text == "Signing in to Wardrift…"
    finish()
    app.step(0)
    assert asked == [("Blackbeard", " pass word ")]
    assert app.toast_text == "Signed in to Wardrift as Blackbeard" and app.stats.signed_in() == "Blackbeard"
    answered(app)
    assert "41,077" in scrolled(app, drawn)
    kept = path.read_text()
    assert "pass word" not in kept and json.loads(kept)["wardrift_session"]["username"] == "Blackbeard"
    assert "pass word" not in json.dumps(app.cfg) and "pass word" not in (tmp_path / "accounts.json").read_text()


def test_the_newest_letter_of_the_password_shows_for_a_moment(device, tmp_path, drawn, monkeypatch):
    app = linked(tmp_path, signed_in=False)
    opened(app, 3)
    press(app, "ENTER")
    app.screen.value = "blackbeard"
    app.screen.handle(Key("ENTER"), app)
    box = app.screen
    now = [1000.0]
    monkeypatch.setattr(screens.time, "monotonic", lambda: now[0])
    for letter in "ab":
        box.insert(letter)
    assert box.display_value() == "•b"
    now[0] += box.PEEK - 0.01
    assert box.display_value() == "•b"
    now[0] += 0.02
    assert box.display_value() == "••"
    box.insert("c")
    box.handle(Key("BACKSPACE"), app)
    assert box.display_value() == "••" and box.value == "ab", "erasing shows no letter"
    plain = screens.TextInput("Wardrift username", lambda value: None)
    plain.insert("x")
    hidden = screens.TextInput("A key", lambda value: None, secret=True)
    hidden.insert("x")
    assert plain.display_value() == "x" and hidden.display_value() == "•"


def test_leaving_either_box_signs_in_nobody(device, tmp_path, monkeypatch):
    app = linked(tmp_path, signed_in=False)
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: pytest.fail("nobody asked to sign in"))
    screen = opened(app, 3)
    press(app, "ENTER", "ESC")
    assert app.screen is screen
    press(app, "ENTER")
    app.screen.value = "blackbeard"
    app.screen.handle(Key("ENTER"), app)
    assert app.screen.title == "Wardrift password"
    app.screen.handle(Key("ESC"), app)
    assert app.screen is screen and not app.stats.signing()
    press(app, "ENTER")
    app.screen.value = "blackbeard"
    app.screen.handle(Key("ENTER"), app)
    app.screen.value = "   "
    app.screen.handle(Key("ENTER"), app)
    assert app.screen is screen and not app.stats.signing(), "a password of spaces alone is no password"


def test_a_sign_in_wardrift_refuses_says_so_and_keeps_asking(device, tmp_path, drawn, monkeypatch):
    app = linked(tmp_path, signed_in=False)
    refusal = stats.Answer(stats.SIGN_IN, "Wardrift did not accept that username and password")
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: (refusal, None))
    screen = opened(app, 3)
    assert app.sites.names() == ["wigle", "wdgwars"]
    press(app, "ENTER")
    app.screen.value = "blackbeard"
    app.screen.handle(Key("ENTER"), app)
    app.screen.value = "wrong"
    app.screen.handle(Key("ENTER"), app)
    finish()
    app.step(0)
    assert app.toast_text == "Wardrift did not accept that username and password"
    assert app.toast_color == gfx.AMBER and app.stats.signed_in() == "" and app.sites.asked == []
    assert screen.action(app)[0] == "Sign in"
    press(app, "ENTER")
    assert app.screen.title == "Wardrift username" and app.screen.value == ""


def test_when_wardrift_ends_the_sign_in_the_page_says_so_and_remembers_the_name(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app, 3)
    app.clock.move(3600)
    app.sites.reply["wardrift"] = stats.Answer(stats.SIGN_IN, stats.ENDED)
    answered(app)
    answered(app)
    lines = scrolled(app, drawn)
    assert "Wardrift ended the sign-in. Sign in again." in " ".join(lines) and "41,077" not in lines
    assert screen.action(app)[0] == "Sign in" and ("D", "Sign out") not in screen.hints(app)
    amber = [text for text, _, _, color in inked_now(app) if color == gfx.AMBER]
    assert amber and "Wardrift ended the sign-in." in " ".join(amber)
    press(app, "ENTER")
    assert app.screen.title == "Wardrift username" and app.screen.value == "blackbeard"


def inked_now(app):
    found, put = [], gfx.Canvas.put

    def record(canvas, xy, text, f, fill=gfx.TEXT, anchor="la"):
        found.append((text, 0, 0, fill))
        return put(canvas, xy, text, f, fill, anchor)
    gfx.Canvas.put = record
    try:
        app.compose()
    finally:
        gfx.Canvas.put = put
    return found


def test_signing_out_asks_first_and_erases_the_sign_in_and_the_wardrift_numbers(device, tmp_path, drawn):
    path = tmp_path / "stats.json"
    app = linked(tmp_path, path=path)
    screen = opened(app, 3)
    assert "tok-1" in path.read_text()
    act(app, "Sign out")
    ask = app.screen
    assert isinstance(ask, screens.Confirm) and ask.title == "Sign out of Wardrift?"
    press(app, "ESC")
    assert app.screen is screen and app.stats.signed_in() == "blackbeard"
    act(app, "Sign out")
    press(app, "ENTER")
    assert app.screen is screen and app.stats.signed_in() == "blackbeard", "Cancel is the choice it opens on"
    act(app, "Sign out")
    press(app, "RIGHT", "ENTER")
    assert app.screen is screen and app.stats.signed_in() == "" and app.toast_text == "Signed out of Wardrift"
    assert "tok-1" not in path.read_text() and "wardrift" not in json.loads(path.read_text())["services"]
    lines = scrolled(app, drawn)
    assert "41,077" not in lines and screen.action(app)[0] == "Sign in"
    assert "Sign out" not in [label for _, label in screen.hints(app)]
    for page in (0, 1, 2, 3):
        screen.page = page
        assert screen.handle(Key("D"), app) is False and app.screen is screen


def test_refresh_asks_again_but_not_twice_in_a_minute_and_says_why_not(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app)
    assert app.sites.names() == ["wigle", "wdgwars", "wardrift"]
    act(app, "Refresh")
    assert app.toast_text == "Just read. Try again in a minute" and app.sites.asked == []
    app.clock.move(61)
    app.sites.open.clear()
    act(app, "Refresh")
    assert sorted(screen.asked) == ["wardrift", "wdgwars", "wigle"]
    lines = said(app, drawn)
    if device == "cardputer":
        assert "Wi-Fi networks · reading" in lines and "48,211" in lines
    elif device == "st7789-240":
        assert lines.count("reading") == 3 and "48,211" in lines
    act(app, "Refresh")
    assert app.toast_text == "Already reading"
    app.sites.open.set()
    answered(app)
    assert app.sites.names() == ["wigle", "wdgwars", "wardrift"] and screen.asked == set()
    screen.page = 2
    app.clock.move(61)
    act(app, "Refresh")
    answered(app)
    assert app.sites.names() == ["wdgwars"], "on the page of a site, only that site is asked"
    app.clock.move(61)
    app.sites.reply["wdgwars"] = stats.Answer(stats.BUSY, "WDGWars asks to wait a while", wait=15 * 60)
    act(app, "Refresh")
    answered(app)
    assert app.toast_text == "WDGWars asks to wait a while" and app.toast_color == gfx.AMBER
    app.clock.move(61)
    act(app, "Refresh")
    assert app.toast_text == "Just read. Try again in 14 min" and app.sites.names() == ["wdgwars"]


def test_refresh_with_nothing_linked_says_what_to_do_first(device, tmp_path):
    app = linked(tmp_path, keys=None, signed_in=False)
    screen = opened(app)
    assert ("R", "Refresh") not in screen.hints(app)
    screen.handle(Key("R"), app)
    assert app.toast_text == "Add a key under Settings > Keys first"
    screen.page = 1
    screen.handle(Key("R"), app)
    assert app.toast_text == "Add a key under Settings > Keys first"
    screen.page = 3
    screen.handle(Key("R"), app)
    assert app.toast_text == "Sign in to Wardrift first" and app.sites.asked == []
    screen.handle(Key("R", repeat=True), app)
    assert app.sites.asked == []


def test_with_no_internet_the_saved_numbers_stay_and_the_page_says_how_old_they_are(device, tmp_path, drawn):
    app = linked(tmp_path)
    screen = opened(app, 1)
    app.clock.move(2 * 3600 + 120)
    for service in stats.SERVICES:
        app.sites.reply[service] = stats.Answer(stats.OFFLINE, "No internet", reached=False)
    app.clock.move(3600)
    answered(app)
    answered(app)
    lines = scrolled(app, drawn)
    assert "48,211" in lines and app.toast_text != "No internet", "only a refresh by hand ends in a notice"
    if device == "cardputer":
        assert "SAVED" in lines and "3 h ago · no internet" in lines
    else:
        assert "saved" in lines and "No internet" in lines and "3 h ago" in lines
    screen.page = 0
    lines = said(app, drawn)
    if device == "cardputer":
        assert "Wi-Fi networks · saved" in lines and "48,211" in lines
    else:
        assert "48,211" in lines
    app.clock.move(61)
    act(app, "Refresh")
    answered(app)
    assert app.toast_text == "No internet" and app.toast_color == gfx.AMBER


def test_a_site_asked_for_the_first_time_says_it_is_reading_and_then_what_went_wrong(device, tmp_path, drawn):
    app = linked(tmp_path)
    app.sites.open.clear()
    app.open("Stats")
    screen = app.screen
    screen.page = 1
    lines = scrolled(app, drawn)
    assert "Asking WiGLE now." in " ".join(lines)
    if device == "cardputer":
        assert "Reading your stats" in lines and "READING" in lines
        assert screen.hints(app) == [("Z/C", "Page"), ("R", "Refresh"), ("Esc", "Back")]
    else:
        assert "Reading" in lines
    app.sites.reply["wigle"] = stats.Answer(stats.ERROR, stats.UNREADABLE % "WiGLE")
    app.sites.open.set()
    answered(app)
    screen.top = 0
    lines = scrolled(app, drawn)
    text = " ".join(lines)
    assert "WiGLE sent an answer this version cannot read" in text and "Nothing is saved from WiGLE yet." in text
    if device == "cardputer":
        assert "NO ANSWER" in lines and "Press R to ask again." in text
    else:
        assert "No answer" in lines and "K3 > Refresh asks again." in text


def every_case(app):
    """Each page in every state a site can be in, with ordinary, enormous, odd and nearly empty numbers."""
    held = app.stats
    for name, numbers in (("sample", NUMBERS), ("big", BIG), ("odd", ODD), ("only", ONLY), ("nameless", NAMELESS)):
        for state, detail in ((stats.OK, ""), (stats.OFFLINE, "No internet"), (stats.BUSY, "WiGLE is busy (503)"),
                              (stats.ERROR, "W" * 160), (stats.AUTH, "WiGLE did not accept the key")):
            for service in stats.SERVICES:
                key = stats.mark(service, app.accounts(), held.data["wardrift_session"])
                held.data["services"][service] = {
                    "state": state, "detail": detail, "key": key, "owner": key, "numbers": dict(numbers[service]),
                    "time": app.clock.now - 86400 * 3, "checked": app.clock.now, "wait_until": 0}
                held.data["history"][service] = [[app.clock.now - 86400 * 30, 5], [app.clock.now - 86400 * 3, 9],
                                                 [app.clock.now, 999999999999999]] if name == "big" else []
            yield "%s %s" % (name, state)
    for state, detail in ((stats.ERROR, ""), (stats.BUSY, "No answer in time"), (stats.SIGN_IN, stats.ENDED),
                          (stats.AUTH, "")):
        for service in stats.SERVICES:
            key = stats.mark(service, app.accounts(), held.data["wardrift_session"])
            held.data["services"][service] = {"state": state, "detail": detail, "key": key, "owner": "",
                                              "numbers": {}, "time": 0, "checked": app.clock.now, "wait_until": 0}
            held.data["history"].pop(service, None)
        yield "nothing %s" % state
    held.data["services"].clear()
    held.data["wardrift_session"] = {"username": "blackbeard"}
    yield "ended"
    held.data["wardrift_session"] = {}
    yield "signed out"


def test_no_page_ever_breaks_or_draws_past_the_screen_whatever_a_site_sends(device, tmp_path, monkeypatch):
    app = linked(tmp_path)
    screen = opened(app)
    quiet = app.stats.due
    monkeypatch.setattr(app.stats, "due", lambda *args, **kwargs: False)
    seen = 0
    for case in every_case(app):
        for page in range(4):
            screen.page, screen.top = page, 0
            for row in range(3 if not page else 1):
                screen.row = row
                found = inked(app, monkeypatch)
                assert found, (case, page)
                seen += 1
            if app.square and page:
                for _ in range(45):
                    press(app, "DOWN")
                    inked(app, monkeypatch)
            assert isinstance(screen.hints(app), list)
            press(app, "TAB", "ESC") if app.square else None
    assert seen > 100 and quiet is not None
    app.stats.signing = lambda: True
    for page in range(4):
        screen.page = page
        assert inked(app, monkeypatch)


def test_on_a_hat_no_stats_page_names_a_key_that_only_the_cardputer_has(device, tmp_path, drawn, monkeypatch):
    texts = []

    def read(app):
        del drawn[:]
        test_pi_words.look(app)
        texts.extend(list(drawn) + scrolled(app, drawn) + [app.toast_text or ""])

    app = linked(tmp_path)
    screen = opened(app)
    with monkeypatch.context() as patch:
        patch.setattr(app.stats, "due", lambda *args, **kwargs: False)
        for case in every_case(app):
            for page in range(4):
                screen.page, screen.top = page, 0
                read(app)
                screen.ask(app)
                read(app)
    screen.page = 3
    app.stats.data["wardrift_session"] = dict(SESSION)
    act(app, "Sign out")
    read(app)
    press(app, "ESC")
    unlinked = linked(tmp_path / "unlinked", keys=None, signed_in=False)
    screen = opened(unlinked)
    for page in range(4):
        screen.page, screen.top = page, 0
        read(unlinked)
        screen.ask(unlinked)
        read(unlinked)
    press(unlinked, "ENTER")
    read(unlinked)
    press(unlinked, *"blackbeard", "ENTER")
    read(unlinked)
    press(unlinked, "ESC")
    test_pi_words.said(device, texts, [("Press R to ask again.", "K3 > Refresh asks again.")])
    text = " ".join(texts)
    for words in ("Sign out of Wardrift?", "Wardrift username", "Wardrift password", "Sign in to Wardrift first",
                  "Add a key under Settings > Keys first", "Just read. Try again in a minute"):
        assert words in text, words


def test_every_color_of_the_pages_has_a_place_in_the_themes(device, tmp_path, monkeypatch):
    seen = Seen()
    monkeypatch.setitem(gfx.THEMES, "seen", seen)
    app = linked(tmp_path)
    screen = opened(app)
    gfx.set_theme("seen")
    monkeypatch.setattr(app.stats, "due", lambda *args, **kwargs: False)
    for case in every_case(app):
        for page in range(4):
            screen.page, screen.top = page, 0
            app.compose()
    colors = {color for color in seen.asked if isinstance(color, tuple)}
    assert {gfx.GOLD, gfx.CYAN, gfx.GREEN, gfx.VIOLET, gfx.AMBER} <= colors
    assert colors - set(gfx.LIGHT) <= SAME_IN_EVERY_THEME, sorted(colors - set(gfx.LIGHT) - SAME_IN_EVERY_THEME)


def pills(app, monkeypatch):
    """Each pill the screen draws now, as (text, fill, height, radius)."""
    found, pill = [], gfx.Canvas.pill

    def record(canvas, x, y, text, f, fg, bg, **more):
        found.append((text, bg, more.get("height"), more.get("radius")))
        return pill(canvas, x, y, text, f, fg, bg, **more)
    with monkeypatch.context() as patch:
        patch.setattr(gfx.Canvas, "pill", record)
        app.compose()
    return found


def test_the_mark_of_the_chosen_row_stands_out_from_its_row(tmp_path, monkeypatch):
    app = linked(tmp_path, keys=None, signed_in=False)
    opened(app)
    assert [mark[:2] for mark in pills(app, monkeypatch)] == [
        ("NO KEY", gfx.BG), ("NO KEY", gfx.SURFACE_2), ("SIGN IN", gfx.GOLD_DIM)]
    press(app, "DOWN")
    assert [mark[:2] for mark in pills(app, monkeypatch)] == [
        ("NO KEY", gfx.SURFACE_2), ("NO KEY", gfx.BG), ("SIGN IN", gfx.GOLD_DIM)]
    press(app, "DOWN")
    assert [mark[:2] for mark in pills(app, monkeypatch)] == [
        ("NO KEY", gfx.SURFACE_2), ("NO KEY", gfx.SURFACE_2), ("SIGN IN", gfx.GOLD_DIM)]


def test_every_pillow_version_draws_the_marks_and_the_stats_icon_the_same(tmp_path, monkeypatch):
    """The pictures in the docs are drawn once and compared on every Pillow version. Older versions round a pill
    with half its height as the radius, and a shape on part of a pixel, a pixel differently."""
    from PIL import Image, ImageDraw
    from quartermaster.ui import icons
    app = linked(tmp_path)
    screen = opened(app)
    grown(app)
    shapes = []
    for page in range(4):
        screen.page = page
        shapes += pills(app, monkeypatch)
    app.stats.record("wigle", stats.Answer(stats.AUTH, "WiGLE did not accept the name and token"))
    for page in (0, 1):
        screen.page = page
        shapes += pills(app, monkeypatch)
    assert {text for text, _, _, _ in shapes} >= {"LIVE", "KEY REFUSED", "World #1,520 ▲12"}
    assert {(height, radius) for _, _, height, radius in shapes} == {(13, 7)}

    class Whole(ImageDraw.ImageDraw):
        def rounded_rectangle(self, box, radius=0, **more):
            assert all(isinstance(value, int) for value in tuple(box) + (radius,)), (box, radius)
            return super().rounded_rectangle(box, radius=radius, **more)
    for size in (10, 12, 18, 26):
        mask = Image.new("L", (size * 4, size * 4), 0)
        icons.podium(Whole(mask), size * 4)
        left, top, right, bottom = mask.getbbox()
        assert 0 <= left < right <= size * 4 and 0 <= top < bottom <= size * 4
        bars = [bool(mask.getpixel((x, bottom - 2))) for x in range(size * 4)]
        assert sum(1 for before, after in zip([False] + bars, bars) if after and not before) == 3


def test_the_logo_of_a_site_is_drawn_once_it_is_there_and_a_lettered_badge_until_then(device, tmp_path, drawn):
    from PIL import Image
    app = linked(tmp_path)
    opened(app)
    lines = said(app, drawn)
    assert all(letters in lines for letters in ("WI", "WD", "WA"))
    blue = Image.new("RGBA", (64, 64), (0, 0, 255, 255))
    app.stats.logos.picture = lambda service: blue if service == "wigle" else None
    picture = app.compose()
    lines = said(app, drawn)
    assert "WI" not in lines and "WD" in lines and "WA" in lines
    colors = {color for count, color in picture.convert("RGB").getcolors(100000)}
    assert (0, 0, 255) in colors
    wide = Image.new("RGBA", (96, 40), (0, 0, 255, 255))
    tile = stats_screen.plate("wide", wide, 28)
    assert tile.size == (28, 28) and tile.getpixel((14, 2))[:3] == (255, 255, 255)
    assert tile.getpixel((14, 14))[:3] == (0, 0, 255) and tile.getpixel((0, 0))[3] == 0
    assert stats_screen.plate("wide", wide, 28) is tile


def test_the_sites_are_asked_only_while_stats_is_open(device, tmp_path):
    app = linked(tmp_path)
    for name in ("Settings", "Uploads", "Logs", "Hardware"):
        app.open(name)
        app.compose()
    app.home()
    app.compose()
    assert app.sites.asked == []
    opened(app)
    assert app.sites.names() == ["wigle", "wdgwars", "wardrift"]
    app.home()
    app.clock.move(86400)
    app.compose()
    app.step(0)
    assert app.sites.asked == []
    opened(app)
    assert app.sites.names() == ["wigle", "wdgwars", "wardrift"]


def test_an_answer_that_arrives_wakes_the_screen(tmp_path):
    app = linked(tmp_path)
    app.sites.open.clear()
    opened_at = time.monotonic()
    app.open("Stats")
    app.compose()
    app.step(0)
    app.dirty = False
    app.sites.open.set()
    finish()
    app.step(0)
    assert app.dirty and time.monotonic() - opened_at < 5


def test_the_real_app_keeps_its_stats_beside_the_keys(tmp_path):
    app = make_app(tmp_path, keys=KEYS)
    assert app.stats.path == tmp_path / "stats.json" and app.stats.logos.folder == tmp_path / "logos"
    assert app.stats.endpoints == {service: "http://127.0.0.1:9" for service in stats.SERVICES}
    app.open("Stats")
    app.compose()
    finish()
    app.step(0)
    view = app.stats.view("wigle", app.accounts())
    assert view["state"] in (stats.OFFLINE, stats.BUSY) and view["numbers"] == {}
    assert not (tmp_path / "logos").exists(), "no logo is looked for before a site has answered"
