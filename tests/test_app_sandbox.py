"""A launcher sandbox hides root's account. A missing cap record must still read as missing."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quartermaster import __main__ as entry
from quartermaster.system import cap_preference_state, cap_profile_client as client, cap_runtime_state
from quartermaster.system import cap_startup, sandbox

ROOT = Path(__file__).resolve().parents[1]
RECORDS = ('/var/lib/quartermaster/cap-preference', '/run/quartermaster/cap-runtime',
           '/etc/quartermaster/scout-companion.json', '/etc/quartermaster/scout-gpio.json')
posix = pytest.mark.skipif(os.name != 'posix', reason='Linux file ownership')


@pytest.fixture(autouse=True)
def fresh_session(monkeypatch):
    monkeypatch.setattr(cap_startup, '_startup_failure', '')
    monkeypatch.delenv(client.NOTICE, raising=False)
    monkeypatch.setattr(entry.os, 'umask', lambda _: None)


@pytest.fixture
def sandboxed(monkeypatch):
    """One mapped account: the strict readers refuse every path, as they do on Linux."""
    present = set()
    refused = dict(preference_enabled=True, remembered_profile=None, startup_restore_needed=False,
                   preference_pending=True, preference_reason=cap_preference_state.REASON, blocked=True)
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: dict(refused))
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: dict(
        blocked=True, runtime_profile=None, runtime_pending=True, reason=cap_runtime_state.REASON))
    monkeypatch.setattr(sandbox, 'hidden_owner', lambda: 65534)
    monkeypatch.setattr(sandbox, 'absent', lambda name, owner, **_: owner == 65534 and name not in present)
    monkeypatch.setattr(client, 'trusted_file', lambda _: False)
    monkeypatch.setattr(client.subprocess, 'Popen', lambda *a, **k: pytest.fail('No helper from a sandbox'))
    monkeypatch.setattr(client.subprocess, 'run', lambda *a, **k: pytest.fail('No helper from a sandbox'))
    return present


@pytest.mark.parametrize('rows,uid,overflow,expected', [
    ('1000 1000 1', 1000, '65534', 65534),
    ('1000 0 1', 1000, '65534', 65534),          # A nested map still names only this account.
    ('0 0 4294967295', 1000, '65534', 0),        # No sandbox.
    ('0 1000 1', 0, '65534', 0),                 # This account only looks like root.
    ('1000 1000 2', 1000, '65534', 0),
    ('1000 1000 1\n65534 65534 1', 1000, '65534', 0),
    ('1001 1001 1', 1000, '65534', 0),
    ('1000 1000 1', 1000, '1000', 0),
    ('1000 1000 1', 1000, '0', 0),
    ('', 1000, '65534', 0), ('1000', 1000, '65534', 0), ('x y z', 1000, '65534', 0), ('1000 1000 1', 1000, '', 0),
])
def test_only_a_map_of_this_account_alone_hides_owners(tmp_path, rows, uid, overflow, expected):
    (tmp_path / 'map').write_text(rows + '\n')
    (tmp_path / 'overflow').write_text(overflow)
    assert sandbox.hidden_owner(uid_map=tmp_path / 'map', overflow=tmp_path / 'overflow', uid=uid) == expected
    assert sandbox.hidden_owner(uid_map=tmp_path / 'none', overflow=tmp_path / 'overflow', uid=uid) == 0


@posix
def test_absence_needs_an_unbroken_chain_of_protected_folders(tmp_path):
    root, owner = tmp_path / 'root', os.getuid()
    (root / 'var/lib').mkdir(parents=True)
    for folder in (root, root / 'var', root / 'var/lib'):
        folder.chmod(0o755)
    missing = lambda name='/var/lib/quartermaster/cap', who=owner: sandbox.absent(name, who, root=root)
    assert missing()
    assert not missing(who=owner + 1), 'A folder of the app account proves nothing'
    assert not sandbox.absent('/var', owner, root=tmp_path / 'no-root')
    (root / 'var/lib').chmod(0o775)
    assert not missing(), 'Someone else could have removed it'
    (root / 'var/lib').chmod(0o755)
    (root / 'var/lib/quartermaster').symlink_to(tmp_path)
    assert not missing(), 'A redirected folder proves nothing'
    (root / 'var/lib/quartermaster').unlink()
    (root / 'var/lib/quartermaster').write_text('not a folder')
    assert not missing()
    (root / 'var/lib/quartermaster').unlink()
    (root / 'var/lib/quartermaster/cap').mkdir(parents=True)
    (root / 'var/lib/quartermaster').chmod(0o755)
    assert not missing(), 'An existing record is never absent'


def test_no_record_leaves_the_header_usable(sandboxed):
    assert cap_startup.begin(cfg={}) == '' and cap_startup.header_reason() == ''
    assert cap_startup.preference() is None and cap_startup.runtime() is None and not cap_startup.owns_header()


@pytest.mark.parametrize('record', RECORDS)
def test_any_record_keeps_the_header_paused(sandboxed, record):
    sandboxed.add(record)
    assert cap_startup.begin(cfg={}) == cap_startup.UNVERIFIABLE
    assert cap_startup.header_reason() == cap_startup.UNVERIFIABLE
    assert not cap_startup.expected_pause(cap_startup.UNVERIFIABLE)


def flaky(monkeypatch, fails):
    """Owner information that cannot be read on the chosen looks. Returns the looks taken."""
    looks = []
    def look():
        looks.append(True)
        return 0 if fails(len(looks)) else 65534
    monkeypatch.setattr(sandbox, 'hidden_owner', look)
    return looks


LOOKS = [*((lambda n, k=k: n == k) for k in range(1, 9)), *((lambda n, k=k: n > k) for k in range(8))]


@pytest.mark.parametrize('cfg', [None, {}])
@pytest.mark.parametrize('record', RECORDS)
@pytest.mark.parametrize('check', ['begin', 'header_reason', 'inspect'])
def test_owner_information_lost_midway_never_skips_a_record(sandboxed, monkeypatch, record, check, cfg):
    sandboxed.add(record)
    for fails in LOOKS:
        cap_startup._startup_failure = ''
        flaky(monkeypatch, fails)
        reason = (cap_startup.begin(cfg=cfg) if check == 'begin' else cap_startup.header_reason()
                  if check == 'header_reason' else cap_startup.inspect(cfg).reason)
        assert reason


def test_each_check_looks_once(sandboxed, monkeypatch):
    for check in (lambda: cap_startup.begin(cfg={}), cap_startup.header_reason, cap_startup.owner_reason,
                  lambda: cap_startup.inspect({})):
        looks = flaky(monkeypatch, lambda n: n > 1)
        assert not any(check() or ()) and len(looks) == 1
    sandboxed.add(RECORDS[2])
    assert cap_startup.header_reason(), 'An earlier clear result is not remembered'


@pytest.fixture
def startup(monkeypatch, tmp_path):
    """The real entry point up to the app. Returns what the GPS thread and the app were given."""
    from quartermaster.logbook.gnss import GPS
    from quartermaster.modes import engine
    from quartermaster.nodes import scout_route
    from quartermaster.system import config, hardware, power, topboard
    from quartermaster.ui import app as app_module, display, keys
    def run(source):
        seen = {}
        settings = dict(top_board='standard', gps_source=source)
        monkeypatch.setattr(config, 'load', lambda: settings)
        monkeypatch.setattr(entry.signal, 'signal', lambda *_: None)
        monkeypatch.setattr(display, 'FramebufferDisplay', Mock)
        monkeypatch.setattr(keys, 'EvdevInput', Mock)
        monkeypatch.setattr(engine, 'DEFAULT_ROOT', tmp_path)
        monkeypatch.setattr(hardware, 'gps_candidates', lambda *, cardputer: [
            dict(path='/dev/ttyUSB0', kind='usb', label='USB GPS', likely=True),
            *([dict(path='/dev/ttyS0', kind='uart', label='Header', likely=True)] if cardputer else [])])
        monkeypatch.setattr(power.Rails, 'on', lambda *a, **k: pytest.fail('No header power'))
        monkeypatch.setattr(topboard.TopBoard, 'prepare', lambda self: seen.update(board=self.active))
        for name in ('prepare_gpio', 'prepare_accessories'):
            monkeypatch.setattr(scout_route, name, lambda **_: pytest.fail('No header routing'))
        def searching(gps, stopped):
            seen.update(uart=gps.allow_uart, rails=list(gps.rails.paths), ports=[p['path'] for p in gps._ports()],
                        offered=[p['path'] for p in gps.candidates()])
        monkeypatch.setattr(GPS, 'run', searching)
        def create(panel, keyboard, gps, cfg, **options):
            seen.update(reason=options.get('cap_startup_reason', ''), cap_reserved=options['cap'].reserved)
            return Mock(logs_dir=tmp_path, _update_target=None, _cap_profile_target=None, restart_for=None)
        monkeypatch.setattr(app_module, 'App', create)
        assert entry.main(['--no-splash']) == 0
        return seen
    return run


@pytest.mark.parametrize('source', ['auto', '/dev/ttyS0'])
@pytest.mark.parametrize('record', RECORDS)
def test_startup_pauses_the_header_before_gps_when_owner_information_is_lost(sandboxed, monkeypatch, startup, record, source):
    sandboxed.add(record)
    for fails in LOOKS:
        cap_startup._startup_failure = ''
        flaky(monkeypatch, fails)
        seen = startup(source)
        assert seen['reason'] and seen['uart'] is False and '/dev/ttyS0' not in seen['ports']
        assert seen['offered'] == ['/dev/ttyUSB0'], 'A USB GPS stays eligible'
        assert not seen['rails'] and seen['cap_reserved'] and not seen['board']


@pytest.mark.parametrize('source', ['auto', '/dev/ttyS0'])
def test_startup_with_no_record_offers_the_header_or_pauses_all_of_it(sandboxed, monkeypatch, startup, source):
    seen = startup(source)
    assert not seen['reason'] and seen['uart'] is not False and '/dev/ttyS0' in seen['ports']
    assert seen['rails'] and not seen['cap_reserved']
    for fails in LOOKS:
        cap_startup._startup_failure = ''
        flaky(monkeypatch, fails)
        seen = startup(source)
        paused = bool(seen['reason'])
        assert (seen['uart'] is False, '/dev/ttyS0' not in seen['ports'], not seen['rails'], seen['cap_reserved']) == (paused,) * 4


def test_a_record_written_after_the_first_check_still_pauses_startup(sandboxed, monkeypatch, startup):
    begin = cap_startup.begin
    def late(**options):
        reason = begin(**options)
        sandboxed.add(RECORDS[2])
        return reason
    monkeypatch.setattr(cap_startup, 'begin', late)
    seen = startup('/dev/ttyS0')
    assert seen['reason'] == cap_startup.UNVERIFIABLE and seen['uart'] is False and not seen['rails']


@pytest.fixture
def records(tmp_path, monkeypatch):
    """Real folders and the real absence check. `during` changes what one name looks like, by its lookup count."""
    root, hidden, rules, seen = tmp_path / 'root', os.getuid() or 65534, {}, {}
    for name in ('', 'var/lib/quartermaster', 'run/quartermaster', 'etc/quartermaster'):
        (root / name).mkdir(parents=True, exist_ok=True)
    for folder in (root, *(path for path in root.rglob('*'))):
        folder.chmod(0o755)
        if os.getuid() == 0:
            os.chown(folder, hidden, hidden)
    absent, lstat = sandbox.absent, Path.lstat
    def look(path):
        name = '/' + path.relative_to(root).as_posix() if path.is_relative_to(root) else ''
        if name in RECORDS:
            seen[name] = seen.get(name, 0) + 1
            if name in rules and rules[name][1](seen):
                if rules[name][0] == 'error':
                    raise PermissionError(13, 'refused')
                path.mkdir(exist_ok=True)
        return lstat(path)
    monkeypatch.setattr(Path, 'lstat', look)
    monkeypatch.setattr(sandbox, 'hidden_owner', lambda: hidden)
    monkeypatch.setattr(sandbox, 'absent', lambda name, owner, **_: absent(name, owner, root=root))
    monkeypatch.setattr(client, 'trusted_file', lambda _: False)
    monkeypatch.setattr(client.subprocess, 'Popen', lambda *a, **k: pytest.fail('No helper from a sandbox'))
    def during(name, kind, when):
        seen.clear()
        rules[name] = (kind, when)
    return SimpleNamespace(root=root, during=during, seen=seen)


def paused(seen):
    return (bool(seen['reason']) and seen['uart'] is False and '/dev/ttyS0' not in seen['ports'] and
            seen['offered'] == ['/dev/ttyUSB0'] and not seen['rails'] and seen['cap_reserved'] and not seen['board'])


def last_look(monkeypatch, begin):
    """Run begin() normally, then apply a change only to the startup's final look."""
    check = cap_startup.begin
    def first(**options):
        reason = check(**options)
        begin()
        return reason
    monkeypatch.setattr(cap_startup, 'begin', first)


@posix
@pytest.mark.parametrize('source', ['auto', '/dev/ttyS0'])
@pytest.mark.parametrize('kind', ['error', 'folder'])
@pytest.mark.parametrize('name', RECORDS)
@pytest.mark.parametrize('when', ['always', 'after the fourth name'])
def test_a_problem_seen_in_the_final_look_pauses_startup(records, monkeypatch, startup, name, kind, source, when):
    last = RECORDS[-1]
    change = (lambda seen: True) if when == 'always' else (lambda seen: seen.get(last, 0) >= (2 if name == last else 1))
    last_look(monkeypatch, lambda: records.during(name, kind, change))
    assert paused(startup(source))


@posix
@pytest.mark.parametrize('kind', ['error', 'folder'])
@pytest.mark.parametrize('name', RECORDS)
def test_the_reason_and_the_records_never_disagree(records, name, kind):
    for count in range(1, 6):
        (records.root / name.lstrip('/')).rmdir() if (records.root / name.lstrip('/')).is_dir() else None
        records.during(name, kind, lambda seen: seen[name] == count)
        for cfg in (None, {}):
            header = cap_startup.inspect(cfg)
            blocked = [value for value in (header.preference, header.runtime) if value is not None]
            assert header.reason or not blocked
        touched = records.seen[name] >= count
        assert touched or not header.reason


@posix
@pytest.mark.parametrize('source', ['auto', '/dev/ttyS0'])
def test_four_absent_records_leave_startup_unpaused(records, startup, source):
    seen = startup(source)
    assert not seen['reason'] and seen['uart'] is not False and '/dev/ttyS0' in seen['ports'] and seen['rails']
    assert cap_startup.inspect({}) == ('', None, None)


@posix
@pytest.mark.parametrize('name', RECORDS)
def test_a_problem_begin_saw_once_is_not_forgotten(records, startup, name):
    for count in (1, 2):
        cap_startup._startup_failure = ''
        records.during(name, 'error', lambda seen: seen[name] == count)
        assert paused(startup('/dev/ttyS0'))


@pytest.mark.parametrize('profile', ['lora', 'scout'])
def test_outside_a_sandbox_a_verified_profile_of_this_boot_stays_usable(monkeypatch, profile):
    chosen = dict(remembered_profile=profile, startup_restore_needed=False, preference_pending=False, blocked=False)
    active = dict(blocked=False, runtime_pending=False, runtime_profile=profile)
    looks = []
    monkeypatch.setattr(sandbox, 'hidden_owner', lambda: looks.append(1) or 0)
    monkeypatch.setattr(sandbox, 'absent', lambda *a, **k: pytest.fail('Only a sandbox may use this'))
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: dict(chosen))
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: dict(active))
    assert cap_startup.begin(cfg={}) == '' and looks == [1]
    looks.clear()
    assert cap_startup.inspect({}) == ('', chosen, active) and looks == [1]


def test_outside_a_sandbox_the_reason_comes_from_the_record_it_returns(monkeypatch):
    bad = dict(blocked=True, preference_pending=True, preference_reason=cap_preference_state.REASON)
    monkeypatch.setattr(sandbox, 'hidden_owner', lambda: 0)
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: None)
    for answers in ([None, bad, bad], [bad, None, None]):
        left = list(answers)
        monkeypatch.setattr(cap_preference_state, 'status', lambda **_: left.pop(0))
        header = cap_startup.inspect()
        assert bool(header.reason) == (header.preference is not None)


@pytest.mark.parametrize('bad_read', [1, 2])
def test_outside_a_sandbox_begin_keeps_a_problem_from_either_read(monkeypatch, bad_read):
    good = dict(remembered_profile='lora', startup_restore_needed=False, preference_pending=False, blocked=False)
    bad = dict(good, blocked=True, preference_pending=True, preference_reason=cap_preference_state.REASON)
    reads = []
    monkeypatch.setattr(sandbox, 'hidden_owner', lambda: 0)
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: reads.append(1) or (bad if len(reads) == bad_read else good))
    assert cap_startup.begin() == cap_preference_state.REASON


@posix
def test_a_folder_that_cannot_be_read_is_not_absence(tmp_path, monkeypatch):
    root, owner = tmp_path / 'root', os.getuid()
    for folder in (root, root / 'var', root / 'var/lib'):
        folder.mkdir()
        folder.chmod(0o755)
    missing = lambda: sandbox.absent(RECORDS[0], owner, root=root)
    assert missing()
    lstat = Path.lstat
    for stopped in (root, root / 'var', root / 'var/lib', root / 'var/lib/quartermaster'):
        def refused(path, stopped=stopped):
            if path == stopped:
                raise PermissionError(13, 'refused')
            return lstat(path)
        monkeypatch.setattr(Path, 'lstat', refused)
        assert not missing()


def test_an_ordinary_launch_keeps_the_strict_readers(monkeypatch):
    seen = []
    monkeypatch.setattr(sandbox, 'hidden_owner', lambda: 0)
    monkeypatch.setattr(sandbox, 'absent', lambda *a, **k: pytest.fail('Only a sandbox may use this'))
    monkeypatch.setattr(cap_preference_state, 'status', lambda *, root, owner: seen.append(owner))
    monkeypatch.setattr(cap_runtime_state, 'status', lambda *, root, owner: seen.append(owner))
    assert cap_startup.begin(cfg={}) == '' and cap_startup.runtime() is None
    assert set(seen) == {0}


@pytest.mark.parametrize('record', [None, RECORDS[0], RECORDS[2]])
def test_probe_offers_the_header_gps_only_without_a_record(sandboxed, monkeypatch, capsys, record):
    from quartermaster.lora import sx1262, usbstick
    from quartermaster.nodes import scout_route
    from quartermaster.system import hardware
    if record:
        sandboxed.add(record)
    asked, probed = [], []
    monkeypatch.setattr(scout_route, 'effective', lambda cfg, **_: 'auto')
    monkeypatch.setattr(hardware, 'wifi_adapters', lambda: [])
    monkeypatch.setattr(hardware, 'stalled_usb_adapters', lambda: [])
    monkeypatch.setattr(hardware, 'gps_candidates', lambda **more: asked.append(more['cardputer']) or [])
    monkeypatch.setattr(usbstick, 'find', lambda: [])
    monkeypatch.setattr(sx1262, 'Cap', lambda *a, **k: SimpleNamespace(
        start=lambda: probed.append(True), wait=lambda _: None, found=True))
    assert entry.main(['--probe']) == 0
    assert asked == [record is None] and probed == ([] if record else [True])
    assert (cap_startup.UNVERIFIABLE in capsys.readouterr().out) == bool(record)


def lora_host(app, folder, *, spi=True):
    """A header on GPIO routing, with or without the LoRa port."""
    (folder / 'mux').write_text('0')
    (folder / 'spi').touch()
    cap = getattr(app.cap, 'cap', app.cap)
    cap.mux, cap.spi = folder / 'mux', folder / ('spi' if spi else 'missing')


def page(app, drawn):
    from tests.test_ui import screen_text
    return ' '.join(screen_text(app, drawn).split())


def test_a_missing_lora_port_has_the_same_next_step_on_both_screens(tmp_path, sandboxed, drawn):
    from quartermaster.ui.lora_cap import LoraCapCheck
    from tests.test_ui import make_app
    app = make_app(tmp_path)
    lora_host(app, tmp_path, spi=False)
    assert 'Enable SPI on the host' in app.cap_profile_status()['reason']
    app.push(LoraCapCheck())
    text = page(app, drawn)
    assert 'Enable SPI on the host' in text and 'Open Switch cap' not in text
    app.shutdown()


@pytest.mark.parametrize('record', RECORDS)
def test_an_unverified_owner_never_sends_the_user_to_a_switch_that_cannot_run(tmp_path, sandboxed, drawn, record):
    from quartermaster.ui.lora_cap import LoraCapCheck
    from tests.test_ui import make_app
    sandboxed.add(record)
    app = make_app(tmp_path)
    app.push(LoraCapCheck())
    text = page(app, drawn)
    assert 'cannot be verified' in text and "check the host's cap configuration" in text and 'Open Switch cap' not in text
    assert app.cap_profile_status()['reason'] == cap_startup.UNVERIFIABLE
    app.shutdown()


@pytest.mark.parametrize('spi', [True, False])
def test_outside_a_sandbox_the_installed_app_explanation_and_switch_directions_stay(tmp_path, monkeypatch, drawn, spi):
    from quartermaster.ui.lora_cap import LoraCapCheck
    from tests.test_ui import make_app
    monkeypatch.setattr(sandbox, 'hidden_owner', lambda: 0)
    monkeypatch.setattr(cap_preference_state, 'status', lambda **_: None)
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: None)
    app = make_app(tmp_path)
    lora_host(app, tmp_path, spi=spi)
    assert 'needs the installed Cardputer app' in app.cap_profile_status()['reason']
    assert app.cap_profile_request('lora') is False and 'needs the installed Cardputer app' in app.toast_text
    app.push(LoraCapCheck())
    assert ('Open Switch cap to check runtime support' in page(app, drawn)) is not spi
    app.shutdown()


def test_app_opens_at_home_and_switching_explains_itself(tmp_path, sandboxed, drawn):
    from quartermaster.ui.cap_switch import CapSwitch
    from tests.test_ui import make_app, press, screen_text
    for _ in range(2):  # A reopened app reads the same state again.
        app = make_app(tmp_path)
        assert not isinstance(app.screen, CapSwitch) and not app._cap_startup_reason
        assert getattr(app.gps, 'allow_uart', True) is not False and not app.companion_top_reserved
        lora_host(app, tmp_path)
        app.push(CapSwitch('lora'))
        assert 'needs no switch here' in ' '.join(screen_text(app, drawn).split())
        press(app, 'ENTER')
        assert 'needs no switch here' in app.toast_text
        assert app.cap_profile_request('lora') is False and app.running
        assert getattr(app, '_cap_profile_target', None) is None
        app.shutdown()


def test_app_with_a_record_opens_on_the_reason_and_keeps_the_uart_off(tmp_path, sandboxed, drawn):
    from quartermaster.ui.cap_switch import CapSwitch
    from tests.test_ui import make_app, screen_text
    sandboxed.add(cap_preference_state.DIRECTORY)
    app = make_app(tmp_path)
    assert isinstance(app.screen, CapSwitch) and app.gps.allow_uart is False and app.companion_top_reserved
    assert 'cannot be verified' in ' '.join(screen_text(app, drawn).split())
    assert app.cap_profile_status()['reason'] == cap_startup.UNVERIFIABLE
    assert app.cap_profile_request('lora') is False
    app.shutdown()


@posix
def test_real_user_namespace():
    """The kernel's own view, with no fakes: the sandbox's map, as an ordinary user."""
    if os.getuid() == 0 or not shutil.which('unshare'):
        pytest.skip('Needs an ordinary account and unshare')
    enter = ['unshare', '--user', '--map-current-user']
    if subprocess.run([*enter, 'true'], capture_output=True).returncode:
        pytest.skip('This system does not allow user namespaces')
    if any(os.path.lexists(name) for name in RECORDS):
        pytest.skip('This system has a cap record')
    code = ('import json, os\n'
            'from quartermaster.system import cap_preference_state as p, cap_profile_client as c, cap_startup as s\n'
            'print(json.dumps([os.lstat("/").st_uid, p.status()["blocked"], s.begin(cfg={}), s.header_reason(),\n'
            '                  s.owns_header(), c.trusted_file("/etc/passwd")]))\n')
    run = subprocess.run([*enter, sys.executable, '-B', '-c', code], cwd=ROOT, capture_output=True, text=True,
                         env=dict(os.environ, PYTHONPATH=os.pathsep.join(path for path in sys.path if path)))
    assert run.returncode == 0, run.stderr
    owner, strict_blocked, begin, reason, owned, trusted = json.loads(run.stdout)
    assert owner != 0 and strict_blocked, 'The premise: root is hidden and the strict reader refuses'
    assert begin == reason == '' and not owned
    assert not trusted, 'Privileged code stays untrusted here, so no helper can run'
