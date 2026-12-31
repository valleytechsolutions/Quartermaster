"""The Wardrive Go worker starts from what the package carries, with no new system dependency."""
import hashlib
from pathlib import Path
import subprocess
import sys

from tools import build_deb

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "quartermaster/assets/dbus-next"
WHEEL = BUNDLE / "dbus_next-0.2.3-py3-none-any.whl"


def test_wheel_is_the_pinned_upstream_file():
    digest = hashlib.sha256(WHEEL.read_bytes()).hexdigest()
    assert digest in (BUNDLE / "ORIGIN.md").read_text()
    assert "Permission is hereby granted, free of charge" in (BUNDLE / "LICENSE").read_text()


def test_worker_loads_the_bundled_library_as_an_isolated_script():
    worker = ROOT / "quartermaster/radio/wardrivego_ble.py"
    check = ("import runpy; m = runpy.run_path(%r, run_name='worker'); "
             "import dbus_next; print(dbus_next.__file__); print(m['MessageBus'].__name__)" % str(worker))
    result = subprocess.run([sys.executable, "-I", "-S", "-c", check], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(WHEEL / "dbus_next/__init__.py"), "MessageBus"]


def test_packages_ask_for_no_new_dependency():
    assert "dbus-next" not in build_deb.DEPENDS
