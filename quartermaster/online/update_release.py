"""Fixed public release metadata and bounded HTTPS downloads for app updates."""
import hashlib
import json
import re
import time
import urllib.parse
import urllib.request

REPOSITORY = 'valleytechsolutions/Quartermaster'
API = 'https://api.github.com/repos/' + REPOSITORY + '/releases/tags/'
HOSTS = frozenset(('api.github.com', 'github.com', 'release-assets.githubusercontent.com'))
PLATFORMS = {'cardputer': ('quartermaster', 'v'), 'pi': ('quartermaster-pi', 'pi-v')}
MAX_METADATA = 4 << 20
MAX_PACKAGE = 256 << 20
SOCKET_TIMEOUT = 10
METADATA_SECONDS = 25
DOWNLOAD_SECONDS = 180
VERSION = re.compile(r'(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}')


class ReleaseError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise ReleaseError(reason)


def version(value):
    return isinstance(value, str) and len(value) <= 32 and VERSION.fullmatch(value) is not None


def identity(platform, target):
    require(platform in PLATFORMS and version(target), 'Unsupported update platform or version.')
    package, prefix = PLATFORMS[platform]
    tag = prefix + target
    filename = package + '_' + target + '_all.deb'
    return package, tag, filename


def safe_url(url):
    try:
        parsed = urllib.parse.urlsplit(url)
        valid = (parsed.scheme == 'https' and parsed.hostname in HOSTS and parsed.port in (None, 443)
                 and parsed.username is None and parsed.password is None and not parsed.fragment
                 and not any(ord(c) < 33 or ord(c) == 127 for c in url))
    except (TypeError, ValueError):
        valid = False
    require(valid, 'Update download left the approved HTTPS hosts.')
    return url


class Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 4
    max_repeats = 1

    def redirect_request(self, request, fp, code, message, headers, newurl):
        return super().redirect_request(request, fp, code, message, headers, safe_url(newurl))


def transfer(url, sink, *, maximum, seconds, expected_size=None, opener=None, clock=time.monotonic):
    """Bound bytes and elapsed reads; the caller also bounds the worker lifetime."""
    safe_url(url)
    started, total = clock(), 0
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), Redirects())
    request = urllib.request.Request(url, headers={'User-Agent': 'Quartermaster-updater',
        'Accept': 'application/vnd.github+json' if url.startswith(API) else 'application/octet-stream',
        'X-GitHub-Api-Version': '2022-11-28'})
    with opener.open(request, timeout=SOCKET_TIMEOUT) as response:
        safe_url(response.geturl())
        require(response.status == 200, 'The release server did not return the requested file.')
        length = response.headers.get('Content-Length')
        if length is not None:
            require(length.isdecimal() and int(length) <= maximum, 'The release file is too large.')
            require(expected_size is None or int(length) == expected_size, 'Release file size changed.')
        while True:
            require(clock() - started <= seconds, 'The update download timed out.')
            chunk = response.read(min(65536, maximum + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            require(total <= maximum, 'The release file is too large.')
            sink.write(chunk)
        require(clock() - started <= seconds, 'The update download timed out.')
    require(expected_size is None or total == expected_size, 'Release file size changed.')
    return total


def fetch(platform, target, *, opener=None):
    import io
    _, tag, _ = identity(platform, target)
    output = io.BytesIO()
    transfer(API + tag, output, maximum=MAX_METADATA, seconds=METADATA_SECONDS, opener=opener)
    return parse(json.loads(output.getvalue()), platform, target)


def parse(value, platform, target):
    package, tag, filename = identity(platform, target)
    require(type(value) is dict and value.get('tag_name') == tag and value.get('draft') is False
            and value.get('prerelease') is False and isinstance(value.get('published_at'), str)
            and bool(value['published_at']), 'Only a published stable release can be installed.')
    assets = value.get('assets')
    matches = [a for a in assets if type(a) is dict and a.get('name') == filename] if type(assets) is list else []
    require(len(matches) == 1, 'This stable release has no matching platform package.')
    asset = matches[0]
    digest = asset.get('digest')
    require(isinstance(digest, str) and re.fullmatch(r'sha256:[0-9a-f]{64}', digest),
            'This release has no verified SHA256 digest. Use a release with a published digest.')
    size = asset.get('size')
    require(type(size) is int and 0 < size <= MAX_PACKAGE and asset.get('state') == 'uploaded',
            'The platform package is not ready for download.')
    expected_url = 'https://github.com/' + REPOSITORY + '/releases/download/' + tag + '/' + filename
    require(asset.get('browser_download_url') == expected_url, 'The release package URL is not authoritative.')
    return dict(platform=platform, version=target, package=package, filename=filename,
                url=expected_url, sha256=digest[7:], size=size)


def download(offer, output, *, opener=None):
    transfer(offer['url'], output, maximum=MAX_PACKAGE, seconds=DOWNLOAD_SECONDS,
             expected_size=offer['size'], opener=opener)
    output.flush()
    output.seek(0)
    digest = hashlib.sha256()
    while chunk := output.read(65536):
        digest.update(chunk)
    require(digest.hexdigest() == offer['sha256'], 'The downloaded package failed SHA256 verification.')
