"""Stats: what each site says about the user, when a site is asked, and what is kept on the device."""

import functools
import http.server
import json
import socket
import threading
import time

import pytest

from quartermaster import accounts, stats, uploads
from tests.test_uploads import KEYS

NOW = 1795000000
WIGLE = {"success": True, "user": "blackbeard", "rank": 1520, "monthRank": 88, "statistics": {
    "discoveredWiFiGPS": 48211, "discoveredWiFi": 49002, "discoveredBtGPS": 9120, "discoveredCellGPS": 311,
    "eventMonthCount": 14, "eventPrevMonthCount": 22, "totalWiFiLocations": 402113, "prevRank": 1532,
    "prevMonthRank": 91, "first": "2021-04-02 10:11:12", "last": "2026-11-30 08:00:00"}}
WDGWARS = {"username": "blackbeard", "wifi": 30500, "ble": 7400, "aircraft": 1210, "mesh": 64, "total": 39174,
           "badges": ["first-blood", "night-owl", "sky-watcher"], "rank": 212,
           "gang": {"name": "Night Owls", "tag": "OWL"}, "new_ap_limit": {"used": 812, "limit": 5000}}
WARDRIFT = {"characters": [{"name": "Calico", "level": 17, "currency": 2290, "exp": 1860, "exp_to_next_level": 640,
                            "faction_id": 3, "class_name": "Ranger"}],
            "wardrive": {"lifetime": {"access_points_discovered": 41077, "routes_logged": 96, "threats_flagged": 12},
                         "streak_days": 5}}
SESSION = {"token": "tok-1", "expires": "2027-01-01T00:00:00Z", "username": "blackbeard"}
NUMBERS = {"wigle": stats.read_wigle(WIGLE), "wdgwars": stats.read_wdgwars(WDGWARS),
           "wardrift": stats.read_wardrift(WARDRIFT)}
OTHER = dict(KEYS, wigle_token="another0token", wdgwars_key="e" * 64)
WORKERS = tuple("stats-" + service for service in stats.SERVICES) + ("stats-signin",)


class Clock:
    """The time of day and the steady clock, moved together by the test."""

    def __init__(self):
        self.now, self.ticks = NOW, 5000.0

    def time(self):
        return self.now

    def mono(self):
        return self.ticks

    def move(self, seconds):
        self.now += seconds
        self.ticks += seconds


class Answers:
    """Stands in for the three sites: notes every question and answers it with what the test set."""

    def __init__(self):
        self.asked = []
        self.reply = {service: stats.Answer(stats.OK, "", dict(NUMBERS[service])) for service in stats.SERVICES}
        self.open = threading.Event()
        self.open.set()

    def fetch(self):
        return {service: functools.partial(self.ask, service) for service in stats.SERVICES}

    def ask(self, service, saved, base, session=None):
        self.asked.append((service, dict(saved), dict(session or {})))
        self.open.wait(5)
        reply = self.reply[service]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def names(self):
        asked = [service for service, _, _ in self.asked]
        del self.asked[:]
        return sorted(asked, key=stats.SERVICES.index)


class NoLogos:
    """No logo is looked for, and how often one was wanted is counted."""

    def __init__(self):
        self.wanted, self.on_change = 0, lambda: None

    def want(self):
        self.wanted += 1
        return []

    def picture(self, service):
        return None


def make(clock, sites, path=None, signed_in=True):
    held = stats.Stats(path, clock=clock.time, mono=clock.mono, fetch=sites.fetch(), logos=NoLogos())
    if signed_in:
        held.data["wardrift_session"] = dict(SESSION)
    return held


def finish():
    """Wait until every thread that asks a site or signs in has ended."""
    for thread in threading.enumerate():
        if thread.name in WORKERS:
            thread.join(5)
            assert not thread.is_alive()


def settle(held):
    """Wait until every question in flight has its answer and the answer is kept."""
    finish()
    assert not held._asks and held._signing is None


def look(held, saved=KEYS, manual=False):
    """Refresh as the screens do, wait for the answers, and say which sites were asked."""
    started = held.refresh(saved, manual=manual)
    settle(held)
    return started


class Sites:
    """One local server standing in for the three sites. It answers each request with the next reply."""

    def __init__(self):
        self.requests, self.replies = [], []
        sites = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                sites.requests.append({"method": self.command, "path": self.path,
                                       "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                status, payload = sites.replies.pop(0) if sites.replies else (500, b"")
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = answer

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def sites():
    made = Sites()
    yield made
    made.close()


def test_what_wigle_says_is_read_as_counts_ranks_and_days():
    assert NUMBERS["wigle"] == {
        "user": "blackbeard", "wifi": 48211, "wifi_all": 49002, "bluetooth": 9120, "cell": 311, "locations": 402113,
        "month": 14, "last_month": 22, "rank": 1520, "month_rank": 88, "prev_rank": 1532, "prev_month_rank": 91,
        "first": "2021-04-02", "last": "2026-11-30"}
    older = stats.read_wigle({"userName": "anne", "statistics": {"discoveredWiFi": 7, "rank": 3, "monthRank": 2}})
    assert older == {"user": "anne", "wifi": 7, "wifi_all": 7, "rank": 3, "month_rank": 2}
    assert stats.read_wigle({"statistics": "none"}) == {} and stats.read_wigle({}) == {}


def test_what_wdgwars_says_is_read_with_its_gang_badges_and_daily_limit():
    assert NUMBERS["wdgwars"] == {
        "user": "blackbeard", "total": 39174, "wifi": 30500, "ble": 7400, "aircraft": 1210, "mesh": 64, "badges": 3,
        "gang": "Night Owls [OWL]", "rank": 212, "new_used": 812, "new_cap": 5000}
    nested = stats.read_wdgwars({"user": {"name": "anne", "wifi_count": 5, "ble_count": 2, "level": 4,
                                          "team": "Crows", "badges": 9, "created_at": "2024-03-09T10:00:00Z"}})
    assert nested == {"user": "anne", "total": 7, "wifi": 5, "ble": 2, "badges": 9, "gang": "Crows", "level": 4,
                      "since": "2024-03-09"}
    assert stats.read_wdgwars({"gang": {"tag": "OWL"}})["gang"] == "OWL"
    assert stats.read_wdgwars({}) == {} and stats.read_wdgwars({"user": 5, "badges": {}}) == {}


def test_what_wardrift_says_is_read_from_the_first_character_and_the_lifetime_counts():
    assert NUMBERS["wardrift"] == {
        "hero": "Calico", "class": "Ranger", "faction": "Technocracy", "level": 17, "coin": 2290, "to_next": 640,
        "networks": 41077, "routes": 96, "threats": 12, "streak": 5, "exp": 1860}
    wrapped = stats.read_wardrift({"data": {"user": {"username": "anne", "created_at": 1700000000},
                                            "characters": ["odd", {"name": "Bo", "faction": "Crusade", "xp": 4}],
                                            "wardrive": {"lifetime": {"access_points_discovered": 9}}}})
    assert wrapped == {"user": "anne", "hero": "Bo", "faction": "Crusade", "networks": 9, "exp": 4,
                       "since": time.strftime("%Y-%m-%d", time.localtime(1700000000))}
    assert stats.read_wardrift({"characters": [{"faction_id": 9}]}) == {}
    assert stats.read_wardrift({"characters": "none", "wardrive": []}) == {}


def test_only_whole_numbers_and_short_clean_words_come_out_of_an_answer():
    odd = stats.read_wigle({"user": "  black\x00beard\n" + "x" * 80, "statistics": {
        "discoveredWiFiGPS": "48211", "discoveredBtGPS": 91.9, "discoveredCellGPS": True, "eventMonthCount": "many",
        "eventPrevMonthCount": float("nan"), "totalWiFiLocations": 10 ** 15, "rank": float("inf"),
        "monthRank": "-3", "first": "yesterday", "last": 20261130}})
    assert odd == {"user": ("blackbeard" + "x" * 80)[:40], "wifi": 48211, "bluetooth": 91, "month_rank": -3,
                   "last": time.strftime("%Y-%m-%d", time.localtime(20261130))}
    assert stats.tidy({"wifi": [1], "user": 5, "rank": None, "gang": "", 7: 3, "coin": 2.0, "level": "12"}) == \
        {"coin": 2, "level": 12}
    assert stats.tidy("no") == {} and stats.tidy(None) == {}


@pytest.mark.parametrize("value", ["--5", "-", "²", "٣", "5-", "+5", "1" * 19, "1 2", "0x10", "1e3", "", " "])
def test_words_that_only_look_like_a_number_are_left_out_and_break_nothing(tmp_path, value):
    assert stats.tidy({"wifi": value, "rank": " -7 "}) == {"rank": -7}
    assert stats.read_wigle({"statistics": {"discoveredWiFiGPS": value, "discoveredWiFi": 7}}) == \
        {"wifi": 7, "wifi_all": 7}
    path, key = tmp_path / "stats.json", stats.mark("wigle", KEYS)
    path.write_text(json.dumps({"services": {"wigle": {"state": "ok", "key": key, "owner": key, "time": NOW,
                                                       "numbers": {"wifi": value, "rank": "1520"}}}}))
    assert stats.Stats(path, logos=NoLogos()).view("wigle", KEYS)["numbers"] == {"rank": 1520}


def test_a_day_this_system_cannot_tell_is_left_out_and_breaks_nothing(monkeypatch):
    def refuse(when=None):
        raise OverflowError("timestamp out of range for platform time_t")
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    with monkeypatch.context() as patch:
        patch.setattr(stats.time, "localtime", refuse)
        read = stats.read_wigle({"statistics": {"discoveredWiFi": 7, "first": 99999999999,
                                                "last": "2026-11-30 08:00:00"}})
        for value in (5, 9):
            kept = held.record("wigle", stats.Answer(stats.OK, "", {"wifi": value}), key=stats.mark("wigle", KEYS))
            clock.move(3600)
    assert read == {"wifi": 7, "wifi_all": 7, "last": "2026-11-30"} and kept is True
    assert held.view("wigle", KEYS)["numbers"] == {"wifi": 9}


def test_wigle_is_asked_with_the_upload_key_and_wdgwars_with_its_own(sites):
    sites.replies += [(200, WIGLE), (200, WDGWARS)]
    answer = stats.fetch_wigle(KEYS, sites.url)
    assert (answer.state, answer.data, answer.reached, answer.wait) == (stats.OK, NUMBERS["wigle"], True, 0)
    answer = stats.fetch_wdgwars(KEYS, sites.url)
    assert (answer.state, answer.data) == (stats.OK, NUMBERS["wdgwars"])
    wigle, wdgwars = sites.requests
    assert (wigle["method"], wigle["path"]) == ("GET", "/api/v2/stats/user")
    assert wigle["headers"]["authorization"] == "Basic " + accounts.wigle_basic(KEYS)
    assert (wdgwars["method"], wdgwars["path"]) == ("GET", "/api/me")
    assert wdgwars["headers"]["x-api-key"] == KEYS["wdgwars_key"] and "authorization" not in wdgwars["headers"]
    for asked in sites.requests:
        assert asked["headers"]["user-agent"] == uploads.USER_AGENT and asked["body"] == b""
        assert asked["headers"]["accept"] == "application/json"


def test_a_site_without_its_key_is_not_asked_at_all(sites):
    none = accounts.load("/nonexistent/accounts.json")
    assert stats.fetch_wigle(none, sites.url).state == stats.NO_KEY
    assert stats.fetch_wigle(dict(none, wigle_name="AIDonly"), sites.url).state == stats.NO_KEY
    assert stats.fetch_wdgwars(none, sites.url).state == stats.NO_KEY
    for session in (None, {}, {"username": "blackbeard"}, "tok"):
        assert stats.fetch_wardrift(KEYS, sites.url, session=session).state == stats.SIGN_IN
    assert sites.requests == []


@pytest.mark.parametrize("status, payload, state, words, wait", [
    (401, {"message": "no"}, stats.AUTH, "WiGLE did not accept the key", 0),
    (403, b"<html>no</html>", stats.AUTH, "WiGLE did not accept the key", 0),
    (200, {"success": False, "message": "bad"}, stats.AUTH, "WiGLE did not accept the name and token", 0),
    (429, {}, stats.BUSY, "WiGLE asks to wait a while", 900),
    (503, b"<html>down</html>", stats.BUSY, "WiGLE is busy (503)", 300),
    (408, {}, stats.BUSY, "WiGLE is busy (408)", 300),
    (404, {"message": " gone "}, stats.ERROR, "WiGLE answered 404: gone", 0),
    (418, b"teapot", stats.ERROR, "WiGLE answered 418", 0),
    (200, b"<html>hello</html>", stats.ERROR, "WiGLE sent an answer this version cannot read", 0),
    (200, {"unknown": 1}, stats.ERROR, "WiGLE sent an answer this version cannot read", 0),
    (200, [1, 2], stats.ERROR, "WiGLE sent an answer this version cannot read", 0),
    (200, b"[" * 100000, stats.ERROR, "WiGLE sent an answer this version cannot read", 0),
])
def test_an_answer_that_is_not_the_numbers_says_what_it_is(sites, status, payload, state, words, wait):
    sites.replies.append((status, payload))
    answer = stats.fetch_wigle(KEYS, sites.url)
    assert (answer.state, answer.detail, answer.wait, answer.data, answer.reached) == (state, words, wait, None, True)


def test_wdgwars_and_wardrift_name_themselves_when_they_refuse(sites):
    sites.replies += [(401, {}), (200, b"nothing"), (500, {}), (429, {})]
    assert stats.fetch_wdgwars(KEYS, sites.url).detail == "WDGWars did not accept the key"
    assert stats.fetch_wdgwars(KEYS, sites.url).detail == "WDGWars sent an answer this version cannot read"
    assert stats.fetch_wardrift(KEYS, sites.url, session=SESSION).detail == "Wardrift is busy (500)"
    assert stats.fetch_wardrift(KEYS, sites.url, session=SESSION).detail == "Wardrift asks to wait a while"


def test_wardrift_is_asked_with_the_session_and_once_more_as_a_browser_when_a_page_turns_it_away(sites):
    sites.replies += [(403, b"<html>Just a moment</html>"), (200, {"data": WARDRIFT})]
    answer = stats.fetch_wardrift({}, sites.url, session=SESSION)
    assert (answer.state, answer.data) == (stats.OK, NUMBERS["wardrift"])
    first, second = sites.requests
    assert (first["method"], first["path"]) == (second["method"], second["path"]) == ("GET", "/v1/dashboard")
    assert first["headers"]["authorization"] == second["headers"]["authorization"] == "Bearer tok-1"
    assert first["headers"]["user-agent"] == uploads.USER_AGENT
    assert second["headers"]["user-agent"] == uploads.BROWSER_AGENT
    sites.replies += [(403, b"<html>Just a moment</html>"), (403, b"<html>Just a moment</html>")]
    answer = stats.fetch_wardrift({}, sites.url, session=SESSION)
    assert (answer.state, answer.detail, answer.wait) == (stats.BUSY, "Wardrift turned the question away", 300)
    assert len(sites.requests) == 4


def test_wardrift_says_when_the_sign_in_has_ended(sites):
    sites.replies += [(401, {"error": "expired"}), (403, {"error": "forbidden"})]
    for _ in range(2):
        answer = stats.fetch_wardrift({}, sites.url, session=SESSION)
        assert (answer.state, answer.detail) == (stats.SIGN_IN, stats.ENDED)
    assert len(sites.requests) == 2


def test_the_wardrift_sign_in_sends_the_password_once_and_gives_back_only_a_session(sites):
    sites.replies.append((200, {"session": {"token": " tok-1\n", "expires_at": "2027-01-01T00:00:00Z"},
                                "user": {"username": "blackbeard"}}))
    answer, session = stats.sign_in_wardrift("  blackbeard ", " pass word ", sites.url)
    assert (answer.state, answer.detail) == (stats.OK, "Signed in to Wardrift as blackbeard")
    assert session == SESSION and "pass" not in repr(answer) + repr(session)
    sent = sites.requests[0]
    assert (sent["method"], sent["path"]) == ("POST", "/v1/auth/sign-in/username")
    assert json.loads(sent["body"]) == {"username": "blackbeard", "password": " pass word ", "remember_me": True}
    assert sent["headers"]["content-type"] == "application/json" and "authorization" not in sent["headers"]
    assert len(sites.requests) == 1


@pytest.mark.parametrize("replies, state, words", [
    ([(401, {"error": "bad"})], stats.SIGN_IN, "Wardrift did not accept that username and password"),
    ([(422, {"error": "short"})], stats.SIGN_IN, "Wardrift did not accept that username and password"),
    ([(403, {"error": "locked"})], stats.SIGN_IN, "Wardrift did not accept that username and password"),
    ([(403, b"<html>"), (403, b"<html>")], stats.BUSY, "Wardrift turned the sign-in away. Try again later"),
    ([(200, {"session": {"token": ""}})], stats.ERROR, "Wardrift signed in but sent no session"),
    ([(200, {"session": {"token": 5}})], stats.ERROR, "Wardrift signed in but sent no session"),
    ([(200, [])], stats.ERROR, "Wardrift signed in but sent no session"),
    ([(502, b"")], stats.BUSY, "Wardrift is busy (502)"),
])
def test_a_sign_in_that_did_not_work_keeps_nothing(sites, replies, state, words):
    sites.replies += replies
    answer, session = stats.sign_in_wardrift("blackbeard", "wrong", sites.url)
    assert (answer.state, answer.detail, session) == (state, words, None)
    assert len(sites.requests) == len(replies)


def test_a_sign_in_without_a_name_or_a_password_asks_no_one(sites):
    for name, word in (("", "word"), ("   ", "word"), ("blackbeard", ""), (None, None)):
        answer, session = stats.sign_in_wardrift(name, word, sites.url)
        assert (answer.state, session) == (stats.SIGN_IN, None)
    assert sites.requests == []


def test_no_internet_is_told_apart_from_a_site_that_gives_no_answer(monkeypatch):
    answer = stats.fetch_wdgwars(KEYS, "http://127.0.0.1:9")
    assert answer.state == stats.BUSY and not answer.reached and answer.detail.startswith("Connection problem")
    assert "Will try again" not in answer.detail

    def fail(error):
        def request(*args, **kwargs):
            raise error
        monkeypatch.setattr(stats, "_request", request)
    fail(socket.gaierror(-3, "Temporary failure in name resolution"))
    answer = stats.fetch_wigle(KEYS, "https://api.wigle.net")
    assert (answer.state, answer.detail, answer.reached) == (stats.OFFLINE, "No internet connection", False)
    fail(socket.timeout())
    answer, session = stats.sign_in_wardrift("blackbeard", "word", "https://api.wardrift.net")
    assert (answer.state, answer.detail, answer.reached, session) == (stats.BUSY, "No answer in time", False, None)
    fail(ConnectionResetError(104, "Connection reset by peer"))
    answer = stats.fetch_wardrift({}, "https://api.wardrift.net", session=SESSION)
    assert (answer.state, answer.detail) == (stats.BUSY, "Connection problem: Connection reset by peer")


def test_the_mark_of_a_key_says_whose_numbers_they_are_without_the_key():
    assert stats.mark("wigle", KEYS) == stats.mark("wigle", dict(KEYS, wdgwars_key="x"))
    assert stats.mark("wigle", KEYS) != stats.mark("wigle", OTHER) and len(stats.mark("wigle", KEYS)) == 16
    assert KEYS["wigle_token"] not in stats.mark("wigle", KEYS)
    assert stats.mark("wigle", dict(KEYS, wigle_token="")) == "" == stats.mark("wdgwars", dict(KEYS, wdgwars_key=""))
    assert stats.mark("wardrift", KEYS, {"token": "t", "username": "BlackBeard"}) == "blackbeard"
    assert stats.mark("wardrift", KEYS, {"username": "blackbeard"}) == "" == stats.mark("wardrift", KEYS, None)


def test_the_first_look_asks_each_linked_site_once_and_then_only_as_often_as_the_site_allows():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    sites.open.clear()
    assert held.refresh(KEYS) == list(stats.SERVICES) and held.refresh(KEYS) == []
    assert all(held.busy(service) and held.view(service, KEYS)["busy"] for service in stats.SERVICES)
    sites.open.set()
    settle(held)
    assert sites.names() == list(stats.SERVICES) and not held.busy("wigle")
    for service in stats.SERVICES:
        view = held.view(service, KEYS)
        assert (view["state"], view["numbers"], view["time"], view["busy"]) == (stats.OK, NUMBERS[service], NOW, False)
        assert view["ready"] and view["detail"] == "" and view["growth"] is None and view["last_find"] == 0
    clock.move(29 * 60)
    assert look(held) == []
    clock.move(61)
    assert look(held) == ["wdgwars", "wardrift"]
    clock.move(2 * 3600 + 29 * 60)
    assert look(held) == ["wdgwars", "wardrift"]
    clock.move(60)
    assert look(held) == ["wigle"]
    assert sites.names() == ["wigle", "wdgwars", "wdgwars", "wardrift", "wardrift"]


def test_the_questions_carry_the_keys_and_the_session_of_the_moment():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    asked = {service: (saved, session) for service, saved, session in sites.asked}
    assert asked["wigle"][0] == KEYS and asked["wardrift"][1] == SESSION
    assert held.endpoints == stats.ENDPOINTS and held.endpoints is not stats.ENDPOINTS


def test_only_linked_sites_are_asked():
    clock, sites = Clock(), Answers()
    none = accounts.load("/nonexistent/accounts.json")
    held = make(clock, sites, signed_in=False)
    assert held.linked(none) == [] and look(held, none) == [] and look(held, none, manual=True) == []
    assert held.linked(KEYS) == ["wigle", "wdgwars"] and not held.ready("wardrift", KEYS)
    assert look(held, dict(none, wdgwars_key="f" * 64)) == ["wdgwars"]
    assert [held.view(service, none)["state"] for service in stats.SERVICES] == \
        [stats.NO_KEY, stats.NO_KEY, stats.SIGN_IN]
    assert held.view("wdgwars", none)["numbers"] == {} and not held.view("wdgwars", none)["ready"]


def test_refresh_by_hand_asks_again_but_not_within_a_minute():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    assert look(held) == list(stats.SERVICES)
    assert look(held, manual=True) == [] and held.wait("wigle") == 60
    clock.move(59)
    assert look(held, manual=True) == [] and held.wait("wigle") == 1
    clock.move(1)
    assert held.wait("wigle") == 0 and held.refresh(KEYS, manual=True, services=("wigle",)) == ["wigle"]
    settle(held)
    assert look(held, manual=True) == ["wdgwars", "wardrift"]


def test_a_site_that_asks_to_wait_is_left_alone_for_that_long_whatever_is_pressed():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(3 * 3600)
    sites.reply["wigle"] = stats.Answer(stats.BUSY, "WiGLE asks to wait a while", wait=900)
    assert "wigle" in look(held)
    view = held.view("wigle", KEYS)
    assert (view["state"], view["detail"], view["numbers"]) == (stats.BUSY, "WiGLE asks to wait a while",
                                                               NUMBERS["wigle"])
    assert view["time"] == NOW
    clock.move(600)
    assert "wigle" not in look(held, manual=True) and held.wait("wigle") == 300
    clock.move(301)
    assert held.wait("wigle") == 0 and "wigle" in look(held, manual=True)


def test_a_wait_far_longer_than_any_site_asks_for_is_a_wrong_clock_and_is_not_kept(tmp_path):
    clock, sites = Clock(), Answers()
    held = make(clock, sites, tmp_path / "stats.json")
    sites.reply["wigle"] = stats.Answer(stats.BUSY, "WiGLE asks to wait a while", wait=900)
    look(held)
    clock.now -= 86400 * 300
    again = make(clock, sites, tmp_path / "stats.json")
    assert again.wait("wigle") == 0 and "wigle" in look(again)


def test_with_no_internet_a_site_is_asked_again_after_a_minute_and_the_saved_numbers_stay():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(3 * 3600)
    for service in stats.SERVICES:
        sites.reply[service] = stats.Answer(stats.OFFLINE, "No internet connection", reached=False)
    assert look(held) == list(stats.SERVICES)
    view = held.view("wdgwars", KEYS)
    assert (view["state"], view["detail"], view["numbers"], view["time"]) == \
        (stats.OFFLINE, "No internet connection", NUMBERS["wdgwars"], NOW)
    clock.move(59)
    assert look(held) == []
    clock.move(1)
    assert look(held) == list(stats.SERVICES)
    assert held.logos.wanted == 3, "a logo is looked for only after a site has answered"


def test_a_new_start_asks_at_once_unless_the_saved_answer_is_a_few_minutes_old(tmp_path):
    clock, sites = Clock(), Answers()
    path = tmp_path / "config" / "stats.json"
    look(make(clock, sites, path))
    sites.names()
    clock.move(9 * 60)
    again = make(clock, sites, path, signed_in=False)
    assert again.signed_in() == "blackbeard" and look(again) == []
    assert again.view("wigle", KEYS)["numbers"] == NUMBERS["wigle"]
    assert again.view("wardrift", KEYS)["numbers"] == NUMBERS["wardrift"]
    clock.move(61)
    later = make(clock, sites, path, signed_in=False)
    assert look(later) == list(stats.SERVICES)
    clock.now -= 3600
    early = make(clock, sites, path, signed_in=False)
    assert look(early) == list(stats.SERVICES), "an answer from the future is a clock that moved"


def test_a_new_key_hides_the_old_numbers_and_is_asked_once_even_when_the_site_refuses_it():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    sites.names()
    view = held.view("wigle", OTHER)
    assert (view["state"], view["numbers"], view["time"], view["detail"]) == ("", {}, 0, "")
    assert held.view("wardrift", OTHER)["numbers"] == NUMBERS["wardrift"]
    assert look(held, OTHER) == [], "the same site is not asked twice within a minute"
    clock.move(60)
    sites.reply["wigle"] = stats.Answer(stats.AUTH, "WiGLE did not accept the name and token")
    sites.reply["wdgwars"] = stats.Answer(stats.OFFLINE, "No internet connection", reached=False)
    assert look(held, OTHER) == ["wigle", "wdgwars"]
    view = held.view("wigle", OTHER)
    assert (view["state"], view["detail"], view["numbers"]) == (stats.AUTH, "WiGLE did not accept the name and token",
                                                               {})
    assert held.view("wdgwars", OTHER)["state"] == stats.OFFLINE and held.view("wdgwars", OTHER)["numbers"] == {}
    for _ in range(5):
        assert look(held, OTHER) == []
    clock.move(60)
    assert look(held, OTHER) == ["wdgwars"]
    clock.move(3600)
    assert "wigle" not in look(held, OTHER)
    assert held.view("wigle", KEYS)["state"] == "" and held.view("wigle", KEYS)["numbers"] == {}


def test_the_old_key_brings_its_numbers_and_growth_back_and_another_account_starts_afresh():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(86400)
    sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"], wifi=48300))
    look(held, manual=True)
    assert held.view("wigle", KEYS)["growth"] == (89, 86400)
    clock.move(120)
    sites.reply["wigle"] = stats.Answer(stats.AUTH, "WiGLE did not accept the key")
    look(held, OTHER)
    clock.move(120)
    sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"], wifi=48300))
    assert "wigle" in look(held)
    assert held.view("wigle", KEYS)["growth"] == (89, 86400 + 240)
    clock.move(120)
    sites.reply["wigle"] = stats.Answer(stats.OK, "", {"user": "anne", "wifi": 12})
    look(held, OTHER)
    view = held.view("wigle", OTHER)
    assert (view["numbers"], view["growth"], view["last_find"]) == ({"user": "anne", "wifi": 12}, None, 0)
    assert held.view("wigle", KEYS)["numbers"] == {}


def test_a_key_the_site_refuses_shows_no_numbers_until_it_is_accepted_again():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(3 * 3600)
    sites.reply["wigle"] = stats.Answer(stats.AUTH, "WiGLE did not accept the key")
    look(held)
    view = held.view("wigle", KEYS)
    assert (view["state"], view["numbers"], view["time"], view["growth"]) == (stats.AUTH, {}, 0, None)
    clock.move(3 * 3600)
    sites.reply["wigle"] = stats.Answer(stats.OK, "", dict(NUMBERS["wigle"]))
    look(held)
    assert held.view("wigle", KEYS)["numbers"] == NUMBERS["wigle"]


def test_a_question_with_no_answer_is_given_up_and_its_late_answer_is_dropped():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    sites.open.clear()
    assert held.refresh(KEYS, services=("wigle",)) == ["wigle"]
    clock.move(stats.LOST_AFTER - 1)
    assert held.refresh(KEYS, services=("wigle",)) == [] and held.busy("wigle")
    clock.move(1)
    assert not held.busy("wigle")
    assert held.refresh(KEYS, services=("wigle",)) == []
    view = held.view("wigle", KEYS)
    assert (view["state"], view["detail"], view["busy"], view["numbers"]) == (stats.BUSY, "No answer in time", False,
                                                                             {})
    sites.open.set()
    finish()
    assert held.view("wigle", KEYS)["numbers"] == {}, "the late answer belongs to a question that was given up"
    clock.move(60)
    assert look(held) == list(stats.SERVICES) and held.view("wigle", KEYS)["numbers"] == NUMBERS["wigle"]


def test_an_answer_for_a_question_nobody_holds_is_not_kept():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    assert held.record("wigle", stats.Answer(stats.OK, "", {"wifi": 1}), token=object()) is False
    assert held.view("wigle", KEYS)["numbers"] == {}
    assert held.record("wigle", stats.Answer(stats.OK, "", {"wifi": 1}), key=stats.mark("wigle", KEYS)) is True
    assert held.view("wigle", KEYS)["numbers"] == {"wifi": 1}


def test_a_reader_that_fails_is_noted_and_shown_as_an_answer_that_cannot_be_read(noted):
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    sites.reply["wdgwars"] = KeyError("total")
    look(held)
    view = held.view("wdgwars", KEYS)
    assert (view["state"], view["detail"]) == (stats.ERROR, "WDGWars sent an answer this version cannot read")
    assert "Stats from WDGWars" in noted.read_text() and "KeyError" in noted.read_text()
    assert held.view("wigle", KEYS)["state"] == stats.OK


def test_an_answer_that_cannot_be_kept_is_noted_and_the_site_is_not_asked_over_and_over(noted, monkeypatch):
    clock, sites = Clock(), Answers()
    held = make(clock, sites)

    def broken(*args):
        raise RuntimeError("boom")
    monkeypatch.setattr(held, "_grow", broken)
    assert look(held) == ["wigle", "wdgwars", "wardrift"]
    assert "Keeping the stats from WiGLE" in noted.read_text() and "RuntimeError" in noted.read_text()
    assert not any(held.busy(service) for service in stats.SERVICES)
    clock.move(120)
    assert look(held) == [] and sites.names() == ["wigle", "wdgwars", "wardrift"]


def test_one_point_a_day_is_kept_and_says_how_the_main_number_grew():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    for day, wifi in enumerate((100, 100, 130, 130, 130, 130, 130, 130, 130, 171)):
        sites.reply["wigle"] = stats.Answer(stats.OK, "", {"wifi": wifi})
        look(held, manual=True)
        clock.move(3600)
        sites.reply["wigle"] = stats.Answer(stats.OK, "", {"wifi": wifi})
        look(held, manual=True)
        clock.move(86400 - 3600)
    points = held.data["history"]["wigle"]
    assert len(points) == 10 and [value for _, value in points] == [100, 100, 130, 130, 130, 130, 130, 130, 130, 171]
    assert points[0][0] == NOW + 3600, "the newest answer of a day replaces the older one"
    view = held.view("wigle", KEYS)
    assert view["growth"] == (41, 6 * 86400) and view["last_find"] == points[-1][0]
    assert stats.growth(points[:1], clock.now) is None and stats.growth([], clock.now) is None
    assert stats.growth([[NOW, 5], [NOW + 600, 9]], NOW + 600) is None, "under an hour says nothing yet"
    assert stats.growth([[NOW - 30 * 86400, 5], [NOW, 9]], NOW) == (4, 30 * 86400)
    assert stats.last_find([[1, 5], [2, 5], [3, 4]]) == 0 and stats.last_find([[1, 5], [2, 6], [3, 6]]) == 2


def test_points_older_than_the_history_and_points_from_the_future_are_dropped():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    held.data["history"]["wigle"] = [[NOW - 401 * 86400, 1], [NOW - 399 * 86400, 2], [NOW + 86400, 99]]
    held.data["services"]["wigle"] = {"owner": stats.mark("wigle", KEYS), "key": stats.mark("wigle", KEYS)}
    look(held)
    assert [value for _, value in held.data["history"]["wigle"]] == [2, 48211]


def test_signing_in_keeps_the_session_reads_the_stats_and_never_keeps_the_password(tmp_path, monkeypatch):
    clock, sites = Clock(), Answers()
    path = tmp_path / "stats.json"
    held = make(clock, sites, path, signed_in=False)
    seen, said, changes = [], [], []
    held.on_change = lambda: changes.append(held.signing())

    def site(username, password, base):
        seen.append((username, password, base, held.signing(), held.view("wardrift", KEYS)["busy"]))
        return stats.Answer(stats.OK, "Signed in to Wardrift as blackbeard"), dict(SESSION)
    monkeypatch.setattr(stats, "sign_in_wardrift", site)
    held.sign_in("blackbeard", "s3cret pass", said.append)
    settle(held)
    assert seen == [("blackbeard", "s3cret pass", stats.ENDPOINTS["wardrift"], True, True)]
    assert [answer.detail for answer in said] == ["Signed in to Wardrift as blackbeard"]
    assert changes[0] is True and changes[-1] is False
    assert held.signed_in() == held.last_user() == "blackbeard" and held.ready("wardrift", KEYS)
    assert sites.names() == ["wardrift"] and held.view("wardrift", KEYS)["numbers"] == NUMBERS["wardrift"]
    saved = path.read_text()
    assert "s3cret" not in saved and json.loads(saved)["wardrift_session"] == SESSION
    assert stats.Stats(path, logos=NoLogos()).signed_in() == "blackbeard"


def test_a_sign_in_that_fails_changes_nothing_and_one_that_breaks_is_noted(tmp_path, monkeypatch, noted):
    clock, sites = Clock(), Answers()
    held = make(clock, sites, tmp_path / "stats.json")
    look(held)
    said = []
    refused = stats.Answer(stats.SIGN_IN, "Wardrift did not accept that username and password")
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: (refused, None))
    held.sign_in("blackbeard", "wrong", said.append)
    settle(held)
    assert said == [refused] and held.signed_in() == "blackbeard"
    assert held.view("wardrift", KEYS)["numbers"] == NUMBERS["wardrift"]

    def broken(*args):
        raise RuntimeError("boom")
    monkeypatch.setattr(stats, "sign_in_wardrift", broken)
    held.sign_in("blackbeard", "word", said.append)
    settle(held)
    assert (said[-1].state, said[-1].detail) == (stats.ERROR, "The sign-in could not be finished")
    assert "Wardrift sign-in" in noted.read_text() and held.signed_in() == "blackbeard" and not held.signing()

    def deaf(answer):
        raise RuntimeError("nobody listens")
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: (refused, None))
    held.sign_in("blackbeard", "word", deaf)
    settle(held)
    assert "nobody listens" in noted.read_text() and not held.signing()


def test_signing_in_as_someone_else_drops_the_numbers_of_the_first_account(monkeypatch):
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(86400)
    look(held, manual=True)
    assert len(held.data["history"]["wardrift"]) == 2
    other = {"token": "tok-2", "expires": "", "username": "Anne"}
    sites.open.clear()
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: (stats.Answer(stats.OK, "Signed in"), dict(other)))
    held.sign_in("Anne", "word")
    deadline = time.monotonic() + 5
    while not sites.asked and time.monotonic() < deadline:
        time.sleep(0.002)
    view = held.view("wardrift", KEYS)
    assert (view["numbers"], view["busy"], held.signed_in()) == ({}, True, "Anne")
    assert "wardrift" not in held.data["history"]
    sites.open.set()
    settle(held)
    assert held.view("wardrift", KEYS)["numbers"] == NUMBERS["wardrift"] and sites.asked[-1][2] == other
    assert len(held.data["history"]["wardrift"]) == 1


def test_signing_in_again_as_the_same_user_keeps_the_numbers_and_ends_a_wait(monkeypatch):
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    clock.move(86400)
    sites.reply["wardrift"] = stats.Answer(stats.BUSY, "Wardrift turned the question away", wait=300)
    look(held)
    assert held.wait("wardrift") == 300
    sites.reply["wardrift"] = stats.Answer(stats.OK, "", dict(NUMBERS["wardrift"], networks=41100))
    again = dict(SESSION, token="tok-9", username="BLACKBEARD")
    monkeypatch.setattr(stats, "sign_in_wardrift", lambda *args: (stats.Answer(stats.OK, "Signed in"), dict(again)))
    held.sign_in("BLACKBEARD", "word")
    settle(held)
    view = held.view("wardrift", KEYS)
    assert view["numbers"]["networks"] == 41100 and view["growth"] == (23, 86400)
    assert sites.asked[-1][2]["token"] == "tok-9"


def test_when_wardrift_ends_the_session_only_the_user_name_is_kept(tmp_path):
    clock, sites = Clock(), Answers()
    path = tmp_path / "stats.json"
    held = make(clock, sites, path)
    look(held)
    clock.move(3600)
    sites.reply["wardrift"] = stats.Answer(stats.SIGN_IN, stats.ENDED)
    look(held)
    assert held.signed_in() == "" and held.last_user() == "blackbeard" and not held.ready("wardrift", KEYS)
    view = held.view("wardrift", KEYS)
    assert (view["state"], view["detail"], view["numbers"], view["ready"]) == (stats.SIGN_IN, stats.ENDED, {}, False)
    assert json.loads(path.read_text())["wardrift_session"] == {"username": "blackbeard"}
    assert "tok-1" not in path.read_text()
    clock.move(86400)
    assert look(held) == ["wigle", "wdgwars"]
    again = stats.Stats(path, logos=NoLogos())
    assert again.signed_in() == "" and again.last_user() == "blackbeard"
    assert again.view("wardrift", KEYS)["detail"] == stats.ENDED


def test_signing_out_erases_the_session_and_the_wardrift_numbers(tmp_path):
    clock, sites = Clock(), Answers()
    path = tmp_path / "stats.json"
    held = make(clock, sites, path)
    look(held)
    changes = []
    held.on_change = lambda: changes.append(1)
    held.sign_out()
    assert changes == [1] and held.signed_in() == held.last_user() == ""
    view = held.view("wardrift", KEYS)
    assert (view["state"], view["detail"], view["numbers"]) == (stats.SIGN_IN, "", {})
    saved = json.loads(path.read_text())
    assert saved["wardrift_session"] == {} and "wardrift" not in saved["services"]
    assert "wardrift" not in saved["history"] and "tok-1" not in path.read_text()
    assert held.view("wigle", KEYS)["numbers"] == NUMBERS["wigle"]


def test_signing_out_while_wardrift_is_being_asked_drops_that_answer():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    sites.open.clear()
    held.refresh(KEYS, services=("wardrift",))
    held.sign_out()
    sites.open.set()
    finish()
    assert "wardrift" not in held.data["services"] and held.view("wardrift", KEYS)["numbers"] == {}


def test_the_file_is_private_and_sits_beside_the_keys(tmp_path):
    clock, sites = Clock(), Answers()
    assert stats.path_for(tmp_path / "deep" / "accounts.json") == tmp_path / "deep" / "stats.json"
    assert stats.path_for().name == "stats.json" and stats.path_for().parent == accounts.PATH.parent
    path = stats.path_for(tmp_path / "deep" / "accounts.json")
    held = make(clock, sites, path)
    look(held)
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    assert sorted(item.name for item in path.parent.iterdir()) == ["stats.json"]
    saved = json.loads(path.read_text())
    assert sorted(saved) == ["history", "services", "wardrift_session"]
    entry = saved["services"]["wigle"]
    assert entry["numbers"] == NUMBERS["wigle"] and entry["key"] == entry["owner"] == stats.mark("wigle", KEYS)
    for secret in (KEYS["wigle_token"], KEYS["wdgwars_key"], KEYS["wardrift_key"], KEYS["wigle_name"]):
        assert secret not in path.read_text()


def test_a_file_that_cannot_be_written_is_noted_and_the_numbers_are_still_shown(tmp_path, noted):
    clock, sites = Clock(), Answers()
    (tmp_path / "file").write_text("in the way")
    held = make(clock, sites, tmp_path / "file" / "stats.json")
    look(held)
    assert held.view("wigle", KEYS)["numbers"] == NUMBERS["wigle"] and "Saving the stats" in noted.read_text()


@pytest.mark.parametrize("text", ["", "not json", "[1, 2]", "null", "7", '"words"', "[" * 100000,
                                  '{"services": 5, "history": "x", "wardrift_session": [1]}',
                                  '{"services": {"wigle": 5, "wdgwars": []}, "history": {"wigle": {"a": 1}}}'])
def test_a_damaged_file_starts_empty(tmp_path, text):
    path = tmp_path / "stats.json"
    path.write_text(text)
    held = stats.Stats(path, logos=NoLogos())
    assert held.data == {"services": {}, "history": {}, "wardrift_session": {}}
    assert held.view("wigle", KEYS)["numbers"] == {} and held.signed_in() == ""


def test_every_value_of_the_file_is_checked_before_a_screen_sees_it(tmp_path):
    path = tmp_path / "stats.json"
    key = stats.mark("wigle", KEYS)
    path.write_text(json.dumps({
        "services": {"wigle": {"state": "ok", "detail": ["x"], "key": key, "owner": key, "time": "soon",
                               "checked": True, "wait_until": 1e300,
                               "numbers": {"wifi": "48211", "user": {"a": 1}, "rank": 1e400, "month": [3],
                                           "gang": "Owls\x1b[31m", "bluetooth": -5.5, "cell": 10 ** 20}},
                     "wdgwars": {"state": "dancing", "numbers": "many"}, "other": {"state": "ok"}},
        "history": {"wigle": [[NOW, 5], "x", [NOW + 5, "9"], [None, 3], [NOW + 9, 7.5], [NOW - 9, 4, 4],
                              [NOW + 3, True], [1e300, 8], [NOW - 86400, 2]], "wdgwars": 5},
        "wardrift_session": {"token": ["x"], "username": " black\nbeard ", "expires": 5}}))
    held = stats.Stats(path, clock=lambda: NOW, logos=NoLogos())
    entry = held.data["services"]["wigle"]
    assert entry == {"state": "ok", "detail": "", "key": key, "owner": key, "time": 0, "checked": 0, "wait_until": 0,
                     "numbers": {"wifi": 48211, "gang": "Owls[31m", "bluetooth": -5}}
    assert held.data["services"]["wdgwars"]["state"] == "" and held.data["services"]["wdgwars"]["numbers"] == {}
    assert sorted(held.data["services"]) == ["wdgwars", "wigle"]
    assert held.data["history"] == {"wigle": [[NOW - 86400, 2], [NOW, 5]]}
    assert held.data["wardrift_session"] == {"username": "blackbeard"} and held.signed_in() == ""
    view = held.view("wigle", KEYS)
    assert view["numbers"] == {"wifi": 48211, "gang": "Owls[31m", "bluetooth": -5} and view["growth"] == (3, 86400)
    assert held.view("wdgwars", KEYS)["state"] == ""


def test_a_session_from_the_file_is_used_and_a_token_far_too_long_is_cut(tmp_path):
    path = tmp_path / "stats.json"
    path.write_text(json.dumps({"wardrift_session": {"token": "t" * 9000, "username": "blackbeard",
                                                     "expires": "2027-01-01"}}))
    held = stats.Stats(path, logos=NoLogos())
    assert held.signed_in() == "blackbeard" and len(held.data["wardrift_session"]["token"]) == 4096
    assert held.data["wardrift_session"]["expires"] == "2027-01-01"
    path.write_text(json.dumps({"wardrift_session": {"token": "tok"}}))
    assert stats.Stats(path, logos=NoLogos()).data["wardrift_session"] == {}


def test_changes_are_told_to_the_screen_when_a_question_starts_and_when_its_answer_is_in():
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    changes = []
    held.on_change = lambda: changes.append(sorted(held._asks))
    sites.open.clear()
    held.refresh(KEYS, services=("wigle",))
    assert changes == [["wigle"]]
    sites.open.set()
    settle(held)
    assert changes == [["wigle"], []]
    held.logos.on_change()
    assert len(changes) == 3, "a logo that arrives redraws the screen too"


def test_nothing_in_memory_is_written_anywhere(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    clock, sites = Clock(), Answers()
    held = make(clock, sites)
    look(held)
    held.sign_out()
    assert list(tmp_path.iterdir()) == [] and held.path is None
    assert stats.Stats().logos.folder is None
