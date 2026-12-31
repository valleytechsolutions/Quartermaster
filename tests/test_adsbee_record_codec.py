"""Build the transport-independent firmware codec against its wire fixtures."""

from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware" / "adsbee-node"


def test_aircraft_record_firmware_codec(tmp_path):
    compiler = shutil.which("gcc") or shutil.which("cc")
    if not compiler:
        pytest.skip("A C compiler is required for portable firmware validation")
    output = tmp_path / "record-test"
    subprocess.run([compiler, "-std=c11", "-Wall", "-Wextra", "-Werror",
                    "-I", str(FIRMWARE), "-I", str(FIRMWARE / "include"),
                    str(FIRMWARE / "record.c"), str(FIRMWARE / "test" / "test_record.c"),
                    "-o", str(output)], check=True, timeout=30)
    subprocess.run([str(output)], check=True, timeout=10, capture_output=True)
