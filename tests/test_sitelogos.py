"""The logos on the Stats screens: where a site's logo is looked for, what counts as one, and what is kept."""

import http.server
import io
import json
import os
import threading
import time

from PIL import Image
import pytest

from quartermaster import sitelogos, uploads

BASE = "https://site.example/"
PAGE = """<html><head>
<link rel="icon" href="/small.png" sizes="32x32">
<link rel="apple-touch-icon" sizes="180x180" href="touch-180.png">
<link rel="apple-touch-icon" href='/touch.png'>
<link rel="mask-icon" href="/mask.png" color="#000">
<link rel="icon" type="image/svg+xml" href="/drawing">
<link rel="icon" href="/vector.SVG?v=2">
<link rel="shortcut icon" href=//cdn.example.net/fav.png sizes=64x64>
<link rel="stylesheet" href="/style.css">
<link data-rel="icon" rel="preload" href="/not-an-icon.png">
<link rel="icon" href="http://plain.example.net/plain.png" sizes="512x512">
<link rel="icon" href="/big.png?a=1&amp;b=2" sizes="192x192">
<link rel="icon" href="http://[broken" sizes="900x900">
<link rel="manifest" href="/app/site.webmanifest">
</head><body>
<img src="/img/site-logo.png"><img src="https://other.example/logo.png"><img src="/img/photo.png">
<img src="/img/Logo-dark.webp"><img src="/img/logo.svg"><img src="/a/logo1.png"><img src="/a/logo2.png">
</body></html>"""
ICONS = ["https://site.example/touch-180.png", "https://site.example/touch.png",
         "https://site.example/big.png?a=1&b=2", "https://cdn.example.net/fav.png", "https://site.example/small.png",
         "https://site.example/favicon.ico"]
MANIFEST = json.dumps({"icons": [
    {"src": "icons/192.png", "sizes": "192x192", "type": "image/png"},
    {"src": "/icons/512.png", "sizes": "512x512"},
    {"src": "icons/mono.png", "sizes": "1024x1024", "purpose": "monochrome"},
    {"src": "icons/logo.svg", "sizes": "any"},
    {"src": "icons/drawn", "sizes": "2048x2048", "type": "image/svg+xml"},
    {"src": 7}, "text", {"sizes": "64x64"},
    {"src": "http://plain.example/x.png", "sizes": "900x900"},
    {"src": "icons/any.png"}]})
LISTED = ["https://site.example/icons/512.png", "https://site.example/app/icons/192.png",
          "https://site.example/app/icons/any.png"]
LOGOS = ["https://site.example/img/site-logo.png", "https://site.example/img/Logo-dark.webp",
         "https://site.example/a/logo1.png"]
HOMES = {"wigle": "https://wigle.example/", "wdgwars": "https://wdgwars.example/",
         "wardrift": "https://wardrift.example/"}
REAL_HOMES = dict(sitelogos.HOMES)


def picture(size=(64, 64), color=(200, 30, 30, 255), kind="PNG"):
    out = io.BytesIO()
    image = Image.new("RGBA", size, color)
    (image.convert("RGB") if kind in ("JPEG", "BMP") else image).save(out, kind)
    return out.getvalue()


class Clock:
    """The time of day and the steady clock, moved together by the test. It starts a little after the real time, so
    a picture written during a test is never dated after it."""

    def __init__(self):
        self.now, self.ticks = int(time.time()) + 10, 9000.0

    def time(self):
        return self.now

    def mono(self):
        return self.ticks

    def move(self, seconds):
        self.now += seconds
        self.ticks += seconds


class Web:
    """Stands in for the sites: what each address gives, and every address that was asked."""

    def __init__(self, pages=None):
        self.pages = dict(pages or {})
        self.asked = []
        self.open = threading.Event()
        self.open.set()

    def get(self, url):
        self.asked.append(url)
        self.open.wait(5)
        found = self.pages.get(url)
        if found is None:
            raise OSError("404")
        if isinstance(found, Exception):
            raise found
        return found


def simple():
    """Two sites that each name one icon."""
    web = Web()
    for site in ("wigle", "wdgwars"):
        web.pages[HOMES[site]] = b'<link rel="icon" href="/icon.png">'
        web.pages[HOMES[site] + "icon.png"] = picture()
    return web


def make(tmp_path, web, clock=None, **more):
    clock = clock or Clock()
    return sitelogos.Logos(tmp_path / "logos", homes=HOMES, get=web.get, clock=clock.time, mono=clock.mono, **more)


def read(logos):
    """Want the missing logos and wait until they are in."""
    wanted = logos.want()
    finish()
    return wanted


def finish():
    for thread in threading.enumerate():
        if thread.name == "stats-logos":
            thread.join(5)
            assert not thread.is_alive()


def test_the_icons_a_home_page_names_come_best_first_and_drawings_are_left_out():
    assert sitelogos.icon_links(PAGE, BASE) == ICONS
    assert sitelogos.icon_links("", BASE) == ["https://site.example/favicon.ico"]
    assert sitelogos.icon_links("<link rel=icon href=/a.png><link rel=icon href=/a.png>", BASE) == [
        "https://site.example/a.png", "https://site.example/favicon.ico"]
    late = "x" * 200000 + '<link rel="icon" href="/late.png">'
    assert sitelogos.icon_links(late, BASE) == ["https://site.example/favicon.ico"]


def test_the_manifest_of_a_page_is_found_and_its_icons_come_largest_first():
    link = sitelogos.manifest_link(PAGE, BASE)
    assert link == "https://site.example/app/site.webmanifest" and sitelogos.manifest_link("<p>none</p>", BASE) == ""
    assert sitelogos.manifest_icons(MANIFEST, link) == LISTED
    for text in ("not json", "[1, 2]", '{"icons": 5}', '{"icons": {"src": "a.png"}}', "[" * 100000, "", "null"):
        assert sitelogos.manifest_icons(text, link) == []
    many = json.dumps({"icons": [{"src": "%d.png" % number} for number in range(60)]})
    assert len(sitelogos.manifest_icons(many, link)) == 40


def test_pictures_of_the_page_count_only_from_the_site_itself_and_only_when_they_say_logo():
    assert sitelogos.page_logos(PAGE, BASE) == LOGOS
    assert sitelogos.page_logos('<img src="/logo.png">', "http://plain.example/") == []
    assert sitelogos.page_logos('<img alt="logo"><img src="http://[broken/logo.png">', BASE) == []


def test_a_logo_is_looked_for_in_the_order_the_desktop_app_uses_and_never_in_more_than_a_few_places():
    web = Web({"https://site.example/app/site.webmanifest": MANIFEST.encode()})
    found = sitelogos.candidates(PAGE, BASE, web.get)
    assert found == (LISTED[:1] + ICONS + LISTED[1:] + LOGOS)[:sitelogos.MOST] and len(found) == sitelogos.MOST
    assert web.asked == ["https://site.example/app/site.webmanifest"]
    assert sitelogos.candidates(PAGE, BASE, Web().get) == (ICONS + LOGOS)[:sitelogos.MOST]
    plain = Web()
    page = '<link rel="manifest" href="http://plain.example/m.json"><link rel="icon" href="/i.png">'
    assert sitelogos.candidates(page, BASE, plain.get) == ["https://site.example/i.png",
                                                           "https://site.example/favicon.ico"]
    assert plain.asked == [], "a manifest at an address that is not secure is not read"
    assert sitelogos.candidates("", BASE, plain.get) == ["https://site.example/favicon.ico"]


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "GIF", "ICO", "BMP", "WEBP"])
def test_every_common_kind_of_picture_is_a_logo(kind):
    Image.init()
    if kind not in Image.SAVE or kind not in Image.OPEN:
        pytest.skip("this Pillow cannot write %s" % kind)
    found = sitelogos.decode(picture((64, 64), kind=kind))
    assert found.mode == "RGBA" and found.size == (64, 64)
    assert found.getpixel((32, 32))[3] == 255 and found.getpixel((32, 32))[0] > 150


def test_a_logo_is_made_small_and_what_is_not_a_logo_is_refused(monkeypatch):
    assert sitelogos.decode(picture((512, 512))).size == (sitelogos.SIDE, sitelogos.SIDE)
    assert sitelogos.decode(picture((300, 100))).size == (96, 32)
    assert sitelogos.decode(picture((16, 16))).size == (16, 16)
    for refused in (b"", None, b"not a picture", b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
                    picture((8, 8)), picture((400, 100)), picture((20, 90)), picture()[:40]):
        assert sitelogos.decode(refused) is None
    monkeypatch.setattr(sitelogos, "MAX_PIXELS", 100 * 100)
    assert sitelogos.decode(picture((101, 100))) is None and sitelogos.decode(picture((100, 100))) is not None
    data = picture((90, 90))
    monkeypatch.setattr(sitelogos, "MAX_BYTES", len(data) - 1)
    assert sitelogos.decode(data) is None


def test_a_picture_that_claims_to_be_enormous_is_refused_before_it_is_read():
    import struct
    import zlib

    def chunk(name, body):
        return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))
    huge = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 60000, 60000, 8, 6, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(b"\x00" * 64)) + chunk(b"IEND", b"")
    assert sitelogos.decode(huge) is None


def test_the_wardrift_logo_ships_and_the_other_two_do_not():
    assert sorted(path.name for path in sitelogos.SHIPPED.iterdir()) == ["wardrift.png"]
    logos = sitelogos.Logos(None)
    shown = logos.picture("wardrift")
    assert shown.mode == "RGBA" and shown.size == (sitelogos.SIDE, sitelogos.SIDE)
    assert logos.picture("wardrift") is shown, "read once, then kept in memory"
    assert logos.picture("wigle") is None and logos.picture("wdgwars") is None
    assert REAL_HOMES == {"wigle": "https://wigle.net/", "wdgwars": "https://wdgwars.pl/",
                          "wardrift": "https://wardrift.net/"} and sorted(REAL_HOMES) == sorted(uploads.SERVICES)
    assert sitelogos.SAFE == ("https://",)


def test_without_a_folder_no_site_is_ever_read():
    web = Web()
    logos = sitelogos.Logos(None, homes=HOMES, get=web.get)
    assert logos.missing() == [] and read(logos) == [] and web.asked == []


def test_the_missing_logos_are_read_once_in_the_background_and_kept_on_the_device(tmp_path):
    web, clock = simple(), Clock()
    logos = make(tmp_path, web, clock)
    changes = []
    logos.on_change = lambda: changes.append(1)
    assert logos.picture("wigle") is None and logos.missing() == ["wigle", "wdgwars"]
    assert read(logos) == ["wigle", "wdgwars"]
    assert web.asked == ["https://wigle.example/", "https://wigle.example/icon.png", "https://wdgwars.example/",
                         "https://wdgwars.example/icon.png"]
    assert changes == [1], "the screen is told once, when the new pictures are in"
    for site in ("wigle", "wdgwars"):
        assert logos.picture(site).size == (64, 64)
        with Image.open(tmp_path / "logos" / (site + ".png")) as kept:
            assert kept.format == "PNG" and kept.size == (64, 64)
    assert sorted(path.name for path in (tmp_path / "logos").iterdir()) == ["wdgwars.png", "wigle.png"]
    del web.asked[:]
    assert logos.missing() == [] and read(logos) == [] and web.asked == []
    again = make(tmp_path, web, clock)
    assert again.picture("wigle").size == (64, 64) and again.missing() == [] and web.asked == []


def test_a_kept_logo_is_read_again_after_two_weeks_and_stays_when_the_site_cannot_be_reached(tmp_path):
    web, clock = simple(), Clock()
    logos = make(tmp_path, web, clock)
    for name in ("wigle.png", "wdgwars.png"):
        (tmp_path / "logos").mkdir(exist_ok=True)
        (tmp_path / "logos" / name).write_bytes(picture((40, 40)))
        os.utime(tmp_path / "logos" / name, (clock.now, clock.now))
    clock.move(sitelogos.KEEP - 1)
    assert logos.missing() == [] and logos.picture("wigle").size == (40, 40)
    clock.move(1)
    assert logos.missing() == ["wigle", "wdgwars"]
    web.pages[HOMES["wigle"] + "icon.png"] = OSError("no route")
    assert read(logos) == ["wigle", "wdgwars"]
    assert logos.picture("wigle").size == (40, 40), "the old picture stays"
    assert logos.picture("wdgwars").size == (64, 64)
    os.utime(tmp_path / "logos" / "wdgwars.png", (clock.now, clock.now))
    assert logos.missing() == []
    os.utime(tmp_path / "logos" / "wdgwars.png", (clock.now + 3600, clock.now + 3600))
    assert logos.missing() == ["wdgwars"], "a picture dated after now is from a wrong clock and is read again"


def test_a_site_that_gives_no_logo_is_left_alone_for_an_hour(tmp_path):
    web, clock = Web({HOMES["wigle"]: b"<p>no icons</p>", HOMES["wigle"] + "favicon.ico": b"not a picture"}), Clock()
    logos = make(tmp_path, web, clock)
    changes = []
    logos.on_change = lambda: changes.append(1)
    assert read(logos) == ["wigle", "wdgwars"] and logos.picture("wigle") is None and changes == []
    assert web.asked == ["https://wigle.example/", "https://wigle.example/favicon.ico", "https://wdgwars.example/",
                         "https://wdgwars.example/favicon.ico"]
    assert not (tmp_path / "logos").exists() or list((tmp_path / "logos").iterdir()) == []
    clock.move(sitelogos.RETRY - 1)
    assert logos.missing() == [] and read(logos) == []
    clock.move(1)
    web.pages[HOMES["wigle"] + "favicon.ico"] = picture((32, 32), kind="ICO")
    assert read(logos) == ["wigle", "wdgwars"]
    assert logos.picture("wigle").size == (32, 32) and logos.picture("wdgwars") is None and changes == [1]


def test_the_first_place_that_holds_a_picture_is_the_logo(tmp_path):
    page = b'<link rel="apple-touch-icon" href="/touch.png"><link rel="icon" href="/small.png" sizes="32x32">'
    web = Web({HOMES["wigle"]: page, HOMES["wigle"] + "touch.png": picture((400, 100)),
               HOMES["wigle"] + "small.png": picture((32, 32), (10, 200, 10, 255)),
               HOMES["wigle"] + "favicon.ico": picture((16, 16))})
    logos = make(tmp_path, web)
    assert logos.find("wigle").size == (32, 32)
    assert web.asked == ["https://wigle.example/", "https://wigle.example/touch.png", "https://wigle.example/small.png"]
    assert logos.find("wdgwars") is None


def test_a_picture_shipped_under_the_name_of_a_site_wins_and_that_site_is_never_read(tmp_path):
    shipped = tmp_path / "shipped"
    shipped.mkdir()
    (shipped / "wigle.jpg").write_bytes(picture((50, 50), kind="JPEG"))
    (shipped / "notes.txt").write_text("not a logo")
    web = simple()
    logos = make(tmp_path, web, shipped=shipped)
    (tmp_path / "logos").mkdir()
    (tmp_path / "logos" / "wigle.png").write_bytes(picture((40, 40)))
    assert logos.picture("wigle").size == (50, 50)
    assert logos.missing() == ["wdgwars", "wardrift"] and read(logos) == ["wdgwars", "wardrift"]
    assert not any(url.startswith(HOMES["wigle"]) for url in web.asked)
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "wdgwars.png").write_bytes(b"not a picture")
    assert make(tmp_path, web, shipped=broken).picture("wdgwars").size == (64, 64), "the kept one shows instead"


def test_only_one_reader_runs_at_a_time(tmp_path):
    web = simple()
    logos = make(tmp_path, web)
    web.open.clear()
    assert logos.want() == ["wigle", "wdgwars"] and logos.want() == []
    web.open.set()
    finish()
    assert logos.picture("wigle") is not None and logos.want() == []


def test_a_reader_that_breaks_is_noted_and_the_next_site_is_still_read(tmp_path, monkeypatch, noted):
    web = simple()
    logos = make(tmp_path, web)
    real = logos.find

    def find(site):
        if site == "wigle":
            raise RuntimeError("an answer nobody expected")
        return real(site)
    monkeypatch.setattr(logos, "find", find)
    assert read(logos) == ["wigle", "wdgwars"]
    assert logos.picture("wigle") is None and logos.picture("wdgwars") is not None
    assert "Logo of wigle" in noted.read_text() and "an answer nobody expected" in noted.read_text()
    assert logos.missing() == [] and logos.want() == []


def test_a_folder_that_cannot_be_written_shows_no_logo_and_breaks_nothing(tmp_path, noted):
    (tmp_path / "logos").write_text("a file where the folder should be")
    web = simple()
    logos = make(tmp_path, web)
    changes = []
    logos.on_change = lambda: changes.append(1)
    assert read(logos) == ["wigle", "wdgwars"]
    assert logos.picture("wigle") is None and changes == [] and logos.missing() == []
    assert not noted.exists()


class Site:
    """A local web server that answers each path with what the test set: (status, headers, body)."""

    def __init__(self):
        self.paths, self.requests = {}, []
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                site.requests.append((self.path, {name.lower(): value for name, value in self.headers.items()}))
                status, headers, body = site.paths.get(self.path, (404, {}, b"nothing here"))
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def site(monkeypatch):
    held = Site()
    monkeypatch.setattr(sitelogos, "SAFE", ("https://", held.url + "/"))
    yield held
    held.close()


def test_a_page_is_asked_as_a_browser_and_a_moved_one_is_followed(site):
    site.paths["/"] = (200, {}, b"<p>home</p>")
    site.paths["/old.ico"] = (302, {"Location": "/new.png"}, b"")
    site.paths["/new.png"] = (200, {}, picture((48, 48)))
    assert sitelogos.get(site.url + "/") == b"<p>home</p>"
    path, headers = site.requests[0]
    assert path == "/" and headers["user-agent"] == uploads.BROWSER_AGENT and headers["accept"] == sitelogos.ACCEPT
    assert "authorization" not in headers and "cookie" not in headers
    assert sitelogos.decode(sitelogos.get(site.url + "/old.ico")).size == (48, 48)
    with pytest.raises(OSError):
        sitelogos.get(site.url + "/missing.png")


def test_an_answer_that_ends_on_an_address_that_is_not_secure_is_dropped(site, monkeypatch):
    site.paths["/moved"] = (302, {"Location": "/landed.png"}, b"")
    site.paths["/landed.png"] = (200, {}, picture())
    assert sitelogos.get(site.url + "/moved") == picture()
    monkeypatch.setattr(sitelogos, "SAFE", ("https://", site.url + "/moved"))
    assert sitelogos.get(site.url + "/moved") == b""
    assert sitelogos.SAFE != ("https://",) and sitelogos._safe(["http://127.0.0.1/x", "https://a/b", "ftp://a/b",
                                                                  "file:///etc/passwd", "https://a/b"]) == ["https://a/b"]


def test_no_more_of_an_answer_is_read_than_a_logo_may_weigh(site, monkeypatch):
    monkeypatch.setattr(sitelogos, "MAX_BYTES", 1000)
    site.paths["/heavy.png"] = (200, {}, b"x" * 5000)
    data = sitelogos.get(site.url + "/heavy.png")
    assert len(data) == 1001 and sitelogos.decode(data) is None


def test_the_whole_search_runs_against_a_real_page(site, tmp_path):
    site.paths["/"] = (200, {}, b'<link rel="manifest" href="/m.json"><link rel="icon" href="/drawn.svg">')
    site.paths["/m.json"] = (200, {}, json.dumps({"icons": [{"src": "/big.png", "sizes": "512x512"}]}).encode())
    site.paths["/big.png"] = (200, {}, picture((512, 512), (20, 40, 220, 255)))
    logos = sitelogos.Logos(tmp_path / "logos", homes={name: site.url + "/" for name in HOMES})
    assert read(logos) == ["wigle", "wdgwars"]
    assert [path for path, _ in site.requests] == ["/", "/m.json", "/big.png"] * 2
    assert logos.picture("wigle").size == (96, 96) and logos.picture("wigle").getpixel((48, 48))[2] > 200


def test_the_modules_that_reach_the_internet_are_loaded_only_when_a_logo_is_read():
    import subprocess
    import sys
    code = ("import sys, quartermaster.sitelogos as s\n"
            "assert 'urllib.request' not in sys.modules and 'html' not in sys.modules, sorted(sys.modules)\n"
            "s.icon_links('<link rel=icon href=/a.png>', 'https://a.example/')\n"
            "assert 'urllib.request' not in sys.modules\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=sitelogos.SHIPPED.parents[2])
    assert done.returncode == 0, done.stderr
