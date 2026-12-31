"""Exercise failure diagnostics without an emulator, network, or card image."""
from pathlib import Path
import os
import re
import shutil
import subprocess

import pytest


BOOT = Path(__file__).resolve().parents[1] / "tools" / "boot_image.sh"
pytestmark = pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")


def function(name):
    match = re.search(r"^" + name + r"\(\) \{\n.*?^\}", BOOT.read_text(), re.M | re.S)
    assert match, name
    return match.group()


@pytest.mark.parametrize("status,exit_code", [("status: error", 1), ("status: running", 0), ("", 255)])
@pytest.mark.parametrize("log_exit", [0, 1])
def test_failed_cloud_init_keeps_failure_and_captures_both_logs(status, exit_code, log_exit):
    script = "\n".join([
        "set -euo pipefail", "failed=0", "failures=()",
        function("check"), function("check_cloud_init"),
        'log() { printf "LOG %s\\n" "$*"; }',
        'on_pi() { printf "%s\\n" "$STATUS"; return "$STATUS_EXIT"; }',
        'as_root() { printf "READ %s\\n" "$*"; return "$LOG_EXIT"; }',
        'check_cloud_init "first start"',
        'printf "RESULT %s %s\\n" "$failed" "${#failures[@]}"',
    ])
    env = dict(os.environ, STATUS=status, STATUS_EXIT=str(exit_code), LOG_EXIT=str(log_exit))
    result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "RESULT 1 1" in result.stdout
    assert "first start: cloud-init: expected 'status: done'" in result.stdout
    assert "READ tail -n 200 /var/log/cloud-init.log /var/log/cloud-init-output.log" in result.stdout


def test_successful_cloud_init_does_not_read_private_boot_logs():
    script = "\n".join([
        "set -euo pipefail", "failed=0", "failures=()",
        function("check"), function("check_cloud_init"),
        'on_pi() { echo "status: done"; }',
        'log() { echo UNEXPECTED; }', 'as_root() { echo UNEXPECTED; return 1; }',
        'check_cloud_init "second start"',
        'printf "RESULT %s %s\\n" "$failed" "${#failures[@]}"',
    ])
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "RESULT 0 0" in result.stdout
    assert "UNEXPECTED" not in result.stdout


@pytest.mark.parametrize("booted", ["yes", "no"])
def test_cleanup_reads_card_logs_even_after_ssh_boot_succeeded(booted):
    # Only the real cleanup decision runs; every resource operation is a stub.
    script = "\n".join([
        "set -euo pipefail", "failed=1", "failures=()", "starts=1",
        'disk="$0"', 'console=missing', 'mounted=""', 'loop=""', 'made=""',
        "booted=" + booted, function("cleanup"),
        'stop_emulator() { :; }', 'show_card_journal() { echo CARD_LOGS; }',
        'show_console() { echo UNEXPECTED; }',
        "trap cleanup EXIT", "exit 1",
    ])
    result = subprocess.run(["bash", "-c", script, str(BOOT)], capture_output=True, text=True)
    assert result.returncode == 1
    assert "CARD_LOGS" in result.stdout
    assert "UNEXPECTED" not in result.stdout
