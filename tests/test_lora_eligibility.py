"""A saved LoRa preference never grants ownership of another cap's header pins."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from quartermaster.lora import mesh, radios, sx1262
from quartermaster.ui.screens.wardrive import Wardrive as DriveScreen
from tests.fakes import FIX, FakeCap, FakeRadio, Gps
from tests.test_core import NOW
from tests.test_lora import drive, wait_for
from tests.test_lora_usb import MESHSTICK


def native(tmp_path, **changes):
    cap = FakeCap()
    cap.cardputer, cap.reserved, cap.usb_selected = True, False, False
    cap.spi, cap.mux = tmp_path / "spidev", tmp_path / "mux"
    cap.spi.touch()
    cap.mux.write_text("0")
    for name, value in changes.items():
        setattr(cap, name, value)
    return cap


@pytest.mark.parametrize("source", ["auto", "cap"])
@pytest.mark.parametrize("mode", [True, "auto"])
def test_scout_reserved_cap_never_starts_wardrive_listener_or_changes_settings(tmp_path, source, mode):
    cap = native(tmp_path, reserved=True)
    cap.radio = lambda: pytest.fail("Scout-owned header was opened")
    wrapped = radios.Lora(cap, find=lambda: [])
    wrapped.source = source
    wardrive = drive(tmp_path, wrapped, lora=mode)
    before, fix = deepcopy(wardrive.cfg), wardrive.gps.snapshot()
    wardrive.start()
    try:
        wardrive._follow_mesh()
        assert wardrive.mesh is None and wardrive.status()["lora"] is None
        assert not wrapped.found and cap.looked_again == 0
        assert wardrive.cfg == before and wardrive.gps.snapshot() == fix
    finally:
        wardrive.stop()


@pytest.mark.parametrize("source", ["auto", "usb"])
def test_scout_reserved_cap_uses_usb_lora_without_waiting_for_native_state(tmp_path, source):
    cap = native(tmp_path, reserved=True, state=sx1262.CHECKING)
    cap.radio = lambda: pytest.fail("Scout-owned header was opened")
    receiver = FakeRadio()
    wrapped = radios.Lora(cap, find=lambda: [MESHSTICK], radio_class=lambda _: receiver)
    wrapped.source = source
    wrapped.start()
    wrapped.wait(1)
    assert wrapped.can_listen() and wrapped.found and wrapped.kind == "stick"
    wardrive = drive(tmp_path, wrapped, lora=True)
    wardrive.start()
    try:
        wait_for(lambda: wardrive.mesh.state == mesh.LISTENING)
        assert wardrive.mesh.status()["opened"] and receiver.opened
        assert cap.looked_again == 0
    finally:
        wardrive.stop()


def test_explicit_cap_does_not_fall_back_to_usb_on_scout_profile(tmp_path):
    cap = native(tmp_path, reserved=True)
    cap.radio = lambda: pytest.fail("Scout-owned header was opened")
    wrapped = radios.Lora(cap, find=lambda: [MESHSTICK],
                         radio_class=lambda _: pytest.fail("Explicit cap selection opened USB"))
    wrapped.source = "cap"
    assert not wrapped.can_listen() and not wrapped.found
    with pytest.raises(sx1262.RadioError, match=sx1262.ABSENT):
        wrapped.radio()


@pytest.mark.parametrize("source", ["auto", "cap"])
def test_reserved_native_factory_refuses_immediately_without_a_usb_receiver(tmp_path, source):
    cap = native(tmp_path, reserved=True)
    cap.radio = lambda: pytest.fail("Reserved native factory was called")
    wrapped = radios.Lora(cap, find=lambda: [])
    wrapped.source = source
    with pytest.raises(sx1262.RadioError, match=sx1262.ABSENT):
        wrapped.radio()


@pytest.mark.parametrize("usb_only", [False, True])
def test_usb_missing_receiver_keeps_its_existing_absent_radio_contract(tmp_path, usb_only):
    cap = native(tmp_path, cardputer=not usb_only, reserved=True)
    cap.radio = lambda: pytest.fail("USB receiver absence called the native factory")
    wrapped = radios.Lora(cap, find=lambda: [], usb_supported=usb_only)
    wrapped.source = "auto" if usb_only else "usb"
    absent = wrapped.radio()
    with pytest.raises(sx1262.RadioError, match=sx1262.ABSENT):
        absent.open()


@pytest.mark.parametrize("blocked", ["missing_spi", "usb_selected", "active_mux", "unknown_mux"])
def test_native_readiness_check_does_not_open_probe_or_change_controls(tmp_path, blocked):
    cap = native(tmp_path)
    if blocked == "missing_spi":
        cap.spi.unlink()
    elif blocked == "usb_selected":
        cap.usb_selected = True
    elif blocked == "active_mux":
        cap.mux.write_text("255")
    else:
        cap.mux.write_text("unknown")
    before = cap.mux.read_bytes()
    cap.radio = lambda: pytest.fail("Blocked native cap was opened")
    wrapped = radios.Lora(cap, find=lambda: [])
    assert not wrapped.can_listen() and not wrapped.found
    assert not wrapped.look_again() and cap.looked_again == 0
    assert cap.mux.read_bytes() == before


@pytest.mark.parametrize("state", [sx1262.FOUND, sx1262.ABSENT, sx1262.DENIED, sx1262.BUSY_ELSEWHERE])
def test_eligible_native_cap_keeps_forced_on_start_and_retry(tmp_path, state):
    cap = native(tmp_path, state=state)
    wrapped = radios.Lora(cap, find=lambda: [])
    assert wrapped.can_listen()
    wardrive = drive(tmp_path, wrapped, lora=True)
    assert wardrive._mesh_wanted()
    wardrive.start()
    try:
        wait_for(lambda: wardrive.mesh.state == mesh.LISTENING)
        assert cap.the_radio.opened
    finally:
        wardrive.stop()


def test_forced_on_notices_later_usb_without_probing_scout_header(tmp_path):
    cap = native(tmp_path, reserved=True)
    cap.radio = lambda: pytest.fail("Scout-owned header was opened")
    sticks, clock = [], [0.0]
    receiver = FakeRadio()
    wrapped = radios.Lora(cap, find=lambda: list(sticks), radio_class=lambda _: receiver,
                         clock=lambda: clock[0])
    wardrive = drive(tmp_path, wrapped, lora=True)
    wardrive.start()
    try:
        assert wardrive.mesh is None
        sticks.append(MESHSTICK)
        clock[0] += radios.SCAN_SECONDS
        wardrive._follow_mesh()
        wait_for(lambda: wardrive.mesh.state == mesh.LISTENING)
        assert cap.looked_again == 0
    finally:
        wardrive.stop()


def test_established_usb_recovery_never_falls_back_to_scout_pins(tmp_path, monkeypatch):
    monkeypatch.setattr(mesh, "REPLUG_SECONDS", 0.01)
    monkeypatch.setattr(mesh, "ALIVE_SECONDS", 0.0)
    cap = native(tmp_path, reserved=True)
    cap.radio = lambda: pytest.fail("Recovery opened Scout-owned header")
    sticks, receivers = [MESHSTICK], []

    def receiver(_):
        radio = FakeRadio()
        receivers.append(radio)
        return radio

    wrapped = radios.Lora(cap, find=lambda: list(sticks), radio_class=receiver)
    listener = mesh.Listener(tmp_path, Gps(FIX), wrapped.radio, sx1262.plan("US"), clock=lambda: NOW)
    listener.presence = lambda present: setattr(wrapped, "state", sx1262.FOUND if present else sx1262.ABSENT)
    listener.start(NOW)
    try:
        wait_for(lambda: listener.state == mesh.LISTENING)
        sticks.clear()
        receivers[-1].alive_error = sx1262.ABSENT
        wait_for(lambda: listener.state == mesh.REMOVED)
        assert listener.status()["opened"]
        wait_for(lambda: not wrapped.can_listen())
        assert listener._thread.is_alive(), "Eligibility must not stop an established recovery loop"
        sticks.append(MESHSTICK._replace(address=8))
        wait_for(lambda: listener.state == mesh.LISTENING)
        assert len(receivers) == 2 and cap.looked_again == 0
    finally:
        listener.stop()


@pytest.mark.parametrize("setup", [
    {}, {"enabled": True}, {"enabled": True, "wiring_ready": True},
])
def test_unprepared_diy_aio_cannot_start_native_listener(tmp_path, setup):
    cap = sx1262.AioCap(**setup, spi=tmp_path / "spi")
    cap.radio = lambda: pytest.fail("Unprepared AIO radio was opened")
    wrapped = radios.Lora(cap, find=lambda: [], usb_supported=True)
    assert not wrapped.can_listen()
    wrapped._find = lambda: [MESHSTICK]
    wrapped._scanned = None
    assert wrapped.can_listen(), "An unprepared AIO must still permit supported USB LoRa"


def test_first_open_failure_is_not_described_as_lost_listening(tmp_path):
    listener = mesh.Listener(tmp_path, Gps(FIX), lambda: FakeRadio(), sx1262.plan("US"))
    app = SimpleNamespace(square=False, hw=SimpleNamespace(stalled=[]), cap=SimpleNamespace(label="LoRa cap"))
    status = dict(gps=FIX, error=None, gps_weak=False, adapters=[], ble_error=None)
    listener._fail(sx1262.BUSY_ELSEWHERE)
    assert listener.status()["opened"] is False
    assert DriveScreen.warning(app, dict(status, lora=listener.status()))[0] == \
        "The LoRa cap could not start. See Hardware."
    listener._opened = True
    listener._fail(sx1262.BUSY_ELSEWHERE)
    assert DriveScreen.warning(app, dict(status, lora=listener.status()))[0] == \
        "The LoRa cap stopped listening. See Hardware."


def test_unknown_first_open_error_does_not_claim_listening_stopped(tmp_path):
    listener = mesh.Listener(tmp_path, Gps(FIX), lambda: FakeRadio(), sx1262.plan("US"))
    listener._fail("")
    assert listener.status()["detail"] == "Could not start. Trying again soon."
    listener._opened = True
    listener._fail("")
    assert listener.status()["detail"] == mesh.WORDS[mesh.FAILED]
