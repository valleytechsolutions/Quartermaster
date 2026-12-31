"""Fixed Scout connection guidance without changing firmware acceptance or I/O."""

from dataclasses import replace

import pytest

from quartermaster.nodes import esp32, scout_companion as companion
from quartermaster.nodes.scout_managed import ConnectionCancelled
from quartermaster.system import hardware
from tests.fakes import Clock
from tests.test_scout_companion import CAPS, Port


@pytest.fixture
def connection(monkeypatch):
    monkeypatch.setattr(hardware, "_held", {})
    monkeypatch.setattr(hardware, "_marks", {})
    clock = Clock()
    raw = Port(clock, caps=CAPS + "+obsclock1")
    connector = companion.CompanionConnector(
        cardputer=True, enabled=True,
        profile=companion.CompanionProfile(accepted=True, require_obsclock=True),
        monotonic=clock, port_factory=lambda **_: raw)
    yield connector, raw
    assert not hardware._held


@pytest.mark.parametrize("firmware", [
    "0.4.0", "0.4.0-rc", "0.4.0-rc3", "0.4.1-rc1", "01.4.1",
])
def test_old_or_prerelease_firmware_has_specific_fixed_guidance(connection, firmware):
    connector, raw = connection
    raw.firmware = firmware
    with pytest.raises(ValueError, match="stable Companion"):
        connector.open()
    assert connector.error == companion.FIRMWARE_MISMATCH
    assert connector.progress_snapshot()["phase"] == "failed"
    assert raw.closed and raw.identity not in connector.error
    assert raw.sent == [esp32.command(name) for name in ("STOP", "USB", "HELLO")]


@pytest.mark.parametrize("capability", [
    "wifi24", "wifi5", "compat", "noled", "espnow", "hub", "obsclock1",
])
def test_missing_required_capability_does_not_echo_or_accept_the_reply(connection, capability):
    connector, raw = connection
    raw.caps = "+".join(value for value in raw.caps.split("+") if value != capability)
    with pytest.raises(ValueError, match="required capability"):
        connector.open()
    assert connector.error == companion.CAPABILITY_MISMATCH
    assert raw.closed and raw.identity not in connector.error


@pytest.mark.parametrize("firmware", ["0.4.1", "0.4.2", "0.5.0"])
@pytest.mark.parametrize("ble", [True, False])
def test_supported_release_and_optional_ble_keep_the_existing_handshake(connection, firmware, ble):
    connector, raw = connection
    raw.firmware = firmware
    if not ble:
        raw.caps = raw.caps.replace("+ble", "")
    port = connector.open()
    try:
        hello = esp32.hello_record(port.verified_hello)
        assert connector.profile.matches(hello) and port.verify_hello(hello)
        assert connector.error == ""
        assert not port.verify_hello(dict(hello, firmware="0.9.0"))
    finally:
        port.close()


@pytest.mark.parametrize("capabilities", [CAPS + "+obsclock1+hub", CAPS + "+obsclock1+gpio-flow2"])
def test_duplicate_or_foreign_capabilities_are_still_refused(connection, capabilities):
    connector, raw = connection
    raw.caps = capabilities
    with pytest.raises(ValueError, match="capability"):
        connector.open()
    assert connector.error == companion.CONNECTION_FAILED
    assert raw.closed


@pytest.mark.parametrize("message", [
    "Top connector USB mux must already be disabled",
    "Scout power is off",
    "Top connector GPIO switch driver is not verified",
    "Top connector GPIO switch is not binary",
    "Top connector GPIO switch has an active or unknown trigger",
    "Top connector GPIO switch state is not verified",
    "FLOW2 UART still owns the Scout pins",
    "FLOW2 UART module is loaded",
    "FLOW2 UART remains enabled in device tree",
    "FLOW2 UART driver is bound",
    "Display SPI chip select still reserves BCM7",
    "Secondary SPI chip select must already be disabled",
    "Second SPI device is active",
])
def test_known_host_preflight_failure_is_visible_without_sending_commands(connection, message):
    connector, raw = connection

    def refused(**_):
        raise OSError(message)

    connector.port_factory = refused
    with pytest.raises(OSError):
        connector.open()
    assert connector.error == message
    assert connector.progress_snapshot()["phase"] == "failed"
    assert not raw.sent


@pytest.mark.parametrize("error", [
    OSError("private serial descriptor /dev/example aabbccddeeff"),
    PermissionError("private GPIO path"),
    ValueError("Top connector USB mux must already be disabled: aabbccddeeff"),
])
def test_unknown_backend_details_are_not_displayed(connection, error):
    connector, raw = connection

    def refused(**_):
        raise error

    connector.port_factory = refused
    with pytest.raises(type(error)):
        connector.open()
    assert connector.error == companion.CONNECTION_FAILED
    assert "private" not in connector.error and "aabbccddeeff" not in connector.error
    assert not raw.sent


def test_cancellation_remains_distinct_and_releases_leases(connection):
    connector, raw = connection
    connector.cancelled = lambda: True
    with pytest.raises(ConnectionCancelled):
        connector.open()
    assert connector.error == "Scout connection was cancelled"
    assert connector.progress_snapshot()["phase"] == "cancelled"
    assert not raw.sent


def test_unapproved_profile_reports_its_gate_before_open(connection):
    connector, raw = connection
    connector.profile = replace(connector.profile, accepted=False)
    with pytest.raises(ValueError, match="not approved"):
        connector.open()
    assert connector.error == "Pingequa Companion host profile is not approved"
    assert connector.progress_snapshot()["phase"] == "failed"
    assert not raw.sent
