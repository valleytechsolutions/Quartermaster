"""Read-only Scout/LoRa boot-profile plan for the reviewed CardputerZero image.

This tool has no apply action. It validates the existing migration owner's
receipt and files, describes that owner's required operations, and never opens
GPIO, SPI or serial devices. A plan is a snapshot, not a resource lease or
confirmation of which physical cap is fitted.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

if __package__:
    from . import scout_companion_migrate as migration
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools import scout_companion_migrate as migration

from quartermaster.nodes import scout_companion_profile as profile

setup, trial = migration.setup, migration.trial
Paths = migration.Paths
TOOL = "quartermaster-cap-profile-plan-v1"
TERMINAL = {"verified", "rolled-back"}
DEVICE_PREFIXES = ("/dev/gpiomem", "/dev/gpiochip", "/dev/spidev", "/dev/ttyAMA",
                   "/dev/ttyS", "/dev/ttyRFU", "/dev/ttyUSB", "/dev/ttyACM")


def _host(paths):
    """The migration host checks, allowing its exact approval to be inspected.

    The mutation owner's host() correctly requires approval revoked first.
    A planner must instead preserve and report it, so it reuses the underlying
    checks and leaves revocation as an explicit first step in the plan.
    """
    trial.check_host(paths)
    setup.check_idle(paths)
    setup.require(not list(paths.at("/dev").glob("ttyRFU*")), "FLOW2 UART is still present")
    setup.require(not any("rpi" in row and "fw" in row and "uart" in row
                          for row in paths.at("/proc/modules").read_text().splitlines()),
                  "FLOW2 UART module is still loaded")
    setup.require(not setup.lexists(paths.marker), "Retire FLOW2 with its existing setup owner first")
    for name in ("autoboot.txt", "dt-blob.bin"):
        setup.require(not setup.lexists(paths.boot / name), "Unmanaged boot input: " + name)
    for directory in (paths.boot, paths.boot / "overlays"):
        setup.secure(paths, directory, directory=True)
    setup.require(setup.sha(setup.read(paths, paths.boot / "overlays/cardputerzero-v5-overlay.dtbo"))
                  == trial.EXPECTED_M5, "CardputerZero display overlay differs from the reviewed image")
    old = setup.Paths(paths.root)
    if setup.lexists(old.state / "receipt.json"):
        receipt, original = setup.load_receipt(old)
        setup.require(receipt["state"] in setup.TERMINAL, "FLOW2 migration is active or incomplete")
        trial.validate_config(original)


def _active_users(paths):
    """Observe existing owners without opening any device or creating locks."""
    setup.check_idle(paths)
    for process in paths.at("/proc").iterdir():
        if not process.name.isdecimal() or int(process.name) == os.getpid():
            continue
        try:
            args = (process / "cmdline").read_bytes().split(b"\0")
            setup.require(not any(arg.rsplit(b"/", 1)[-1] == b"sync2w-worker" for arg in args),
                          "Scout worker is active (PID " + process.name + ")")
            descriptors = list((process / "fd").iterdir())
        except (FileNotFoundError, ProcessLookupError):
            continue
        for descriptor in descriptors:
            try:
                target = os.readlink(descriptor)
            except (FileNotFoundError, ProcessLookupError):
                continue
            setup.require(not target.startswith(DEVICE_PREFIXES),
                          "GPIO, radio or GPS device is in use (PID " + process.name + ")")
        try:
            mappings = (process / "maps").read_text()
        except (FileNotFoundError, ProcessLookupError):
            continue
        setup.require(not any(prefix in mappings for prefix in ("/dev/gpiomem", "/dev/mem")),
                      "GPIO memory is mapped by a process (PID " + process.name + ")")


def _enabled(node):
    setup.require(node.is_dir(), "Required live device-tree node is missing: " + node.name)
    path = node / "status"
    return not path.exists() or path.read_bytes().rstrip(b"\0") in (b"ok", b"okay")


def _live(paths):
    """Read structural kernel ownership only; no claim about fitted hardware."""
    dt = paths.at("/proc/device-tree")
    pin_bytes = (dt / "soc/gpio@7e200000/spi0_cs_pins/brcm,pins").read_bytes()
    setup.require(pin_bytes and len(pin_bytes) % 4 == 0, "Unknown live SPI chip-select map")
    pins = tuple(int.from_bytes(pin_bytes[n:n + 4], "big") for n in range(0, len(pin_bytes), 4))
    spi = dt / "soc/spi@7e204000"
    setup.require(_enabled(spi), "Primary display SPI controller is not enabled")
    display = spi / "st7789v@0"
    setup.require(_enabled(display) and (display / "reg").read_bytes() == bytes(4)
                  and b"cardputerzero,st7789v_lcd" in (display / "compatible").read_bytes().split(b"\0"),
                  "Expected display on SPI0 CS0 is not verified")
    secondary, forwarder = spi / "spidev@1", dt / "gpio-spi-cs"
    has_device = paths.at("/dev/spidev0.1").exists()
    has_binding = paths.at("/sys/bus/spi/devices/spi0.1").exists()
    if pins == (8,) and not _enabled(secondary) and not _enabled(forwarder):
        setup.require((secondary / "status").read_bytes() == b"disabled\0"
                      and (forwarder / "status").read_bytes() == b"disabled\0"
                      and not has_device and not has_binding, "Scout reservation has a live SPI conflict")
        return "scout"
    if pins == (8, 7) and _enabled(secondary) and _enabled(forwarder):
        setup.require(has_device and has_binding, "LoRa SPI host driver is not ready")
        return "lora"
    if pins == (8,) and _enabled(secondary) and not _enabled(forwarder):
        # This combination exists only while the runtime owner has instantiated
        # the second child. A node alone is never evidence of ownership.
        from tools import cap_runtime
        return cap_runtime.owned_live(paths)
    raise setup.SetupError("Live SPI ownership is outside the reviewed Scout/LoRa profiles")


def _approval(paths):
    marker = paths.at("/" + profile.MARKER)
    if not setup.lexists(marker):
        return None
    value = profile.read(paths.root, os.geteuid())
    setup.require(value == profile.PROFILE, "Companion approval is modified or unprotected")
    return setup.read(paths, marker)


def _step(action, owner, detail, **values):
    return dict(action=action, owner=owner, detail=detail, **values)


def _steps(target, current, live, receipt, approval):
    steps = []
    if target == "lora" and current == "scout":
        if approval is not None:
            steps.append(_step("revoke-approval", "scout_companion_setup.py",
                               "Revoke only the validated Companion approval before rollback.",
                               path="/" + profile.MARKER, before_sha256=setup.sha(approval), after_sha256=None))
        steps.extend([
            _step("restore-baseline", "scout_companion_migrate.py",
                  "Use the existing owner's rollback; retain receipt and firmware backups.",
                  path="/boot/firmware/config.txt", before_sha256=receipt["candidate_sha256"],
                  after_sha256=receipt["original_sha256"]),
            _step("remove-owned-reservation", "scout_companion_migrate.py",
                  "Rollback removes only its unchanged reservation overlay.",
                  path="/boot/firmware/overlays/" + trial.OVERLAY_NAME,
                  before_sha256=receipt["overlay_sha256"], after_sha256=None),
        ])
    if target == "lora" and (current != "lora" or live != "lora"):
        steps.extend([
            _step("power-off-and-fit-cap", "operator", "Shut down and disconnect power before exchanging caps."),
            _step("normal-boot", "operator", "Boot the restored baseline; the running device tree cannot change in place."),
            _step("verify-lora-host", "cap-profile-check", "Verify display, controls, audio and SPI0.1 before an idle LoRa check."),
        ])
    elif target == "scout" and current == "lora":
        steps.extend([
            _step("review-firmware-and-recovery", "operator",
                  "Verify the intended Scout firmware and recovery route; archived artifacts do not prove what is on a newly fitted cap.",
                  firmware_source=receipt["firmware_source"], firmware_image_sha256=receipt["firmware_image_sha256"]),
            _step("stage-reviewed-trial", "scout_companion_migrate.py",
                  "Stage with the existing owner, which archives its rolled-back receipt and keeps the normal baseline until trials pass.",
                  overlay_sha256=receipt["overlay_sha256"], normal_config_sha256=receipt["original_sha256"],
                  trial_config_sha256=receipt["candidate_sha256"]),
            _step("accept-detached-and-seated-trials", "operator",
                  "Separate trial boots and physical display, controls, audio and seated GPS checks remain required; power off before fitting Scout."),
            _step("promote-and-verify-normal-boot", "scout_companion_migrate.py",
                  "Promote only the accepted trial, then verify a separate normal boot.",
                  before_sha256=receipt["original_sha256"], after_sha256=receipt["candidate_sha256"]),
            _step("approve-scout", "scout_companion_setup.py", "Approve only after the existing owner's live checks pass."),
        ])
    elif target == "scout" and approval is None:
        steps.append(_step("approve-scout", "scout_companion_setup.py",
                           "The owned boot profile is verified; approval still requires live prerequisites and correct firmware."))
    if steps:
        steps.append(_step("review-app-route", "operator",
                           "Check the existing Top connector selection and any change awaiting a later boot; this plan does not change saved settings, USB routing or power."))
    return steps


def _result(target):
    return {"schema": 1, "tool": TOOL, "read_only": True, "apply_supported": False,
            "target": target, "status": "blocked", "current": "unknown", "live": "unknown",
            "pending": None, "approval": "unknown", "blocked": [], "steps": [],
            "requires_reboot": False, "hardware_verified": False, "settings_changed": False}


def plan(paths, folder, *, target):
    value = _result(target)
    phase = "request"
    try:
        setup.require(target in ("lora", "scout"), "Select an explicit lora or scout target")
        phase = "host"
        _host(paths)
        initial_boot = migration.boot_id(paths)
        setup.require(not migration.tryboot_active(paths), "A trial boot is active; finish its existing owner workflow")
        phase = "source"
        setup._source(paths, folder)
        phase = "ownership"
        setup.require(setup.lexists(paths.state / "receipt.json"),
                      "No owned Companion migration receipt; independently prepared hosts require manual review")
        receipt, original = migration.load(paths)
        setup.require(receipt["firmware_source"] == profile.PROFILE["source_commit"], "Migration firmware source is outside the current profile")
        current = migration._owned(paths, receipt, original)
        value["current"] = "lora" if current == original else "scout"
        value["receipt"] = {"owner": receipt["tool"], "transaction": receipt["transaction"], "state": receipt["state"]}
        phase = "approval"
        approval = _approval(paths)
        value["approval"] = "approved" if approval is not None else "absent"
        setup.require(not (approval is not None and receipt["state"] != "verified"),
                      "Approval does not match a verified persistent Scout profile")
        phase = "migration-state"
        setup.require(receipt["state"] in TERMINAL, "Existing migration is incomplete; finish or roll it back through its owner")
        if receipt["state"] == "verified":
            migration._complete(paths, receipt, original, persistent=True)
        else:
            setup.require(current == original and not setup.lexists(paths.overlay) and not setup.lexists(paths.tryboot),
                          "Rolled-back migration files changed")
        phase = "live-profile"
        value["live"] = _live(paths)
        if value["live"] != value["current"]:
            value["pending"] = value["current"]
            setup.require(receipt["state"] == "rolled-back" and value["live"] == "scout",
                          "Running profile does not match the verified boot state")
            setup.require(target == "lora", "Boot the already restored baseline before planning Scout again")
        phase = "active-users"
        _active_users(paths)
        phase = "snapshot"
        repeated, repeated_original = migration.load(paths)
        setup.require(repeated == receipt and repeated_original == original
                      and migration._owned(paths, repeated, original) == current and _approval(paths) == approval
                      and migration.boot_id(paths) == initial_boot and _live(paths) == value["live"],
                      "Host profile changed during inspection; check again")
        value["steps"] = _steps(target, value["current"], value["live"], receipt, approval)
        value["requires_reboot"] = target != value["current"] or value["pending"] is not None
        value["status"] = "pending" if value["pending"] else "ready"
    except (setup.SetupError, OSError, ValueError) as exc:
        value["blocked"].append({"check": phase, "reason": str(exc)})
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, choices=("lora", "scout"))
    args = parser.parse_args(argv)
    try:
        trial.require_root()
    except setup.SetupError as exc:
        value = _result(args.target)
        value["blocked"].append({"check": "privileges", "reason": str(exc)})
    else:
        value = plan(Paths(), Path(__file__).resolve().parent / "scout_gpio_trial", target=args.target)
    print(json.dumps(value, indent=2, sort_keys=True))
    return int(value["status"] == "blocked")


if __name__ == "__main__":
    raise SystemExit(main())
