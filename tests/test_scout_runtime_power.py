"""Confirmed Scout startup owns power independently of USB GPS; fake sysfs only."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import threading
import time

import pytest

from quartermaster.logbook.gnss import GPS
from quartermaster.nodes import scout_companion as companion, scout_companion_transport as transport
from quartermaster.system import cap_runtime_state, cap_startup, hardware
from quartermaster.system.power import Rails
from tests.fakes import Clock
from tests.test_scout_companion import Port
from tests.test_scout_companion_transport import fixture_root


@pytest.fixture
def scout_power(tmp_path, monkeypatch):
    root = fixture_root(tmp_path / 'host')
    top = root / 'sys/class/leds/ext_5v_out/brightness'
    top.write_text('0')
    grove = root / 'sys/class/leds/grove_5v_out/brightness'
    grove.parent.mkdir(parents=True)
    grove.write_text('0')
    monkeypatch.setattr(transport, 'os', SimpleNamespace(name='posix'))
    monkeypatch.setattr(cap_startup, 'header_reason', lambda **_: '')
    state = dict(runtime_profile='scout', runtime_pending=False, blocked=False)
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: state)
    monkeypatch.setattr(hardware, '_held', {})
    monkeypatch.setattr(hardware, '_marks', {})
    return SimpleNamespace(root=root, top=top, grove=grove, state=state,
                           rails=Rails([top, grove], keep=lambda _: False),
                           profile=companion.CompanionProfile(accepted=True))


def claim(rig):
    return companion.runtime_power_claim(rig.rails, rig.profile, cardputer=True, root=rig.root)


def test_confirmed_scout_starts_only_top_power_without_opening_gpio(scout_power, monkeypatch):
    rig = scout_power
    monkeypatch.setattr(transport, 'open_port', lambda **_: pytest.fail('Power preparation must not open GPIO'))
    original_mux = (rig.root / 'sys/class/leds/ext_usb_gpio_fun/brightness').read_bytes()
    token = claim(rig)
    assert token is not None and rig.top.read_text() == '1' and rig.grove.read_text() == '0'
    assert rig.rails.switched_on_at(rig.top) is not None
    assert (rig.root / 'sys/class/leds/ext_usb_gpio_fun/brightness').read_bytes() == original_mux
    assert not hardware._held
    rig.rails.restore(token)
    assert rig.top.read_text() == '0' and not rig.rails._users


@pytest.mark.parametrize('state', [None, {},
    dict(runtime_profile='scout', blocked=True, runtime_pending=False),
    dict(runtime_profile='scout', blocked=False, runtime_pending=True),
    dict(runtime_profile='lora', blocked=False, runtime_pending=False)])
def test_no_current_verified_scout_never_powers_or_probes(scout_power, monkeypatch, state):
    rig = scout_power
    monkeypatch.setattr(cap_runtime_state, 'status', lambda **_: state)
    monkeypatch.setattr(transport, 'preflight', lambda **_: pytest.fail('No confirmed Scout'))
    assert claim(rig) is None
    assert rig.top.read_text() == rig.grove.read_text() == '0'
    assert not rig.rails._users


@pytest.mark.parametrize('case', ['other-platform', 'missing-profile', 'unapproved-profile', 'missing-rails', 'paused'])
def test_profile_and_startup_pause_are_power_free(scout_power, monkeypatch, case):
    rig = scout_power
    cardputer, profile, rails = True, rig.profile, rig.rails
    if case == 'other-platform':
        cardputer = False
    elif case == 'missing-profile':
        profile = None
    elif case == 'unapproved-profile':
        profile = replace(profile, accepted=False)
    elif case == 'missing-rails':
        rails = None
    else:
        monkeypatch.setattr(cap_startup, 'header_reason', lambda **_: 'Confirm the fitted cap')
    monkeypatch.setattr(transport, 'preflight', lambda **_: pytest.fail('No permitted startup power'))
    assert companion.runtime_power_claim(rails, profile, cardputer=cardputer, root=rig.root) is None
    assert rig.top.read_text() == rig.grove.read_text() == '0'


@pytest.mark.parametrize('change', ['mux-on', 'bad-driver', 'spi-owned', 'unknown-trigger'])
def test_structural_conflicts_never_enable_power(scout_power, change):
    rig = scout_power
    if change == 'mux-on':
        (rig.root / 'sys/class/leds/ext_usb_gpio_fun/brightness').write_text('1')
    elif change == 'bad-driver':
        (rig.root / 'sys/class/leds/ext_5v_out/device/driver').unlink()
    elif change == 'spi-owned':
        (rig.root / 'sys/bus/spi/devices/spi0.1').mkdir(parents=True)
    else:
        (rig.top.parent / 'trigger').write_text('[timer] none')
    with pytest.raises(OSError) as error:
        claim(rig)
    assert str(error.value) in companion._PUBLIC_ERRORS
    assert rig.top.read_text() == rig.grove.read_text() == '0'
    assert not rig.rails._users


def test_excluded_rail_cannot_be_enabled_by_startup(scout_power):
    rig = scout_power
    rig.rails = Rails([rig.grove], keep=lambda _: False)
    with pytest.raises(OSError, match='Scout power is unavailable'):
        claim(rig)
    assert rig.top.read_text() == rig.grove.read_text() == '0'


@pytest.mark.parametrize('level', ['1', '255'])
def test_externally_powered_header_is_retained_without_writes(scout_power, monkeypatch, level):
    rig = scout_power
    rig.top.write_text(level)
    monkeypatch.setattr(Path, 'write_text', lambda *a, **k: pytest.fail('Externally ON power stays untouched'))
    token = claim(rig)
    assert token is not None
    rig.rails.restore(token)
    rig.rails.restore_all()
    assert rig.top.read_text() == level


@pytest.mark.parametrize('partial_write', [False, True])
def test_strict_failed_write_restores_only_its_known_off_original(scout_power, monkeypatch, partial_write):
    rig = scout_power
    real_write, writes = Path.write_text, []
    def write(path, value, *args, **kwargs):
        if path == rig.top:
            writes.append(value)
            if value == '1':
                if partial_write:
                    real_write(path, value, *args, **kwargs)
                raise PermissionError('private sysfs details')
        return real_write(path, value, *args, **kwargs)
    monkeypatch.setattr(Path, 'write_text', write)
    with pytest.raises(OSError, match='^Scout power is unavailable; no GPIO connection opened$'):
        claim(rig)
    assert writes == ['1', '0']
    assert rig.top.read_text() == rig.grove.read_text() == '0'
    assert not rig.rails._users and not rig.rails._original


def test_failed_power_readback_releases_only_the_new_claim(scout_power, monkeypatch):
    rig = scout_power
    real_read = Path.read_text
    def read(path, *args, **kwargs):
        result = real_read(path, *args, **kwargs)
        return '0' if path == rig.top and result == '1' else result
    monkeypatch.setattr(Path, 'read_text', read)
    with pytest.raises(OSError, match='Scout power is unavailable'):
        claim(rig)
    assert real_read(rig.top) == '0' and not rig.rails._users


def test_usb_gps_and_connection_retries_cannot_release_app_scout_power(scout_power, monkeypatch):
    rig = scout_power
    token = claim(rig)
    gps = GPS('/dev/ttyUSB0', rails=rig.rails)
    assert rig.rails.on('gps')
    gps.unpower()
    assert rig.top.read_text() == '1' and rig.grove.read_text() == '0'
    monkeypatch.setattr(hardware, 'TOP_PORT_POWER', rig.top)
    for fail in (True, False):
        clock = Clock()
        raw = Port(clock)
        if fail:
            raw.refuse = 'STOP'
        connector = companion.CompanionConnector(cardputer=True, enabled=True, profile=rig.profile,
            rails=rig.rails, monotonic=clock, port_factory=lambda **_: raw)
        if fail:
            with pytest.raises(ValueError):
                connector.open()
        else:
            connection = connector.open()
            connection.close()
        assert rig.top.read_text() == '1' and rig.rails._users[rig.top] == {token}
        assert not hardware._held
    rig.rails.restore(token)
    assert rig.top.read_text() == '0'


def test_gps_owner_survives_app_claim_release(scout_power):
    rig = scout_power
    assert rig.rails.on('gps', [rig.top])
    token = claim(rig)
    rig.rails.restore(token)
    assert rig.top.read_text() == '1' and rig.rails._users[rig.top] == {'gps'}
    rig.rails.restore('gps')
    assert rig.top.read_text() == '0'


def test_existing_boot_settle_uses_the_new_scout_power_timestamp(scout_power, monkeypatch):
    from quartermaster.ui.app import App
    rig = scout_power
    token = claim(rig)
    monkeypatch.setattr(hardware, 'TOP_PORT_POWER', rig.top)
    app = SimpleNamespace(cfg={}, gps=GPS('/dev/ttyUSB0', rails=rig.rails),
        SCOUT_BOOT_POWER_WAIT=.2, SCOUT_BOOT_POWER_POLL=.002, SCOUT_BOOT_POWER_SETTLE=.02)
    assert App._wait_scout_boot_power(app, rig.rails, threading.Event(), lambda: False)
    assert time.monotonic() >= rig.rails.switched_on_at(rig.top) + .02
    rig.rails.restore(token)


def test_availability_check_never_acquires_power(scout_power):
    rig = scout_power
    connector = companion.CompanionConnector(cardputer=True, enabled=True, profile=rig.profile, rails=rig.rails)
    assert connector.available()
    assert rig.top.read_text() == rig.grove.read_text() == '0'
    assert not rig.rails._users


@pytest.mark.parametrize('cancel', [False, True])
def test_manual_connect_observes_power_settle_and_cancellation(scout_power, monkeypatch, cancel):
    from quartermaster.nodes.scout_managed import ConnectionCancelled
    rig = scout_power
    token = claim(rig)
    monkeypatch.setattr(hardware, 'TOP_PORT_POWER', rig.top)
    now = [10.]
    monkeypatch.setattr(rig.rails, 'switched_on_at', lambda _: 10.)
    monkeypatch.setattr(companion, 'time', SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda delay: now.__setitem__(0, now[0] + delay)))
    clock = Clock()
    raw, opened = Port(clock), []
    def factory(**_):
        opened.append(now[0])
        return raw
    connector = companion.CompanionConnector(cardputer=True, enabled=True, profile=rig.profile,
        rails=rig.rails, monotonic=clock, port_factory=factory,
        cancelled=lambda: cancel and now[0] > 10.)
    if cancel:
        with pytest.raises(ConnectionCancelled):
            connector.open()
        assert not opened and now[0] <= 10.05
    else:
        connection = connector.open()
        assert opened == [10. + companion.POWER_SETTLE_SECONDS]
        connection.close()
    assert rig.top.read_text() == '1' and rig.rails._users[rig.top] == {token}
    assert not hardware._held
    rig.rails.restore(token)
