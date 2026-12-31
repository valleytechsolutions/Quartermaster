"""Software support facts are bounded, off-screen, and never hardware actions."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest

from quartermaster.system import diagnostics, wifi_software as software
from quartermaster.ui.wifi_availability import software_rows


def sample():
    return dict(os={'id': 'raspbian', 'version': '13'}, iw={'version': '6.9'},
                packages={'quartermaster-pi': '1.5.17~rc5', 'firmware-mediatek': '20260221-1',
                          'wireless-regdb': '2026.02.04-1'},
                installed_helpers={'quartermaster': {'protocol': 1, 'sha256': 'a' * 64}})


@pytest.mark.parametrize('package', ['quartermaster', 'quartermaster-pi'])
def test_fixed_read_queries_and_shared_helper_in_both_packages(tmp_path, package):
    (tmp_path / 'etc').mkdir()
    (tmp_path / 'etc/os-release').write_text('ID=raspbian\nVERSION_ID="13"\nPRETTY_NAME="private host"\n')
    raw = b'VERSION = 1\nraise RuntimeError("metadata must not execute")\n'
    helper = tmp_path / 'usr/lib/quartermaster/radiod.py'
    helper.parent.mkdir(parents=True)
    helper.write_bytes(raw)
    calls = []

    def runner(command, **options):
        calls.append(command)
        assert not options.get('shell') and options['timeout'] == software.QUERY_TIMEOUT
        assert options['stdin'] == software.subprocess.DEVNULL and options['stderr'] == software.subprocess.DEVNULL
        assert options['env'] == {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'}
        if command == ['iw', '--version']:
            return SimpleNamespace(returncode=0, stdout=b'iw version 6.9\n')
        assert command == ['dpkg-query', '-W', '-f=${binary:Package}\t${Version}\t${db:Status-Status}\n', *software.PACKAGES]
        return SimpleNamespace(returncode=1, stdout=(package + '\t1.5.17~rc6\tinstalled\niw:armhf\t6.9-1\tinstalled\n').encode())

    value = software.read(root=tmp_path, runner=runner)
    assert len(calls) == 2 and value['state'] == 'known'
    assert value['os'] == {'id': 'raspbian', 'version': '13'}
    assert value['packages'] == {package: '1.5.17~rc6', 'iw': '6.9-1'}
    assert set(value['installed_helpers']) == {'quartermaster'}
    assert value['installed_helpers']['quartermaster']['sha256'] == hashlib.sha256(raw).hexdigest()
    assert ('Radio helper', 'protocol 1 / ' + hashlib.sha256(raw).hexdigest()[:12]) in software_rows(value)
    assert 'private' not in json.dumps(value)


def test_unshipped_platform_specific_helper_path_is_not_reported(tmp_path):
    helper = tmp_path / 'usr/lib/quartermaster-pi/radiod.py'
    helper.parent.mkdir(parents=True)
    helper.write_bytes(b'VERSION = 1\n')
    runner = lambda *a, **k: SimpleNamespace(returncode=2, stdout=b'')
    assert software.read(root=tmp_path, runner=runner) == software.unknown()
    value = software.checked({'installed_helpers': {'quartermaster-pi': {'protocol': 1, 'sha256': 'a' * 64}}})
    assert value == software.unknown()
    assert ('Radio helper', 'Unknown') in software_rows(value)


@pytest.mark.parametrize('failure', ['timeout', 'missing', 'oversized', 'unexpected', 'nonzero'])
def test_unavailable_metadata_is_unknown_not_missing_dependency(tmp_path, failure):
    def runner(command, **_):
        if failure == 'timeout':
            raise software.subprocess.TimeoutExpired(command, 2)
        if failure == 'missing':
            raise FileNotFoundError('private path')
        raw = b'x' * (software.MAX_OUTPUT + 1) if failure == 'oversized' else b'private diagnostic output\n'
        return SimpleNamespace(returncode=2 if failure == 'nonzero' else 0, stdout=raw)
    assert software.read(root=tmp_path, runner=runner) == software.unknown()


def test_export_is_allowlisted_bounded_and_does_not_change_inputs(monkeypatch):
    value = sample()
    value.update(raw='private', command=['arbitrary'])
    value['os'].update(hostname='private', path='/private')
    value['packages']['private-package'] = '1.0'
    value['packages']['iw'] = 'x' * 1000
    value['installed_helpers']['arbitrary'] = {'protocol': 1, 'sha256': 'b' * 64}
    value['installed_helpers']['quartermaster']['path'] = '/private'
    cfg, radios = {'deep_scan': 'debug', 'country': 'US', 'gps_source': '/private'}, []
    before = deepcopy((cfg, radios, value))
    monkeypatch.setattr(software, 'read', lambda: pytest.fail('Export only consumes supplied cached facts'))
    found = diagnostics.collect(cfg, radios, wifi_software=value)
    assert found['wifi_software'] == software.checked(sample())
    assert 'private' not in json.dumps(found) and 'arbitrary' not in json.dumps(found)
    assert (cfg, radios, value) == before
    assert 'wifi_software' not in diagnostics.collect(cfg, radios)


def test_large_files_and_invalid_helper_protocol_do_not_execute_or_qualify(tmp_path):
    (tmp_path / 'etc').mkdir()
    (tmp_path / 'etc/os-release').write_bytes(b'x' * (software.MAX_OUTPUT + 1))
    helper = tmp_path / 'usr/lib/quartermaster/radiod.py'
    helper.parent.mkdir(parents=True)
    helper.write_bytes(b'VERSION = 1\nVERSION = 2\n')
    runner = lambda *a, **k: SimpleNamespace(returncode=2, stdout=b'')
    assert software.read(root=tmp_path, runner=runner) == software.unknown()
    helper.write_bytes(b'x' * (software.MAX_HELPER + 1))
    assert software.read(root=tmp_path, runner=runner) == software.unknown()


def test_cache_is_lazy_single_worker_and_failed_refresh_drops_stale_success():
    now, jobs, calls = [0.0], [], []

    class Thread:
        def __init__(self, target, **_):
            self.target = target
        def start(self):
            jobs.append(self.target)

    def read():
        calls.append(1)
        if len(calls) > 1:
            raise OSError('private failure')
        return sample()

    cache = software.SoftwareCache(reader=read, clock=lambda: now[0], thread_factory=Thread)
    assert not jobs and not calls
    for _ in range(10):
        assert cache.snapshot() == software.unknown()
    assert len(jobs) == 1 and not calls
    jobs.pop()()
    value = cache.snapshot()
    assert value['state'] == 'known' and len(calls) == 1
    value['packages'].clear()
    assert cache.snapshot()['packages']
    now[0] = software.CACHE_SECONDS
    assert cache.snapshot() == software.unknown() and len(jobs) == 1
    jobs.pop()()
    assert cache.snapshot() == software.unknown() and len(calls) == 2 and not jobs


def test_software_rows_distinguish_installed_files_from_loaded_radio_state():
    rows = software_rows(sample())
    assert ('Operating system', 'raspbian 13') in rows
    assert ('MediaTek firmware', '20260221-1') in rows
    assert ('Regulatory database', '2026.02.04-1') in rows
    assert ('Radio helper', 'protocol 1 / aaaaaaaaaaaa') in rows
    assert not any(label in ('Cardputer helper', 'Pi helper') for label, *_ in rows)
    assert any('do not prove loaded firmware' in row[1] for row in rows)
    assert software_rows(None) == []


@pytest.mark.parametrize('profile,size', [('cardputer', (320, 170)), ('st7735-128', (128, 128)),
                                         ('st7789-240', (240, 240))])
def test_diagnostics_ui_uses_cached_inventory_without_mutating_settings(tmp_path, monkeypatch, profile, size):
    from quartermaster.system import config
    from quartermaster.ui.screens.performance import Diagnostics
    from tests.test_ui import Display, make_app
    for key, value in (('profile', profile), ('width', size[0]), ('height', size[1])):
        monkeypatch.setattr(Display, key, value, raising=False)
    app = make_app(tmp_path, deep_scan=True, deep_scan_adapter='saved-monitor-adapter')
    config.save(app.cfg, tmp_path / 'config.json')
    saved = (tmp_path / 'config.json').read_bytes()
    before = deepcopy(app.cfg)
    monkeypatch.setattr(software, 'snapshot', lambda: sample())
    monkeypatch.setattr(software, 'read', lambda: pytest.fail('UI must not perform software queries'))
    app.push(Diagnostics())
    assert ('Operating system', 'raspbian 13') in app.screen.rows(app)
    for offset in range(0, 90, 5):
        app.screen.top = offset
        assert app.compose().size == size
    assert app.cfg == before
    assert (tmp_path / 'config.json').read_bytes() == saved
    app.shutdown()
