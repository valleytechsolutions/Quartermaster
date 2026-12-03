"""The logo of each wardriving site, for the Stats screens.

Wardrift's logo ships with Quartermaster, as it does with Quartermaster Desktop. The others are read from each site
itself the way the desktop app finds them: the largest icon its home page or its web manifest names, or its favicon.
A drawing (SVG) is left out, because this screen shows pictures only. A logo that was read is kept on the device and
read again after two weeks. A picture named after the site in the shipped folder always wins, and until a site has a
picture the screens draw a lettered badge.
"""

import io
import json
import os
from pathlib import Path
import re
import threading
import time
import urllib.parse

from PIL import Image

from . import faults, uploads

HOMES = {"wigle": "https://wigle.net/", "wdgwars": "https://wdgwars.pl/", "wardrift": "https://wardrift.net/"}
SHIPPED = Path(__file__).resolve().parent / "assets" / "logos"
KINDS = (".png", ".jpg", ".webp", ".gif", ".ico")
FORMATS = ("PNG", "JPEG", "GIF", "ICO", "WEBP", "BMP")
SIDE = 96
MAX_BYTES = 2 * 1024 * 1024
MAX_PIXELS = 2048 * 2048
SMALLEST = 12
WIDEST = 3
KEEP = 14 * 86400
RETRY = 3600
TIMEOUT = 20
MOST = 8
SAFE = ("https://",)
ACCEPT = "image/webp,image/png,image/*,text/html,application/json;q=0.9,*/*;q=0.8"
LINK = re.compile(r"<link\b[^>]*>", re.I)
PICTURE = re.compile(r"<img\b[^>]*>", re.I)


def _attr(tag, name):
    from html import unescape
    m = re.search(r'(?<![\w-])%s\s*=\s*("([^"]*)"|\'([^\']*)\'|([^\s>]+))' % name, tag, re.I)
    return unescape(m.group(2) or m.group(3) or m.group(4) or "").strip() if m else ""


def _safe(links):
    return [u for u in dict.fromkeys(links) if u.startswith(SAFE)]


def _join(base, address):
    """The full address of a link on a page, or "" for one that is not an address."""
    try:
        return urllib.parse.urljoin(base, address)
    except ValueError:
        return ""


def _path(address):
    try:
        return urllib.parse.urlsplit(address)
    except ValueError:
        return urllib.parse.urlsplit("")


def _drawing(address, kind=""):
    return "svg" in kind.lower() or _path(address).path.lower().endswith(".svg")


def icon_links(html, base):
    """The icons a home page names, best first: large touch icons, then any icon, then /favicon.ico."""
    found = []
    for tag in LINK.findall(html[:200000]):
        rel = _attr(tag, "rel").lower()
        href = _join(base, _attr(tag, "href")) if _attr(tag, "href") else ""
        if not href or "icon" not in rel or "mask" in rel or _drawing(href, _attr(tag, "type")):
            continue
        size = 0
        m = re.search(r"(\d+)x\d+", _attr(tag, "sizes"))
        if m:
            size = int(m.group(1))
        found.append(((2 if "apple-touch" in rel else 1, size), href))
    links = [url for _, url in sorted(found, key=lambda f: f[0], reverse=True)]
    links.append(_join(base, "/favicon.ico"))
    return _safe(links)


def manifest_link(html, base):
    for tag in LINK.findall(html[:200000]):
        if _attr(tag, "rel").lower() == "manifest" and _attr(tag, "href"):
            return _join(base, _attr(tag, "href"))
    return ""


def manifest_icons(text, base):
    """The icons a web manifest lists, largest first: these are usually the sharpest copy of a site's logo."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return []
    found = []
    for icon in (data.get("icons") if isinstance(data, dict) and isinstance(data.get("icons"), list) else [])[:40]:
        if not isinstance(icon, dict) or not isinstance(icon.get("src"), str):
            continue
        src = _join(base, icon["src"].strip())
        if "monochrome" in str(icon.get("purpose", "")) or _drawing(src, str(icon.get("type", ""))):
            continue
        m = re.search(r"(\d+)x\d+", str(icon.get("sizes", "")))
        found.append((int(m.group(1)) if m else 0, src))
    return _safe([url for _, url in sorted(found, key=lambda f: f[0], reverse=True)])


def page_logos(html, base):
    """Pictures on the home page itself whose address says logo, from the site's own address only: the last thing
    tried, for a site that names no icon a screen can show."""
    home = _path(base).netloc
    found = []
    for tag in PICTURE.findall(html[:200000]):
        url = _join(base, _attr(tag, "src"))
        parts = _path(url)
        if parts.netloc == home and "logo" in parts.path.lower() and not _drawing(url):
            found.append(url)
    return _safe(found)[:3]


def candidates(page, root, get):
    """Where a site's logo may be, in the order Quartermaster Desktop tries them, then the pictures of the page. The
    first MOST of them are tried."""
    links = icon_links(page, root)
    manifest = manifest_link(page, root)
    if manifest and _safe([manifest]):
        try:
            listed = manifest_icons(get(manifest).decode("utf-8", "replace"), manifest)
        except Exception:
            listed = []
        links = _safe(listed[:1] + links + listed[1:])
    return _safe(links + page_logos(page, root))[:MOST]


def decode(data):
    """The bytes as a picture no larger than SIDE, or None when they are not a picture this device can show: not a
    picture at all, far too large, a dot, or a strip of words too wide to read on a small badge."""
    if not data or len(data) > MAX_BYTES:
        return None
    try:
        Image.init()
        with Image.open(io.BytesIO(data), formats=[name for name in FORMATS if name in Image.OPEN]) as source:
            short, long = sorted(source.size)
            if source.width * source.height > MAX_PIXELS or short < SMALLEST or long > WIDEST * short:
                return None
            picture = source.convert("RGBA")
    except Exception:
        return None
    picture.thumbnail((SIDE, SIDE), Image.Resampling.LANCZOS)
    return picture


def get(url):
    """One page or picture, asked as a browser (some sites turn other callers away) and following redirects (a
    favicon often moves to another address). Nothing unless it ends on a secure address with a plain answer."""
    import urllib.request
    ask = urllib.request.Request(url, headers={"User-Agent": uploads.BROWSER_AGENT, "Accept": ACCEPT})
    with urllib.request.urlopen(ask, timeout=TIMEOUT) as answer:
        if answer.status != 200 or not _safe([answer.geturl()]):
            return b""
        return answer.read(MAX_BYTES + 1)


class Logos:
    """A picture per site. picture() answers at once from what is on the device. want() reads the missing ones in
    the background and calls on_change when a new picture is ready. folder None never reads a site."""

    def __init__(self, folder=None, homes=None, get=get, clock=time.time, mono=time.monotonic, shipped=SHIPPED):
        self.folder = Path(folder) if folder else None
        self.shipped = Path(shipped) if shipped else None
        self.homes = dict(HOMES, **(homes or {}))
        self.get, self.clock, self.mono = get, clock, mono
        self.on_change = lambda: None
        self._lock = threading.Lock()
        self._pictures, self._failed = {}, {}
        self._busy = False

    def _shipped(self, service):
        for kind in KINDS if self.shipped else ():
            path = self.shipped / (service + kind)
            if path.is_file():
                return path
        return None

    def _kept(self, service):
        return self.folder / (service + ".png") if self.folder else None

    def picture(self, service):
        """The site's logo, or None while there is none."""
        with self._lock:
            if service in self._pictures:
                return self._pictures[service]
        picture = None
        for path in (self._shipped(service), self._kept(service)):
            try:
                picture = decode(path.read_bytes()) if path is not None else None
            except OSError:
                picture = None
            if picture is not None:
                break
        with self._lock:
            return self._pictures.setdefault(service, picture)

    def missing(self):
        """The sites whose logo should be read now: none shipped, none kept or the kept one old, and no failed try
        in the last hour."""
        wanted = []
        for service in self.homes if self.folder else ():
            if self._shipped(service) is not None:
                continue
            if self.mono() - self._failed.get(service, -RETRY) < RETRY:
                continue
            try:
                age = self.clock() - self._kept(service).stat().st_mtime
            except OSError:
                age = None
            if age is None or not 0 <= age < KEEP:
                wanted.append(service)
        return wanted

    def want(self):
        """Read the missing logos on one background thread. Returns the sites it reads."""
        with self._lock:
            if self._busy:
                return []
            wanted = self.missing()
            if not wanted:
                return []
            self._busy = True
        threading.Thread(target=self._run, args=(wanted,), daemon=True, name="stats-logos").start()
        return wanted

    def _run(self, wanted):
        changed = False
        try:
            for service in wanted:
                try:
                    picture = self.find(service)
                except Exception:
                    faults.note("Logo of %s" % service)
                    picture = None
                if picture is None or not self._keep(service, picture):
                    self._failed[service] = self.mono()
                    continue
                with self._lock:
                    self._pictures[service] = picture
                changed = True
        finally:
            with self._lock:
                self._busy = False
        if changed:
            self.on_change()

    def find(self, service):
        """The first picture among the places a site's logo may be, or None."""
        root = self.homes[service]
        try:
            page = self.get(root).decode("utf-8", "replace")
        except Exception:
            page = ""
        for url in candidates(page, root, self.get):
            try:
                picture = decode(self.get(url))
            except Exception:
                picture = None
            if picture is not None:
                return picture
        return None

    def _keep(self, service, picture):
        path = self._kept(service)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name("." + path.name)
            picture.save(tmp, "PNG")
            os.replace(tmp, path)
        except OSError:
            return False
        return True
