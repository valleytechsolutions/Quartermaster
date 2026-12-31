"""Prepare an already verified Scout or LoRa host profile without rebooting.

Only the exact two configurations retained by a completed Companion migration
are eligible. Its firmware backups, approval, receipt and reservation overlay
stay untouched. The legacy selection path observes the running kernel. An atomic
configuration exchange is preceded by a durable intent receipt, so an interrupted
selection can be inspected and resumed without guessing which bytes were written.
The separate --activate action owns only the runtime SPI0.1 child on a reviewed
Scout-based boot, retaining the display and all saved boot/application settings.
"""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid

if __package__:
    from . import cap_profile_plan as planner
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools import cap_profile_plan as planner

migration, setup, trial = planner.migration, planner.setup, planner.trial
TOOL = "quartermaster-cap-profile-switch-v1"
TARGETS = ("scout", "lora")
KEYS = {"schema", "tool", "transaction", "state", "from_profile", "target_profile",
        "selected_boot", "migration_receipt_sha256", "migration_transaction",
        "firmware_source", "original_sha256", "candidate_sha256", "overlay_sha256",
        "config_mode", "overlay_mode"}


@dataclass(frozen=True)
class Paths(migration.Paths):
    @property
    def selector(self):
        return self.at("/var/lib/quartermaster/cap-profile-switch")

    @property
    def settings(self):
        return self.at("/home/pi/.config/quartermaster/config.json")


@dataclass(frozen=True)
class LockPaths(Paths):
    @property
    def state(self):
        return self.selector


def _host(paths):
    # Deliberately do not call trial.check_host(): it includes the app idle
    # requirement, whereas --status is also useful while the app is running.
    setup.require(paths.at("/proc/device-tree/model").read_bytes().rstrip(b"\0") == trial.EXPECTED_MODEL,
                  "This selector supports only the reviewed CardputerZero CM0 image")
    setup.require(paths.at("/proc/sys/kernel/osrelease").read_text().strip() == trial.EXPECTED_KERNEL,
                  "Kernel is outside the reviewed Scout/LoRa profiles")
    setup.require(paths.at("/sys/class/leds/ext_usb_gpio_fun/brightness").read_text().strip() == "0",
                  "Header USB routing is enabled; use its existing setting before preparing a cap profile")
    setup.require(not list(paths.at("/dev").glob("ttyRFU*")), "Retire the legacy FLOW2 UART first")
    setup.require(not any("rpi" in row and "fw" in row and "uart" in row
                          for row in paths.at("/proc/modules").read_text().splitlines()),
                  "Legacy FLOW2 UART is still loaded")
    setup.require(not setup.lexists(paths.marker), "Retire legacy FLOW2 through its existing owner first")
    setup.require(not migration.tryboot_active(paths), "A trial boot is active; finish its existing workflow first")
    for name in ("tryboot.txt", "autoboot.txt", "dt-blob.bin"):
        setup.require(not setup.lexists(paths.boot / name), "Existing boot input needs its owner's review: " + name)
    for directory in (paths.boot, paths.boot / "overlays"):
        setup.secure(paths, directory, directory=True)
    setup.require(setup.sha(setup.read(paths, paths.boot / "overlays/cardputerzero-v5-overlay.dtbo"))
                  == trial.EXPECTED_M5, "Display overlay differs from the reviewed image")
    old = setup.Paths(paths.root)
    if setup.lexists(old.state / "receipt.json"):
        receipt, original = setup.load_receipt(old)
        setup.require(receipt["state"] in setup.TERMINAL, "Legacy FLOW2 setup is active or incomplete")
        trial.validate_config(original)
    # An explicitly installed approval has its own owner. Do not silently revoke
    # it or leave it advertising a Scout reservation on a LoRa boot.
    setup.require(planner._approval(paths) is None,
                  "An explicit Companion approval must be retired through its existing owner before cap selection")


def _settings(paths):
    """Read the fixed app preference file without writing or exposing its data."""
    path = paths.settings
    setup.require(path.is_absolute(), "Settings path must be absolute")
    cursor = paths.root
    for part in path.relative_to(paths.root).parts:
        cursor = cursor / part
        setup.require(not cursor.is_symlink(), "Settings path contains a symbolic link")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        setup.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 1024 * 1024,
                      "Settings file has an unsupported type or size")
        raw = stream.read(1024 * 1024 + 1)
        after = path.stat()
    setup.require((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) ==
                  (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns),
                  "Settings changed during the check; check again")
    cfg = json.loads(raw, object_pairs_hook=trial.unique_object)
    setup.require(type(cfg) is dict, "Settings are not a JSON object")
    setup.require(cfg.get("top_board", "standard") == "standard", "Select Standard in Top board first")
    setup.require(cfg.get("top_connector_mode", "auto") == "auto",
                  "An explicit saved connector mode requires a separate settings review; this action preserves that choice")
    current_boot = migration.boot_id(paths)
    for key in ("top_connector_after_boot", "top_connector_uart_after_boot"):
        requested_boot = cfg.get(key, "")
        setup.require(not requested_boot or migration._uuid(requested_boot),
                      "The saved connector request has an invalid boot identity; review its settings")
        setup.require(requested_boot != current_boot,
                      "A saved connector change is pending; finish its existing workflow first")
    setup.require(cfg.get("top_port", "gps") != "node", "C5 Serial owns the header UART; turn it off through its setting first")
    setup.require(not cfg.get("top_usb", False), "The saved header USB option is enabled; turn it off through its setting first")
    setup.require(cfg.get("top_module", "none") in ("none", ""), "Another saved top module owns the connector")
    return raw


def _receipt(paths, migration_receipt, migration_raw):
    path = paths.selector / "receipt.json"
    if not setup.lexists(path):
        if setup.lexists(paths.selector):
            setup.secure(paths, paths.selector, directory=True, mode=0o700)
            entries = list(paths.selector.iterdir())
            setup.require(not entries or (len(entries) == 1 and entries[0].name == "lock" and
                          setup.read(paths, entries[0], mode=0o600) == (setup.TOOL + "\n").encode()),
                          "Unrecorded cap selector files need review; no files were changed")
        return None
    setup.secure(paths, paths.selector, directory=True, mode=0o700)
    raw = setup.read(paths, path, mode=0o600)
    value = json.loads(raw, object_pairs_hook=trial.unique_object)
    setup.require(type(value) is dict and set(value) == KEYS and type(value["schema"]) is int
                  and value["schema"] == 1 and value["tool"] == TOOL, "Cap selector receipt is unrecognized")
    setup.require(type(value["transaction"]) is str and re.fullmatch(r"[0-9a-f]{32}", value["transaction"]),
                  "Cap selector transaction is invalid")
    setup.require(value["state"] in ("selecting", "prepared") and
                  value["from_profile"] in TARGETS and value["target_profile"] in TARGETS and
                  migration._uuid(value["selected_boot"]), "Cap selector state is invalid")
    setup.require(value["migration_receipt_sha256"] == setup.sha(migration_raw) and
                  value["migration_transaction"] == migration_receipt["transaction"],
                  "Original migration ownership changed; no profile was selected")
    for key in ("firmware_source", "original_sha256", "candidate_sha256", "overlay_sha256", "config_mode", "overlay_mode"):
        setup.require(type(value[key]) is type(migration_receipt[key]) and value[key] == migration_receipt[key],
                      "Cap selector no longer matches the retained migration: " + key)
    return value


def _inspect(paths, folder):
    _host(paths)
    boot = migration.boot_id(paths)
    setup._source(paths, folder)
    setup.require(setup.lexists(paths.state / "receipt.json"),
                  "No verified Companion host preparation was found; initial setup needs its separate reviewed workflow")
    receipt, original = migration.load(paths)
    raw = setup.read(paths, paths.state / "receipt.json", mode=0o600)
    setup.require(receipt["state"] == "verified", "Companion migration is incomplete or rolled back")
    setup.require(setup.sha(setup.read(paths, paths.overlay, mode=receipt["overlay_mode"])) == receipt["overlay_sha256"],
                  "Retained Scout reservation overlay changed")
    selector = _receipt(paths, receipt, raw)
    config = setup.read(paths, paths.config, mode=receipt["config_mode"])
    profiles = {"scout": original + migration.SUFFIX, "lora": original}
    current = next((name for name, data in profiles.items() if data == config), None)
    setup.require(current is not None, "Boot configuration has foreign changes; no files were changed")
    if selector is None:
        setup.require(current == "scout", "An unowned LoRa configuration cannot be adopted as a verified switch")
        migration._complete(paths, receipt, original, persistent=True)
    elif selector["state"] == "prepared":
        setup.require(current == selector["target_profile"], "Prepared configuration changed outside the cap selector")
    else:
        setup.require(current in (selector["from_profile"], selector["target_profile"]),
                      "Interrupted selection has an unknown boot configuration")
    live = planner._live(paths)
    settings = _settings(paths)
    setup.require(migration.boot_id(paths) == boot, "Boot identity changed during inspection")
    return dict(receipt=receipt, migration_raw=raw, selector=selector, config=config,
                profiles=profiles, current=current, live=live, boot=boot, settings=settings)


def _base():
    return dict(schema=1, tool=TOOL, active_profile="unknown", prepared_profile=None,
                pending=False, ready=False, reason="", code="profile_unverified", blocked=True, can_prepare=False,
                targets=list(TARGETS), busy=False, busy_reason="", transaction_pending=False,
                settings_changed=False, reboot_requested=False, hardware_verified=False,
                firmware_changed=False, gpio_changed=False,
                preference_enabled=False, remembered_profile=None, startup_restore_needed=False,
                preference_pending=False, preference_blocked=False, preference_reason='', can_remember=False,
                runtime_supported=False, can_activate=False, runtime_profile=None,
                runtime_reason="Runtime switching needs a verified Scout-based boot.", runtime_pending=False)


def status(paths, folder):
    value = _base()
    try:
        observed = _inspect(paths, folder)
        interrupted = bool(observed["selector"] and observed["selector"]["state"] == "selecting")
        pending = observed["live"] != observed["current"]
        value.update(active_profile=observed["live"], prepared_profile=observed["current"],
                     pending=pending, ready=not pending and not interrupted, blocked=False,
                     can_prepare=True, transaction_pending=interrupted)
        from tools import cap_runtime
        value.update(cap_runtime.describe(paths, folder, observed))
        value['can_remember'] = value['can_activate']
        if value['runtime_pending']:
            value['ready'] = False
            value['can_prepare'] = False
        if interrupted:
            # The intent can differ from the actual prepared boot bytes when
            # an exchange was interrupted. Expose both without guessing.
            value["intended_profile"] = observed["selector"]["target_profile"]
            value["code"] = "preparation_interrupted"
            value["reason"] = "An earlier preparation was interrupted. Select the intended cap again to finish or cancel it safely."
        elif pending:
            value["code"] = "boot_pending"
            value["reason"] = "Prepared for the next normal boot; the running host profile is unchanged. No reboot was requested."
        else:
            value["code"] = "host_ready"
            value["reason"] = "The running host profile matches the prepared profile. Check the fitted cap separately."
        try:
            planner._active_users(paths)
        except (setup.SetupError, OSError) as exc:
            value.update(busy=True, busy_reason=str(exc))
        # The inspection must still describe one immutable snapshot.
        again = _inspect(paths, folder)
        setup.require(again == observed, "Host profile changed during inspection; check again")
        from tools import cap_preference
        value.update(cap_preference.describe(paths, observed))
        if value.get('preference_enabled'):
            value['can_prepare'] = False
            value['pending'] = bool(value['startup_restore_needed'] or value['preference_pending'])
            value['ready'] = not value['pending'] and not value.get('preference_blocked', False)
            value['reason'] = value['preference_reason']
            value['code'] = 'preference_pending' if value['pending'] else 'remembered_cap_ready'
    except (setup.SetupError, OSError, ValueError, TypeError, KeyError) as exc:
        value.update(blocked=True, can_prepare=False, can_activate=False, can_remember=False,
                     ready=False, code="profile_blocked", reason=str(exc))
        from quartermaster.system import cap_runtime_state
        if setup.lexists(paths.at(cap_runtime_state.DIRECTORY + '/receipt.json')):
            value.update(runtime_pending=True, runtime_reason=str(exc), can_activate=False)
    return value


def _write_receipt(paths, value):
    path, data = paths.selector / "receipt.json", setup.encoded(value)
    if setup.lexists(path):
        setup.replace_exact(paths, path, setup.read(paths, path, mode=0o600), data, 0o600)
    else:
        setup.publish(paths, path, data, 0o600)


def select(paths, folder, target, *, _locks_held=False, _preference_owned=False):
    """Prepare exact boot bytes. Interrupted intents remain resumable; no reboot."""
    setup.require(target in TARGETS, "Select Scout or LoRa explicitly")
    from tools import cap_preference
    if not _preference_owned:
        cap_preference.require_legacy_allowed(paths)
    initial = _inspect(paths, folder)
    from tools import cap_runtime
    runtime_owner = cap_runtime.receipt(paths)
    setup.require(runtime_owner is None or runtime_owner['phase'] == 'active',
                  'Finish the runtime cap handover before changing the next-boot profile')
    planner._active_users(paths)
    if initial["selector"] is None and initial["current"] == target and not _preference_owned:
        value = status(paths, folder)
        value["selected_profile"] = target
        return value
    # All existing migration mutations already share this first lock. The
    # selector's receipt additionally blocks those owners from changing profiles.
    with (nullcontext() if _locks_held else setup.locked(setup.Paths(paths.root))), \
            (nullcontext() if _locks_held else setup.locked(LockPaths(paths.root))):
        if not _preference_owned:
            cap_preference.require_legacy_allowed(paths)
        observed = _inspect(paths, folder)
        setup.require(observed == initial, "Host profile changed before preparation; check again")
        planner._active_users(paths)
        receipt = observed["selector"]
        if receipt is not None and receipt["state"] == "selecting":
            receipt = dict(receipt, state="prepared", from_profile=observed["current"],
                           target_profile=observed["current"])
            _write_receipt(paths, receipt)
        if receipt is None:
            owner = observed["receipt"]
            receipt = {key: owner[key] for key in ("firmware_source", "original_sha256", "candidate_sha256",
                       "overlay_sha256", "config_mode", "overlay_mode")}
            receipt.update(schema=1, tool=TOOL, transaction=uuid.uuid4().hex, state="prepared",
                           from_profile="scout", target_profile="scout", selected_boot=observed["boot"],
                           migration_receipt_sha256=setup.sha(observed["migration_raw"]),
                           migration_transaction=owner["transaction"])
            _write_receipt(paths, receipt)
        if observed["current"] != target:
            intent = dict(receipt, state="selecting", from_profile=observed["current"],
                          target_profile=target, selected_boot=observed["boot"])
            _write_receipt(paths, intent)
            before = _inspect(paths, folder)
            setup.require(before["config"] == observed["config"] and before["settings"] == observed["settings"]
                          and before["migration_raw"] == observed["migration_raw"] and before["boot"] == observed["boot"],
                          "Host inputs changed before configuration exchange; preparation remains resumable")
            planner._active_users(paths)
            setup.replace_exact(paths, paths.config, observed["config"], observed["profiles"][target],
                                observed["receipt"]["config_mode"])
            after = _inspect(paths, folder)
            setup.require(after["current"] == target and after["settings"] == observed["settings"]
                          and after["migration_raw"] == observed["migration_raw"] and after["boot"] == observed["boot"],
                          "Host inputs changed after configuration exchange; inspect the pending preparation")
            _write_receipt(paths, dict(intent, state="prepared"))
    value = status(paths, folder)
    value["selected_profile"] = target
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--status", action="store_true", help="Read-only host and ownership check")
    actions.add_argument("--select", choices=TARGETS, help="Prepare one retained profile; never reboot")
    actions.add_argument("--activate", choices=TARGETS, help="Activate a runtime host profile; leave boot files unchanged")
    actions.add_argument("--remember", choices=TARGETS, help="Use and remember a cap with the reversible startup baseline")
    actions.add_argument("--restore", action="store_true", help="Restore the protected remembered cap for this boot")
    args = parser.parse_args(argv)
    try:
        trial.require_root()
        paths, folder = Paths(), Path(__file__).resolve().parent / "scout_gpio_trial"
        if args.remember or args.restore:
            from tools import cap_preference
            value = (cap_preference.remember(paths, folder, args.remember) if args.remember else
                     cap_preference.restore(paths, folder))
        elif args.activate:
            from tools import cap_runtime
            value = cap_runtime.activate(paths, folder, args.activate)
        else:
            value = select(paths, folder, args.select) if args.select else status(paths, folder)
    except (setup.SetupError, OSError, ValueError, TypeError, KeyError) as exc:
        value = _base()
        value["code"] = ("remembered_cap_blocked" if args.remember or args.restore else
                         "activation_blocked" if args.activate else "selection_blocked" if args.select else "profile_blocked")
        value["reason"] = str(exc)
        if args.activate or args.remember or args.restore:
            value['runtime_reason'] = str(exc)
            value['runtime_pending'] = setup.lexists(Paths().at('/run/quartermaster/cap-runtime/receipt.json'))
            value['gpio_changed'] = None
    if args.select or args.activate or args.remember:
        value["requested_profile"] = args.select or args.activate or args.remember
    print(json.dumps(value, indent=2, sort_keys=True))
    return int(value["blocked"])


if __name__ == "__main__":
    raise SystemExit(main())
