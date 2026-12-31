"""Native LoRa power failures preserve evidence and release only their own claim."""
import errno
from pathlib import Path

import pytest

from quartermaster.lora import mesh, sx1262
from quartermaster.system.power import Rails
from tests.fakes import FIX, Gps
from tests.test_lora import Chip, US


@pytest.mark.parametrize('stage', ['read', 'write', 'readback'])
@pytest.mark.parametrize('number,expected', [(errno.EACCES, sx1262.DENIED), (errno.EPERM, sx1262.DENIED),
                                          (errno.EIO, sx1262.POWER_UNVERIFIED),
                                          (errno.ENOENT, sx1262.POWER_UNVERIFIED)])
def test_cap_power_preserves_permission_vs_other_io_failure(monkeypatch, tmp_path, stage, number, expected):
    chip = Chip(monkeypatch, tmp_path)
    read, write = Path.read_text, Path.write_text
    reads, writes, sleeps = [], [], []

    def read_value(path, *args, **kwargs):
        if path == chip.supply:
            reads.append(1)
            if stage == 'read' or (stage == 'readback' and len(reads) == 2):
                raise OSError(number, 'synthetic read failure')
        return read(path, *args, **kwargs)

    def write_value(path, value, *args, **kwargs):
        if path == chip.supply:
            writes.append(value)
            if stage == 'write' and value == '1':
                raise OSError(number, 'synthetic write failure')
        return write(path, value, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read_value)
    monkeypatch.setattr(Path, 'write_text', write_value)
    monkeypatch.setattr(sx1262.time, 'sleep', sleeps.append)
    radio = chip.radio()
    with pytest.raises(sx1262.RadioError) as failure:
        radio.open(US[0])
    assert str(failure.value) == expected
    assert read(chip.supply) == '0' and read(chip.mux) == '0'
    assert not chip.sent and not sleeps and chip.bus_closed == 0
    assert chip.released == chip.spi_closed == 1 and radio._resources is None
    assert not chip.rails._users and not chip.rails._original
    radio.close()
    assert chip.released == chip.spi_closed == 1


@pytest.mark.parametrize('value', ['', 'invalid', '-1', '1.0'])
def test_invalid_power_readback_is_not_permission_or_ready(monkeypatch, tmp_path, value):
    chip = Chip(monkeypatch, tmp_path)
    chip.supply.write_text(value)
    with pytest.raises(sx1262.RadioError, match=sx1262.POWER_UNVERIFIED):
        chip.radio().open(US[0])
    assert chip.supply.read_text() == value and not chip.sent
    assert chip.released == chip.spi_closed == 1 and chip.bus_closed == 0


@pytest.mark.parametrize('stage', ['read', 'readback'])
def test_retryable_sysfs_type_error_does_not_become_permission_denial(monkeypatch, tmp_path, stage):
    chip = Chip(monkeypatch, tmp_path)
    read = Path.read_text
    calls = []
    def unavailable(path, *args, **kwargs):
        if path == chip.supply:
            calls.append(1)
            if stage == 'read' or len(calls) == 2:
                raise TypeError('synthetic sysfs retry response')
        return read(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', unavailable)
    with pytest.raises(sx1262.RadioError, match=sx1262.POWER_UNVERIFIED):
        chip.radio().open(US[0])
    assert read(chip.supply) == '0' and not chip.sent
    assert chip.released == chip.spi_closed == 1 and chip.bus_closed == 0
    assert not chip.rails._users and not chip.rails._original


def test_successful_write_with_zero_readback_is_power_unverified_and_preserved(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    write = Path.write_text
    writes = []
    def unchanged(path, value, *args, **kwargs):
        if path == chip.supply:
            writes.append(value)
            if value == '1':
                return 1
        return write(path, value, *args, **kwargs)
    monkeypatch.setattr(Path, 'write_text', unchanged)
    cap = sx1262.Cap(chip.rails, spi=chip.spi_path, supply=chip.supply, mux=chip.mux)
    cap.look()
    assert cap.state == sx1262.POWER_UNVERIFIED and not cap.found
    assert writes == ['1', '0'] and chip.supply.read_text() == '0' and not chip.sent
    assert not chip.rails._users and not chip.rails._original
    assert sx1262.POWER_UNVERIFIED in sx1262.RETRYABLE


def test_failed_write_that_changed_state_is_restored(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    write = Path.write_text
    def uncertain(path, value, *args, **kwargs):
        result = write(path, value, *args, **kwargs)
        if path == chip.supply and value == '1':
            raise OSError(errno.EIO, 'state changed before write failure')
        return result
    monkeypatch.setattr(Path, 'write_text', uncertain)
    with pytest.raises(sx1262.RadioError, match=sx1262.POWER_UNVERIFIED):
        chip.radio().open(US[0])
    assert chip.supply.read_text() == '0' and not chip.sent
    assert not chip.rails._users and not chip.rails._original


def test_readback_failure_releases_lora_claim_but_keeps_gps_power(monkeypatch, tmp_path):
    chip = Chip(monkeypatch, tmp_path)
    assert chip.rails.on('gps')
    read = Path.read_text
    def unavailable(path, *args, **kwargs):
        if path == chip.supply:
            raise OSError(errno.EIO, 'readback unavailable')
        return read(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', unavailable)
    with pytest.raises(sx1262.RadioError, match=sx1262.POWER_UNVERIFIED):
        chip.radio().open(US[0])
    assert read(chip.supply) == '1' and chip.rails._users[chip.supply] == {'gps'}
    chip.rails.restore('gps')
    assert read(chip.supply) == '0'


@pytest.mark.parametrize('strict', [False, True])
def test_rails_default_best_effort_and_optional_strict_errors(monkeypatch, tmp_path, strict):
    path = tmp_path / 'supply'
    path.write_text('0')
    rails = Rails([path], keep=lambda _: False)
    write = Path.write_text
    failure = PermissionError(errno.EACCES, 'denied')
    def denied(one, value, *args, **kwargs):
        if one == path and value == '1':
            raise failure
        return write(one, value, *args, **kwargs)
    monkeypatch.setattr(Path, 'write_text', denied)
    try:
        if strict:
            with pytest.raises(PermissionError) as caught:
                rails.on('lora', strict=True)
            assert caught.value is failure
        else:
            assert rails.on() is False
            assert not rails._users and not rails._original
    finally:
        rails.restore('lora' if strict else 'gps')
    assert path.read_text() == '0' and not rails._users and not rails._original


def test_power_reason_reaches_listener_status_without_reboot_advice(tmp_path):
    listener = mesh.Listener(tmp_path, Gps(FIX), None, US)
    listener._fail(sx1262.POWER_UNVERIFIED)
    assert listener.status()['reason'] == sx1262.POWER_UNVERIFIED
    assert listener.status()['detail'] == sx1262.WORDS[sx1262.POWER_UNVERIFIED]
    for state in (sx1262.DENIED, sx1262.POWER_UNVERIFIED):
        assert 'restart' not in sx1262.WORDS[state].lower()
        assert 'reboot' not in sx1262.WORDS[state].lower()
