"""Read-only planning on synthetic hosts; no hardware device is opened."""
from contextlib import redirect_stdout
import io
import json
import sys

import pytest

from tools import cap_profile_plan as planner
from tests.test_scout_companion_migration import (approval, boot, host as host, migration,
                                                 setup, snapshot, stage, verified)

__all__ = ['host']  # Register the imported pytest fixture.

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux host ownership and synthetic migration fixtures")


def live(host, profile):
    paths = host.paths
    dt = paths.at("/proc/device-tree")
    spi = dt / "soc/spi@7e204000"
    host.put(spi / "status", b"okay\0")
    host.put(spi / "st7789v@0/status", b"okay\0")
    host.put(spi / "st7789v@0/compatible", b"cardputerzero,st7789v_lcd\0panel-mipi-dbi-m5stack\0")
    host.put(spi / "st7789v@0/reg", bytes(4))
    pins = (8,) if profile == "scout" else (8, 7)
    host.put(dt / "soc/gpio@7e200000/spi0_cs_pins/brcm,pins", b"".join(pin.to_bytes(4, "big") for pin in pins))
    for node in (spi / "spidev@1", dt / "gpio-spi-cs"):
        host.put(node / "status", b"disabled\0" if profile == "scout" else b"okay\0")
    for path in (paths.at("/dev/spidev0.1"), paths.at("/sys/bus/spi/devices/spi0.1")):
        if profile == "lora":
            host.put(path, b"synthetic device presence only")
        elif path.exists():
            path.unlink()


def scout(host, approved=True):
    verified(host)
    live(host, "scout")
    if approved:
        approval.approve(setup.Paths(host.paths.root), migration.profile.PROFILE["source_commit"])


def lora(host, reboot=True):
    scout(host, approved=False)
    migration.rollback(host.paths)
    if reboot:
        boot(host, is_trial=False)
        live(host, "lora")


def check(host, target):
    return planner.plan(host.paths, host.source, target=target)


def test_scout_to_lora_has_exact_owner_and_hashes_without_mutation(host, monkeypatch):
    scout(host)
    before = snapshot(host)
    def forbidden(*args, **kwargs):
        raise AssertionError("Planner called a mutation or hardware function")
    for module, names in ((setup, ("locked", "publish", "replace_exact", "remove_exact", "write_receipt")),
                          (migration, ("read_pin_functions", "runtime", "rollback", "stage", "promote", "verify_boot")),
                          (approval, ("approve", "revoke"))):
        for name in names:
            monkeypatch.setattr(module, name, forbidden)
    value = check(host, "lora")
    assert value["status"] == "ready", value
    assert value["current"] == value["live"] == "scout"
    assert value["pending"] is None and value["approval"] == "approved"
    assert value["requires_reboot"] and value["read_only"] and not value["apply_supported"]
    assert not value["hardware_verified"] and not value["settings_changed"]
    assert [step["action"] for step in value["steps"]] == [
        "revoke-approval", "restore-baseline", "remove-owned-reservation", "power-off-and-fit-cap",
        "normal-boot", "verify-lora-host", "review-app-route"]
    restore = value["steps"][1]
    assert restore["before_sha256"] == setup.sha(host.original + migration.SUFFIX)
    assert restore["after_sha256"] == setup.sha(host.original)
    assert snapshot(host) == before


def test_current_approved_scout_target_is_noop(host):
    scout(host)
    before = snapshot(host)
    value = check(host, "scout")
    assert value["status"] == "ready", value
    assert not value["steps"] and not value["requires_reboot"]
    assert snapshot(host) == before


def test_verified_scout_without_approval_lists_approval_only(host):
    scout(host, approved=False)
    value = check(host, "scout")
    assert value["status"] == "ready", value
    assert value["steps"][0]["action"] == "approve-scout"
    assert not value["requires_reboot"] and value["approval"] == "absent"


def test_return_to_scout_requires_existing_owner_trials_not_invented_fast_switch(host):
    lora(host)
    before = snapshot(host)
    value = check(host, "scout")
    assert value["status"] == "ready", value
    assert value["current"] == value["live"] == "lora"
    assert value["requires_reboot"] and value["approval"] == "absent"
    assert [step["action"] for step in value["steps"]] == [
        "review-firmware-and-recovery", "stage-reviewed-trial", "accept-detached-and-seated-trials",
        "promote-and-verify-normal-boot", "approve-scout", "review-app-route"]
    assert snapshot(host) == before
    assert check(host, "lora")["steps"] == []


def test_rolled_back_but_live_scout_is_pending_reboot(host):
    lora(host, reboot=False)
    value = check(host, "lora")
    assert value["status"] == "pending", value
    assert value["pending"] == value["current"] == "lora" and value["live"] == "scout"
    assert value["requires_reboot"]
    assert "restore-baseline" not in [step["action"] for step in value["steps"]]
    reverse = check(host, "scout")
    assert reverse["status"] == "blocked" and reverse["pending"] == "lora"
    assert "already restored baseline" in reverse["blocked"][0]["reason"]


@pytest.mark.parametrize("change", ["config", "overlay", "receipt", "original", "image", "approval", "manifest", "source"])
def test_changed_owned_inputs_are_blocked_without_mutation(host, change):
    scout(host)
    receipt, _ = migration.load(host.paths)
    targets = {"config": host.paths.config, "overlay": host.paths.overlay,
               "receipt": host.paths.state / "receipt.json",
               "original": migration._artifact(host.paths, receipt, "config.original"),
               "image": migration._artifact(host.paths, receipt, "firmware.image"),
               "approval": host.paths.at("/" + migration.profile.MARKER),
               "manifest": host.source / "manifest.json", "source": host.source / migration.trial.OVERLAY_NAME}
    targets[change].write_bytes(b"foreign modification")
    before = snapshot(host)
    value = check(host, "lora")
    assert value["status"] == "blocked" and value["blocked"] and not value["steps"]
    assert snapshot(host) == before


@pytest.mark.parametrize("name", ["autoboot.txt", "dt-blob.bin", "tryboot.txt"])
def test_foreign_boot_inputs_are_blocked(host, name):
    scout(host)
    host.put(host.paths.boot / name, b"foreign")
    before = snapshot(host)
    assert check(host, "lora")["status"] == "blocked"
    assert snapshot(host) == before


def test_unknown_owner_is_not_adopted(host):
    live(host, "lora")
    before = snapshot(host)
    value = check(host, "scout")
    assert value["status"] == "blocked"
    assert "No owned Companion" in value["blocked"][0]["reason"]
    assert snapshot(host) == before


def test_incomplete_migration_and_tryboot_are_blocked(host):
    stage(host)
    value = check(host, "lora")
    assert value["status"] == "blocked" and "incomplete" in value["blocked"][0]["reason"]
    boot(host, is_trial=True)
    value = check(host, "lora")
    assert "trial boot is active" in value["blocked"][0]["reason"]


@pytest.mark.parametrize("kind", ["app", "capture", "worker", "spi", "gps", "mapped"])
def test_active_owners_are_blocked(host, kind):
    scout(host)
    process = host.paths.at("/proc/321")
    args = {"app": b"python3\0-m\0quartermaster\0", "capture": b"/usr/bin/tcpdump\0",
            "worker": b"/var/lib/quartermaster/scout-companion/sync2w-worker\0"}
    host.put(process / "cmdline", args.get(kind, b"python3\0other.py\0"))
    (process / "fd").mkdir()
    host.put(process / "maps", b"0000-1000 rw-s 00000000 00:00 0 /dev/gpiomem0\n" if kind == "mapped" else b"")
    if kind in ("spi", "gps"):
        (process / "fd/3").symlink_to("/dev/spidev0.1" if kind == "spi" else "/dev/ttyUSB0")
    value = check(host, "lora")
    assert value["status"] == "blocked", value
    assert not value["steps"]


@pytest.mark.parametrize("path,data", [
    ("soc/gpio@7e200000/spi0_cs_pins/brcm,pins", b"\0\0\0\x07"),
    ("soc/spi@7e204000/st7789v@0/compatible", b"other-display\0"),
    ("soc/spi@7e204000/spidev@1/status", b"okay\0"),
])
def test_unknown_live_ownership_blocks_plan(host, path, data):
    scout(host)
    host.put(host.paths.at("/proc/device-tree") / path, data)
    value = check(host, "lora")
    assert value["status"] == "blocked" and value["blocked"][0]["check"] == "live-profile"


def test_invalid_approval_permissions_and_symlink_rejected(host):
    scout(host)
    marker = host.paths.at("/" + migration.profile.MARKER)
    marker.chmod(0o666)
    assert check(host, "lora")["status"] == "blocked"
    marker.chmod(0o644)
    copied = marker.with_name("copied.json")
    copied.write_bytes(marker.read_bytes())
    marker.unlink()
    marker.symlink_to(copied)
    assert check(host, "lora")["status"] == "blocked"


def test_live_profile_change_during_read_is_blocked(host, monkeypatch):
    scout(host)
    original = planner._live
    calls = 0
    def moving(paths):
        nonlocal calls
        calls += 1
        return original(paths) if calls == 1 else "lora"
    monkeypatch.setattr(planner, "_live", moving)
    value = check(host, "lora")
    assert value["status"] == "blocked" and value["blocked"][0]["check"] == "snapshot"


def test_cli_requires_target_has_no_apply_and_emits_machine_result(host, monkeypatch):
    scout(host)
    monkeypatch.setattr(planner, "Paths", lambda: host.paths)
    monkeypatch.setattr(planner, "__file__", str(host.source.parent / "cap_profile_plan.py"))
    monkeypatch.setattr(planner.trial, "require_root", lambda: None)
    before = snapshot(host)
    output = io.StringIO()
    with redirect_stdout(output):
        assert planner.main(["--target", "lora"]) == 0
    assert json.loads(output.getvalue())["status"] == "ready"
    assert snapshot(host) == before
    for args in ([], ["--target", "lora", "--apply"]):
        with pytest.raises(SystemExit) as exc:
            planner.main(args)
        assert exc.value.code == 2


def test_cli_missing_privileges_is_a_structured_block(monkeypatch):
    def refused():
        raise setup.SetupError("Root privileges are required")
    monkeypatch.setattr(planner.trial, "require_root", refused)
    output = io.StringIO()
    with redirect_stdout(output):
        assert planner.main(["--target", "scout"]) == 1
    value = json.loads(output.getvalue())
    assert value["status"] == "blocked" and value["blocked"][0]["check"] == "privileges"
    assert not value["steps"] and not value["apply_supported"]
