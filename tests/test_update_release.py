import hashlib
import io
import json
from types import SimpleNamespace
import urllib.request

import pytest

from quartermaster.online import update_release as release


def metadata(platform='cardputer', target='1.5.18', payload=b'debian-package'):
    package, tag, name = release.identity(platform, target)
    return dict(tag_name=tag, draft=False, prerelease=False, published_at='2026-12-31T12:00:00Z',
                assets=[dict(name=name, state='uploaded', size=len(payload),
                    digest='sha256:' + hashlib.sha256(payload).hexdigest(),
                    browser_download_url='https://github.com/' + release.REPOSITORY + '/releases/download/' + tag + '/' + name)])


@pytest.mark.parametrize('platform,package', [('cardputer', 'quartermaster'), ('pi', 'quartermaster-pi')])
def test_stable_metadata_binds_platform_version_filename_url_and_digest(platform, package):
    offer = release.parse(metadata(platform), platform, '1.5.18')
    assert offer['package'] == package and offer['version'] == '1.5.18'
    assert offer['filename'] == package + '_1.5.18_all.deb'


@pytest.mark.parametrize('field,value', [('draft', True), ('prerelease', True), ('draft', None),
                                        ('prerelease', None), ('published_at', ''), ('tag_name', 'v1.5.18~rc1')])
def test_preview_or_incomplete_release_is_not_installable(field, value):
    data = metadata()
    data[field] = value
    with pytest.raises(release.ReleaseError):
        release.parse(data, 'cardputer', '1.5.18')


@pytest.mark.parametrize('field,value', [('digest', None), ('digest', ''), ('digest', 'sha256:' + 'z' * 64),
    ('browser_download_url', 'https://example.com/package.deb'), ('size', True), ('size', 0),
    ('size', release.MAX_PACKAGE + 1), ('state', 'new'), ('name', 'quartermaster-pi_1.5.18_all.deb')])
def test_missing_digest_wrong_platform_or_changed_asset_refuses(field, value):
    data = metadata()
    data['assets'][0][field] = value
    with pytest.raises(release.ReleaseError):
        release.parse(data, 'cardputer', '1.5.18')


def test_duplicate_asset_and_untrusted_versions_refuse():
    data = metadata()
    data['assets'] *= 2
    with pytest.raises(release.ReleaseError):
        release.parse(data, 'cardputer', '1.5.18')
    for target in ('1.5.18~rc1', 'v1.5.18', '../1.5.18', '1.5.18;id', '01.5.18', '1.5', '1.5.18\n'):
        assert not release.version(target)


@pytest.mark.parametrize('url', ['http://github.com/a', 'https://github.com.evil.test/a',
    'https://github.com@evil.test/a', 'https://user@github.com/a', 'https://github.com:444/a',
    'file:///tmp/package', 'https://github.com/a#fragment', 'https://github.com/a\n'])
def test_redirects_never_leave_fixed_https_hosts(url):
    with pytest.raises(release.ReleaseError):
        release.Redirects().redirect_request(urllib.request.Request('https://github.com/a'), None,
            302, 'Found', {}, url)


class Response(io.BytesIO):
    status = 200

    def __init__(self, payload, *, url='https://release-assets.githubusercontent.com/a', length=None):
        super().__init__(payload)
        self.url = url
        self.headers = {} if length is None else {'Content-Length': str(length)}

    def geturl(self):
        return self.url


def opener(payload, **kwargs):
    return SimpleNamespace(open=lambda request, timeout: Response(payload, **kwargs))


def test_download_checks_bytes_size_and_authoritative_digest():
    payload = b'debian-package'
    offer = release.parse(metadata(payload=payload), 'cardputer', '1.5.18')
    output = io.BytesIO()
    release.download(offer, output, opener=opener(payload, length=len(payload)))
    assert output.getvalue() == payload
    with pytest.raises(release.ReleaseError, match='SHA256'):
        release.download(offer, io.BytesIO(), opener=opener(b'wrong-package!'))
    with pytest.raises(release.ReleaseError, match='size'):
        release.download(offer, io.BytesIO(), opener=opener(payload + b'changed'))


def test_transfer_bounds_size_elapsed_time_and_final_url():
    with pytest.raises(release.ReleaseError, match='large'):
        release.transfer('https://github.com/a', io.BytesIO(), maximum=3, seconds=10, opener=opener(b'four'))
    times = iter((0, 11))
    with pytest.raises(release.ReleaseError, match='timed out'):
        release.transfer('https://github.com/a', io.BytesIO(), maximum=20, seconds=10,
                         opener=opener(b'x'), clock=lambda: next(times))
    with pytest.raises(release.ReleaseError, match='HTTPS'):
        release.transfer('https://github.com/a', io.BytesIO(), maximum=20, seconds=10,
                         opener=opener(b'x', url='http://github.com/a'))


def test_fetch_uses_fixed_release_tag_endpoint():
    asked = []
    def open_request(request, timeout):
        asked.append((request.full_url, timeout))
        return Response(json.dumps(metadata('pi')).encode(), url=request.full_url)
    assert release.fetch('pi', '1.5.18', opener=SimpleNamespace(open=open_request))['platform'] == 'pi'
    assert asked == [(release.API + 'pi-v1.5.18', release.SOCKET_TIMEOUT)]


def test_existing_release_checks_ignore_explicit_prerelease_flags():
    from quartermaster.online import updates_check
    assert updates_check.github_version({'tag_name': 'v9.0.0', 'prerelease': True}) is None
    data = dict(metadata('pi', '9.0.0'), prerelease=True)
    state, found, _ = updates_check.check_pi('1.5.17', opener=lambda *_: json.dumps([data]).encode())
    assert state == updates_check.UNKNOWN and found is None
