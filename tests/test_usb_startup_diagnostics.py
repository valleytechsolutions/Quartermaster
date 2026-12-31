"""Keep missing-interface evidence useful, bounded and off the scanning path."""

import json
import subprocess

import pytest

from quartermaster.system import diagnostics, hardware, performance
from tests.test_adapters import Run, item, system, why


ATTACH = "usb 1-1.2: new high-speed USB device number 9 using dwc2\n"
RESET = "usb 1-1.2: reset high-speed USB device number 9 using dwc2\n"
FAILED = "mt7921u 1-1.2:1.3: hardware init failed\n"


def test_usb_bluetooth_binding_is_scoped_to_each_physical_adapter(tmp_path):
    from tests.test_adapters import device
    device(tmp_path, "1-1.2", "0e8d:7961", interfaces=("e0", "ff"), driver="btusb")
    device(tmp_path, "1-1.3", "0e8d:7961")
    rows = {row["port"]: row for row in hardware.stalled_usb_adapters(tmp_path)}
    assert rows["1-1.2"]["usb_bluetooth_bound"] is True
    assert rows["1-1.3"]["usb_bluetooth_bound"] is False
    assert rows["1-1.2"]["bound"] == []


def test_stalled_usb_evidence_survives_export_without_a_wifi_interface(tmp_path):
    where = system(tmp_path, aliases=[("0e8d:7961", "mt7921u")],
                   firmware=["mediatek/WIFI_RAM_CODE_MT7961_1.bin"])
    runner = Run(ATTACH + "Bluetooth: hci1: command 0x0c45 tx timeout\n" + RESET + FAILED)
    source = why(item("0e8d:7961", plugged="9", usb_bluetooth_bound=True), where, runner)
    source.update(label="private device label", serial="private serial", address="private address")
    output = diagnostics.collect({}, [], stalled=[source])
    assert output["radios"] == []
    assert output["usb_startup"] == [{
        "usb_id": "0e8d:7961", "reason": hardware.USB_ERROR, "usb_bluetooth_bound": True,
        "driver_bound": False, "evidence": {
            "log_readable": True, "current_attachment": True, "wifi_init_failed": True,
            "reset_before_init_failure": True}}]
    encoded = json.dumps(output)
    assert not any(secret in encoded for secret in ("private", "hci1", "1-1.2", "dwc2", "tx timeout"))
    assert runner.calls == ["dmesg"]


@pytest.mark.parametrize("log", [
    RESET + FAILED,
    ATTACH.replace("number 9", "number 7") + RESET + FAILED,
    ATTACH + RESET + FAILED + "usb 1-1.2: USB disconnect, device number 9\n",
    ATTACH + RESET + FAILED + ATTACH.replace("number 9", "number 10"),
    RESET + FAILED + ATTACH,
])
def test_missing_or_stale_attachment_cannot_confirm_reset_failure(log, tmp_path):
    evidence = {}
    hardware.startup_trouble("1-1.2", Run(log), tmp_path, "9", evidence=evidence)
    assert evidence["reset_before_init_failure"] is False
    assert evidence["wifi_init_failed"] is False


@pytest.mark.parametrize("reset", [
    RESET.replace("1-1.2:", "1-1.20:"),
    RESET.replace("1-1.2:", "1-1.2.1:"),
    RESET.replace("1-1.2:", "1-1.3:"),
    RESET.replace("number 9", "number 7"),
    "Bluetooth: hci1: command 0x0c45 tx timeout\n",
])
def test_other_adapter_or_bluetooth_timeout_is_not_the_reset_cause(reset, tmp_path):
    evidence = {}
    hardware.startup_trouble("1-1.2", Run(ATTACH + reset + FAILED), tmp_path, "9", evidence=evidence)
    assert evidence["wifi_init_failed"] is True
    assert evidence["reset_before_init_failure"] is False


def test_reset_after_init_failure_does_not_reverse_the_sequence(tmp_path):
    evidence = {}
    hardware.startup_trouble("1-1.2", Run(ATTACH + FAILED + RESET), tmp_path, "9", evidence=evidence)
    assert evidence["wifi_init_failed"] is True
    assert evidence["reset_before_init_failure"] is False


def test_current_device_number_is_required_for_exported_attachment_evidence(tmp_path):
    for number in ("", "unknown", "9\nextra"):
        evidence = {}
        hardware.startup_trouble("1-1.2", Run(ATTACH + RESET + FAILED), tmp_path, number, evidence=evidence)
        assert evidence["current_attachment"] is False
        assert evidence["wifi_init_failed"] is False
        assert evidence["reset_before_init_failure"] is False


def test_unreadable_kernel_logs_are_unknown_and_have_no_confirmed_events(tmp_path):
    evidence = {}
    assert hardware.startup_trouble("1-1.2", Run(returncode=1), tmp_path, "9", evidence=evidence) is None
    assert not any(evidence.values())


def test_explicit_power_alarm_still_takes_priority(tmp_path):
    evidence = {}
    runner = Run(ATTACH + RESET + FAILED + "hwmon hwmon1: Undervoltage detected!\n")
    assert hardware.startup_trouble("1-1.2", runner, tmp_path, "9", evidence=evidence) == hardware.POWER
    assert evidence["reset_before_init_failure"] is True


def test_cached_export_never_probes_hardware_or_changes_radio_state(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Export must use its existing inventory snapshot")

    monkeypatch.setattr(subprocess, "run", forbidden)
    for name in ("stalled_usb_adapters", "explain", "startup_trouble", "wifi_adapters", "bluetooth_adapters"):
        monkeypatch.setattr(hardware, name, forbidden)
    cached = [{"usb_id": "0e8d:7961", "why": "firmware", "package": "private package text"}]
    assert diagnostics.collect({}, [], stalled=cached)["usb_startup"] == [
        {"usb_id": "0e8d:7961", "reason": "firmware"}]


def test_startup_export_is_bounded_and_allowlisted():
    source = {"usb_id": "0E8D:7961", "why": "stalled", "bound": ["private driver text"],
              "usb_bluetooth_bound": "not a boolean", "startup": {
                  "log_readable": 1, "current_attachment": False, "wifi_init_failed": "secret",
                  "reset_before_init_failure": None, "kernel_log": "private"}, "serial": "private"}
    rows = diagnostics.usb_startup_status([source] * (performance.MAX_RADIOS + 50))
    assert len(rows) == performance.MAX_RADIOS
    assert rows[0] == {"usb_id": "0e8d:7961", "reason": "stalled", "driver_bound": True,
                       "evidence": {"current_attachment": False}}
    assert "private" not in json.dumps(rows)
    for malformed in (None, "private", {"private": source}, iter([source])):
        assert diagnostics.usb_startup_status(malformed) == []
    invalid = [None, "private", dict(source, usb_id="private"), dict(source, why="private"),
               dict(source, why=[]), dict(source, usb_id=12)]
    assert diagnostics.usb_startup_status(invalid) == []


def test_exported_evidence_is_a_copy_of_the_inventory():
    source = {"usb_id": "0e8d:7961", "why": "USB error", "startup": {"log_readable": True}}
    rows = diagnostics.usb_startup_status([source])
    source["startup"]["log_readable"] = False
    assert rows[0]["evidence"]["log_readable"] is True
