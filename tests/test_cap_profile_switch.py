"""Synthetic Linux files only: no board, reboot, GPIO, firmware or settings writes."""
from contextlib import contextmanager, redirect_stdout
import io
import json
import sys

import pytest

from tools import cap_profile_switch as switch
from tests.test_cap_profile_plan import live
from tests import test_scout_companion_migration as migration_tests
from tests.test_scout_companion_migration import (approval, boot, migration,
                                                 setup, snapshot, verified)

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux atomic file and ownership checks")
host = migration_tests.host


@pytest.fixture
def prepared(host):
    verified(host)
    live(host, "scout")
    host.switch_paths = switch.Paths(host.paths.root)
    host.put(host.switch_paths.settings, setup.encoded(dict(top_connector_mode="auto", top_board="standard",
             top_port="gps", top_usb=False, top_module="none", monitor=True, channel_priority="popular")))
    return host


def check(host):
    return switch.status(host.switch_paths, host.source)


def select(host, target):
    return switch.select(host.switch_paths, host.source, target)


def unchanged_except_selector(host, before):
    after = snapshot(host)
    assert all(after[name] == value for name, value in before.items()
               if name != "boot/firmware/config.txt" and not name.startswith("var/lib/quartermaster/cap-profile-switch/"))
    assert all(name in before or name.startswith("var/lib/quartermaster/cap-profile-switch/") for name in after)


def test_status_is_read_only_and_does_not_claim_cap_hardware(prepared, monkeypatch):
    before = snapshot(prepared)
    def forbidden(*args, **kwargs):
        raise AssertionError("read-only status called a mutation")
    for module, names in ((setup, ("locked", "publish", "replace_exact", "remove_exact")),
                          (migration, ("runtime", "read_pin_functions", "rollback", "stage", "promote"))):
        for name in names:
            monkeypatch.setattr(module, name, forbidden)
    value = check(prepared)
    assert value["active_profile"] == value["prepared_profile"] == "scout"
    assert value["ready"] and value["can_prepare"] and not value["blocked"]
    assert value["code"] == "host_ready"
    assert not value["hardware_verified"] and not value["gpio_changed"]
    assert snapshot(prepared) == before


def test_lora_prepare_is_exact_and_preserves_every_original_artifact(prepared):
    before = snapshot(prepared)
    result = select(prepared, "lora")
    assert not result["blocked"] and result["pending"]
    assert result["active_profile"] == "scout" and result["prepared_profile"] == "lora"
    assert result["code"] == "boot_pending" and not result["ready"]
    assert not result["reboot_requested"] and not result["settings_changed"] and not result["firmware_changed"]
    assert prepared.paths.config.read_bytes() == prepared.original
    assert prepared.paths.overlay.read_bytes() == prepared.overlay
    unchanged_except_selector(prepared, before)
    assert migration.load(prepared.paths)[0]["state"] == "verified"


def test_roundtrip_uses_retained_exact_scout_profile_without_new_trials(prepared):
    before = snapshot(prepared)
    select(prepared, "lora")
    boot(prepared, is_trial=False)
    live(prepared, "lora")
    assert check(prepared)["ready"]
    result = select(prepared, "scout")
    assert result["pending"] and result["active_profile"] == "lora"
    assert prepared.paths.config.read_bytes() == prepared.original + migration.SUFFIX
    boot(prepared, is_trial=False)
    live(prepared, "scout")
    result = check(prepared)
    assert result["ready"] and not result["pending"]
    after = snapshot(prepared)
    for name, value in before.items():
        if not name.startswith(("proc/", "sys/", "dev/")):
            assert after[name] == value


def test_pending_choice_can_be_cancelled_without_reboot(prepared):
    select(prepared, "lora")
    result = select(prepared, "scout")
    assert result["ready"] and not result["pending"]
    assert prepared.paths.config.read_bytes() == prepared.original + migration.SUFFIX


def test_repeated_selection_does_not_rewrite_config(prepared, monkeypatch):
    select(prepared, "lora")
    before = snapshot(prepared)
    original = setup.replace_exact
    def replace(paths, path, *args, **kwargs):
        assert path != prepared.paths.config
        return original(paths, path, *args, **kwargs)
    monkeypatch.setattr(setup, "replace_exact", replace)
    assert select(prepared, "lora")["pending"]
    assert snapshot(prepared) == before


def test_initial_noop_does_not_create_an_owner_or_lock(prepared):
    before = snapshot(prepared)
    assert select(prepared, "scout")["ready"]
    assert snapshot(prepared) == before
    assert not prepared.switch_paths.selector.exists()


def test_older_verified_firmware_receipt_is_preserved_not_reapproved(prepared):
    path = prepared.paths.state / "receipt.json"
    receipt = json.loads(path.read_text())
    receipt["firmware_source"] = "6ba6936807d00be159541f8cd64d9cb1192e6c97"
    path.write_bytes(setup.encoded(receipt))
    before = path.read_bytes()
    assert select(prepared, "lora")["pending"]
    assert select(prepared, "scout")["ready"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("phase", ["before-config", "after-config", "before-final-receipt"])
@pytest.mark.parametrize("resume", ["scout", "lora"])
def test_interrupted_transactions_can_resume_or_cancel_exactly(prepared, monkeypatch, phase, resume):
    real_replace = setup.replace_exact
    def interrupt(paths, path, expected, desired, mode, **kwargs):
        if path == prepared.paths.config and phase == "before-config":
            raise SystemExit("simulated abrupt stop")
        if path == prepared.switch_paths.selector / "receipt.json" and phase == "before-final-receipt":
            value = json.loads(desired)
            if value["state"] == "prepared" and value["target_profile"] == "lora":
                raise SystemExit("simulated abrupt stop")
        result = real_replace(paths, path, expected, desired, mode, **kwargs)
        if path == prepared.paths.config and phase == "after-config":
            raise SystemExit("simulated abrupt stop")
        return result
    with monkeypatch.context() as scoped:
        scoped.setattr(setup, "replace_exact", interrupt)
        with pytest.raises(SystemExit):
            select(prepared, "lora")
    result = check(prepared)
    assert result["transaction_pending"] and not result["ready"] and result["can_prepare"]
    assert result["code"] == "preparation_interrupted"
    assert result["intended_profile"] == "lora"
    assert result["prepared_profile"] == ("scout" if phase == "before-config" else "lora")
    assert not select(prepared, resume)["transaction_pending"]
    expected = prepared.original + (migration.SUFFIX if resume == "scout" else b"")
    assert prepared.paths.config.read_bytes() == expected


@pytest.mark.parametrize("kind", ["config", "overlay", "migration-receipt", "original", "firmware", "source", "selector"])
def test_foreign_changes_are_not_overwritten(prepared, kind):
    select(prepared, "lora")
    receipt, _ = migration.load(prepared.paths)
    path = {"config": prepared.paths.config, "overlay": prepared.paths.overlay,
            "migration-receipt": prepared.paths.state / "receipt.json",
            "original": migration._artifact(prepared.paths, receipt, "config.original"),
            "firmware": migration._artifact(prepared.paths, receipt, "firmware.image"),
            "source": prepared.source / "manifest.json", "selector": prepared.switch_paths.selector / "receipt.json"}[kind]
    path.write_bytes(b"foreign changed bytes")
    before = snapshot(prepared)
    assert check(prepared)["blocked"]
    with pytest.raises((setup.SetupError, ValueError)):
        select(prepared, "scout")
    assert snapshot(prepared) == before


@pytest.mark.parametrize("field,value", [("top_connector_mode", "usb"), ("top_connector_mode", "scout"),
    ("top_connector_mode", "gpio"), ("top_port", "node"), ("top_board", "custom"), ("top_usb", True),
    ("top_module", "other"), ("top_connector_after_boot", "pending"), ("top_connector_uart_after_boot", "pending")])
def test_explicit_conflicting_settings_are_preserved_and_explained(prepared, field, value):
    cfg = json.loads(prepared.switch_paths.settings.read_text())
    cfg[field] = value
    prepared.switch_paths.settings.write_bytes(setup.encoded(cfg))
    before = snapshot(prepared)
    result = check(prepared)
    assert result["blocked"] and result["reason"]
    with pytest.raises(setup.SetupError):
        select(prepared, "lora")
    assert snapshot(prepared) == before


@pytest.mark.parametrize("kind", ["app", "capture", "worker", "spi", "gps", "mapped"])
def test_status_reports_active_owners_but_selection_refuses(prepared, kind):
    process = prepared.paths.at("/proc/321")
    args = {"app": b"python3\0-m\0quartermaster\0", "capture": b"/usr/bin/tcpdump\0",
            "worker": b"/usr/bin/sync2w-worker\0"}.get(kind, b"unrelated\0")
    prepared.put(process / "cmdline", args)
    (process / "fd").mkdir(exist_ok=True)
    if kind in ("spi", "gps"):
        (process / "fd/3").symlink_to("/dev/spidev0.1" if kind == "spi" else "/dev/ttyACM0")
    if kind == "mapped":
        prepared.put(process / "maps", b"0000-0001 rw-s 0000 00:00 0 /dev/gpiomem\n")
    before = snapshot(prepared)
    value = check(prepared)
    assert not value["blocked"] and value["busy"] and value["busy_reason"]
    with pytest.raises(setup.SetupError):
        select(prepared, "lora")
    assert snapshot(prepared) == before


@pytest.mark.parametrize("kind", ["approval", "tryboot", "autoboot", "dtblob", "kernel", "model", "route", "unknown-live"])
def test_unreviewed_or_conflicting_host_is_blocked_without_mutation(prepared, kind):
    if kind == "approval":
        approval.approve(setup.Paths(prepared.paths.root), migration.profile.PROFILE["source_commit"])
    else:
        path, data = {
            "tryboot": (prepared.paths.tryboot, b"foreign"),
            "autoboot": (prepared.paths.boot / "autoboot.txt", b"foreign"),
            "dtblob": (prepared.paths.boot / "dt-blob.bin", b"foreign"),
            "kernel": (prepared.paths.at("/proc/sys/kernel/osrelease"), b"another kernel"),
            "model": (prepared.paths.at("/proc/device-tree/model"), b"another board"),
            "route": (prepared.paths.at("/sys/class/leds/ext_usb_gpio_fun/brightness"), b"1\n"),
            "unknown-live": (prepared.paths.at("/proc/device-tree/soc/gpio@7e200000/spi0_cs_pins/brcm,pins"), b"\0\0\0\x09"),
        }[kind]
        prepared.put(path, data)
    before = snapshot(prepared)
    assert check(prepared)["blocked"]
    with pytest.raises(setup.SetupError):
        select(prepared, "lora")
    assert snapshot(prepared) == before


def test_settings_changes_between_preflight_and_exchange_block_writes(prepared, monkeypatch):
    original = switch._write_receipt
    def changed(paths, value):
        original(paths, value)
        if value["state"] == "selecting":
            cfg = json.loads(paths.settings.read_text())
            cfg["monitor"] = False
            paths.settings.write_bytes(setup.encoded(cfg))
    monkeypatch.setattr(switch, "_write_receipt", changed)
    with pytest.raises(setup.SetupError, match="inputs changed"):
        select(prepared, "lora")
    assert prepared.paths.config.read_bytes() == prepared.original + migration.SUFFIX
    assert json.loads(prepared.switch_paths.settings.read_text())["monitor"] is False
    assert check(prepared)["transaction_pending"]


def test_selector_shares_the_existing_migration_lock(prepared):
    before = snapshot(prepared)
    with setup.locked(setup.Paths(prepared.paths.root)):
        with pytest.raises(setup.SetupError, match="Another Scout setup"):
            select(prepared, "lora")
    assert snapshot(prepared) == before


@pytest.mark.parametrize("kind", ["config-mode", "receipt-mode", "selector-mode", "settings-symlink"])
def test_unprotected_or_redirected_files_are_not_used(prepared, kind):
    if kind == "config-mode":
        prepared.paths.config.chmod(0o777)
    elif kind == "receipt-mode":
        (prepared.paths.state / "receipt.json").chmod(0o666)
    elif kind == "selector-mode":
        select(prepared, "lora")
        prepared.switch_paths.selector.chmod(0o777)
    else:
        raw = prepared.switch_paths.settings.read_bytes()
        prepared.switch_paths.settings.unlink()
        other = prepared.paths.root / "another-settings.json"
        prepared.put(other, raw)
        prepared.switch_paths.settings.symlink_to(other)
    before = snapshot(prepared)
    assert check(prepared)["blocked"]
    with pytest.raises(setup.SetupError):
        select(prepared, "scout")
    assert snapshot(prepared) == before


def test_settings_can_change_normally_between_operations(prepared):
    select(prepared, "lora")
    cfg = json.loads(prepared.switch_paths.settings.read_text())
    cfg.update(monitor=False, channel_priority="full", volume=45)
    raw = setup.encoded(cfg)
    prepared.switch_paths.settings.write_bytes(raw)
    assert not check(prepared)["blocked"]
    assert select(prepared, "scout")["ready"]
    assert prepared.switch_paths.settings.read_bytes() == raw


@pytest.mark.parametrize("key", ["top_connector_after_boot", "top_connector_uart_after_boot"])
def test_pending_connector_boot_is_blocked_but_historical_boot_is_retained(prepared, key):
    cfg = json.loads(prepared.switch_paths.settings.read_text())
    cfg[key] = migration.boot_id(prepared.paths)
    raw = setup.encoded(cfg)
    prepared.switch_paths.settings.write_bytes(raw)
    assert check(prepared)["blocked"]
    boot(prepared, is_trial=False)
    assert check(prepared)["ready"]
    assert select(prepared, "lora")["pending"]
    assert prepared.switch_paths.settings.read_bytes() == raw


def test_unowned_baseline_is_not_silently_adopted(prepared):
    prepared.paths.config.write_bytes(prepared.original)
    before = snapshot(prepared)
    assert check(prepared)["blocked"]
    with pytest.raises(setup.SetupError, match="unowned LoRa"):
        select(prepared, "scout")
    assert snapshot(prepared) == before


def test_unrecorded_selector_files_are_not_adopted(prepared):
    prepared.put(prepared.switch_paths.selector / "unrecognized", b"other owner's backup")
    prepared.switch_paths.selector.chmod(0o700)
    before = snapshot(prepared)
    assert check(prepared)["blocked"]
    with pytest.raises(setup.SetupError, match="Unrecorded cap selector"):
        select(prepared, "lora")
    assert snapshot(prepared) == before


@pytest.mark.parametrize("operation", ["migration-host", "flow-host", "migration-rollback", "flow-disable", "approval"])
def test_old_owners_cannot_replace_selector_configuration(prepared, operation):
    select(prepared, "lora")
    select(prepared, "scout")
    before = snapshot(prepared)
    with pytest.raises(setup.SetupError, match="[Cc]ap"):
        if operation == "migration-host":
            migration.host(prepared.paths)
        elif operation == "flow-host":
            setup.host(setup.Paths(prepared.paths.root))
        elif operation == "migration-rollback":
            migration.rollback(prepared.paths)
        elif operation == "flow-disable":
            setup.disable(setup.Paths(prepared.paths.root))
        else:
            approval.approve(setup.Paths(prepared.paths.root), migration.profile.PROFILE["source_commit"])
    assert snapshot(prepared) == before


def old_trial_receipt(host):
    """A previous valid trial receipt can name the same exact reservation file."""
    folder = host.paths.state_root / "old-one-time-trial"
    receipt = dict(schema=1, tool=switch.trial.TOOL_ID, boot_directory=str(host.paths.boot.resolve()),
                   original_config_sha256=setup.sha(host.original),
                   manifest=json.loads((host.source / "manifest.json").read_text()),
                   created_files=[dict(relative_path="overlays/" + switch.trial.OVERLAY_NAME,
                                       sha256=setup.sha(host.overlay), size=len(host.overlay))])
    host.put(folder / switch.trial.RECEIPT_NAME, setup.encoded(receipt), 0o600)
    folder.chmod(0o700)
    return folder


@pytest.mark.parametrize("operation", ["stage", "remove"])
def test_legacy_one_time_trial_cannot_mutate_selector_files(prepared, operation):
    receipt = old_trial_receipt(prepared)
    select(prepared, "lora")
    before = snapshot(prepared)
    with pytest.raises(setup.SetupError, match="Cap profile selector"):
        if operation == "stage":
            switch.trial.stage(prepared.paths, prepared.source, prepared.source / "manifest.json",
                               prepared.paths.state_root / "another-trial")
        else:
            switch.trial.remove(prepared.paths, receipt)
    assert snapshot(prepared) == before
    assert prepared.paths.overlay.read_bytes() == prepared.overlay


def test_legacy_remove_cannot_race_selector_adoption(prepared, monkeypatch):
    receipt = old_trial_receipt(prepared)
    real_lock = setup.locked
    selected_snapshot = None
    @contextmanager
    def raced_lock(paths):
        nonlocal selected_snapshot
        with monkeypatch.context() as scoped:
            scoped.setattr(setup, "locked", real_lock)
            select(prepared, "lora")
        selected_snapshot = snapshot(prepared)
        with real_lock(paths):
            yield
    monkeypatch.setattr(setup, "locked", raced_lock)
    with pytest.raises(setup.SetupError, match="Cap profile selector"):
        switch.trial.remove(prepared.paths, receipt)
    assert snapshot(prepared) == selected_snapshot
    assert prepared.paths.overlay.read_bytes() == prepared.overlay


def test_legacy_remove_uses_the_same_mutation_lock(prepared):
    receipt = old_trial_receipt(prepared)
    before = snapshot(prepared)
    with setup.locked(setup.Paths(prepared.paths.root)):
        with pytest.raises(setup.SetupError, match="Another Scout setup"):
            switch.trial.remove(prepared.paths, receipt)
    assert snapshot(prepared) == before


def test_cli_status_has_bounded_public_fields_and_requires_root(prepared, monkeypatch):
    monkeypatch.setattr(switch, "Paths", lambda: prepared.switch_paths)
    monkeypatch.setattr(switch, "__file__", str(prepared.source.parent / "cap_profile_switch.py"))
    monkeypatch.setattr(trial := switch.trial, "require_root", lambda: None)
    output = io.StringIO()
    with redirect_stdout(output):
        assert switch.main(["--status"]) == 0
    value = json.loads(output.getvalue())
    assert value["code"] == "host_ready" and "firmware_source" not in value
    assert "monitor" not in output.getvalue() and len(output.getvalue()) < 2048
    def refused():
        raise setup.SetupError("Root required")
    monkeypatch.setattr(trial, "require_root", refused)
    output = io.StringIO()
    with redirect_stdout(output):
        assert switch.main(["--select", "lora"]) == 1
    refused = json.loads(output.getvalue())
    assert refused["code"] == "selection_blocked"
    assert refused["requested_profile"] == "lora"
    assert refused["prepared_profile"] is None
