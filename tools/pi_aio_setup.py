#!/usr/bin/env python3
"""Print a read-only setup plan for the isolated Pi 5 AIO/Waveshare wiring.

This tool never edits boot files, opens a peripheral, starts a service or selects
the AIO profile. Supplied files may be copies from a Pi; omitted files remain
unchecked. Physical wiring and receiver acceptance are separate checks.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from quartermaster.system import pi_aio


PROFILES = ("st7735-128", "st7789-240")
BOOT_LINES = (
    "[pi5]", "dtparam=i2c_arm=on", "dtoverlay=i2c-rtc,pcf85063a",
    "dtparam=spi=on", "dtoverlay=spi0-1cs", "dtoverlay=spi1-1cs",
    "dtparam=uart0=on", "[all]",
)
GPSD_LINES = ('DEVICES="/dev/ttyAMA0"', 'GPSD_OPTIONS="-n -s 9600"', 'USBAUTO="false"')
MAX_SOURCE_BYTES = 1024 * 1024


def template():
    """An inert template; reviewing a plan must never imply wiring approval."""
    return {"selected": False, "wiring": pi_aio.WIRING, "wiring_confirmed": False,
            "switches_off": list(pi_aio.REQUIRED_SWITCHES_OFF), "tcxo_voltage": pi_aio.TCXO_VOLTAGE}


def _active_lines(text):
    return [line.split("#", 1)[0].strip() for line in text.splitlines()
            if line.split("#", 1)[0].strip()]


def plan(display, *, model=None, boot_config=None, cmdline=None, gpsd=None):
    """Describe required review; do not interpret this as runtime readiness."""
    if display not in PROFILES:
        raise ValueError("AIO planning is limited to the two DIY Waveshare profiles")
    checks = []

    def check(name, state, detail):
        checks.append({"check": name, "state": state, "detail": detail})

    if model is None:
        check("board", "unchecked", "Read the actual device-tree model before selecting this Pi 5 profile.")
    elif re.fullmatch(r"Raspberry Pi 5 Model B(?: Rev [0-9.]+)?", model.strip("\x00\r\n ")):
        check("board", "matched", "The supplied model identifies Raspberry Pi 5 Model B.")
    else:
        check("board", "conflict", "The supplied model is not Raspberry Pi 5 Model B.")

    if boot_config is None:
        check("boot configuration", "unchecked", "Supply a copy of config.txt to inspect existing declarations.")
    else:
        lines = _active_lines(boot_config)
        include = any(re.match(r"include\s+", line, re.I) for line in lines)
        conditional = any(line.startswith("[") and line not in ("[all]", "[pi5]") for line in lines)
        if include or conditional:
            check("boot scope", "review", "Includes or conditional sections need manual review; presence is not proof of effective pin ownership.")
        overlays = [line.partition("=")[2].replace(" ", "") for line in lines
                    if re.match(r"dtoverlay\s*=", line)]
        approved = {"spi0-1cs", "spi1-1cs", "i2c-rtc,pcf85063a"}
        custom = [overlay for overlay in overlays if overlay not in approved
                  and not overlay.startswith(("vc4-kms-v3d", "vc4-fkms-v3d"))]
        if custom:
            check("other overlays", "review", "Additional or parameterized overlays may claim AIO/display pins; review their pin ownership.")
        conflicts = any(overlay.startswith(("spi0-2cs", "spi0-cs", "spi1-2cs", "spi1-3cs", "pps-gpio"))
                        for overlay in overlays)
        if conflicts:
            check("pin ownership", "conflict", "A chip-select or PPS overlay conflicts with the proposed display controls.")
        compact = [line.replace(" ", "") for line in lines]
        for directive in BOOT_LINES[1:-1]:
            occurrences = compact.count(directive)
            check(directive, "present" if occurrences == 1 else "review" if occurrences > 1 else "missing",
                  "Declaration found; confirm its active section and runtime device." if occurrences == 1 else
                  "Duplicate declarations need review." if occurrences > 1 else "Required declaration not found verbatim; review equivalent settings before adding it.")
        if any(re.match(r"(?:gpio\s*=|dtparam\s*=.*(?:spi|uart0|i2c_arm)\s*=\s*off)", line)
               for line in lines):
            check("explicit pin overrides", "review", "A GPIO assignment or disabled bus needs manual review before applying the proposal.")

    consoles = []
    if cmdline is None:
        check("GPS console", "unchecked", "Supply cmdline.txt to check for a serial console on the GPS UART.")
    else:
        consoles = [token for token in cmdline.split()
                    if re.match(r"console=(?:serial0|ttyAMA0)(?:,|$)", token)]
        check("GPS console", "conflict" if consoles else "clear",
              "Remove the listed GPS-UART console tokens after backing up cmdline.txt; keep the file one line."
              if consoles else "No GPS-UART console token was found in the supplied file.")
        if len([line for line in cmdline.splitlines() if line.strip()]) > 1:
            check("kernel command line", "conflict", "cmdline.txt must contain one nonempty line.")

    if gpsd is None:
        check("gpsd configuration", "unchecked", "Review the installed gpsd service and its defaults; only gpsd should own the GPS UART.")
    else:
        assignments = {}
        for line in _active_lines(gpsd):
            key, separator, value = line.partition("=")
            if separator and key.strip() in ("DEVICES", "GPSD_OPTIONS", "USBAUTO"):
                assignments.setdefault(key.strip(), []).append(value.strip().strip("\"'"))
        if any(len(values) > 1 for values in assignments.values()):
            check("gpsd duplicates", "conflict", "Duplicate gpsd assignments need review; nothing has been replaced.")
        devices = assignments.get("DEVICES", [""])[-1].split()
        check("gpsd UART", "matched" if devices == ["/dev/ttyAMA0"] else "review",
              "The supplied defaults select only the AIO UART." if devices == ["/dev/ttyAMA0"] else
              "Merge the AIO UART deliberately; do not silently replace another configured GPS receiver.")

    return {
        "mode": "read-only plan", "display": display, "activation_allowed": False,
        "checks": checks, "profile_template": template(),
        "profile_path": "/etc/quartermaster/pi-aio.json",
        "boot_config_proposal": "\n".join(BOOT_LINES) + "\n",
        "gps_console_tokens_to_remove": consoles,
        "gpsd_defaults_proposal": "\n".join(GPSD_LINES) + "\n",
        "display_gpio_bcm": dict(pi_aio.DISPLAY_PINS),
        "button_gpio_bcm": {str(pin): action for pin, action in pi_aio.BUTTONS.items()},
        "before_activation": [
            "Back up boot config, kernel command line, gpsd defaults, display selection and application settings before any manual changes.",
            "Physically isolate and remap the Waveshare display according to isolated-waveshare-v1; a normal stacked header is incompatible.",
            "Verify SW1 positions 2, 4, 5 and 6 are OFF on the actual AIO board.",
            "Confirm the running Pi 5 kernel, device tree and RP1 GPIO library support; the current image manifest does not establish Pi 5 acceptance.",
            "Confirm both SPI buses use one chip select: SPI0 CE1 and SPI1 CE1/CE2 are released, SPI1.0 is present, and UART0 maps to GPIO14/15.",
            "Give gpsd sole ownership of /dev/ttyAMA0; do not run a serial terminal or meshtasticd on it concurrently.",
            "Connect RTL-SDR to a Pi USB host through J2 OR J6, never both; leave bias tee off unless the antenna explicitly requires it.",
            "Check the board revision against the documented 1.8 V TCXO configuration; explicit null keeps native LoRa disabled.",
            "Test each display/control, GPS, SDR and LoRa path separately, then a combined recording and save before claiming full-stack support.",
        ],
    }


def _read(path):
    if path is None:
        return None
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("input must be a regular configuration file")
    with path.open("rb") as handle:
        data = handle.read(MAX_SOURCE_BYTES + 1)
    if len(data) > MAX_SOURCE_BYTES:
        raise ValueError("input exceeds the 1 MiB review limit")
    return data.decode("utf-8-sig", "strict")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--display", choices=PROFILES, required=True)
    parser.add_argument("--model-file", type=Path, help="Copy of /proc/device-tree/model")
    parser.add_argument("--boot-config", type=Path, help="Copy of config.txt")
    parser.add_argument("--cmdline", type=Path, help="Copy of cmdline.txt")
    parser.add_argument("--gpsd-defaults", type=Path, help="Copy of /etc/default/gpsd")
    args = parser.parse_args(argv)
    try:
        inputs = {"model": _read(args.model_file), "boot_config": _read(args.boot_config),
                  "cmdline": _read(args.cmdline), "gpsd": _read(args.gpsd_defaults)}
        result = plan(args.display, **inputs)
        result["input_text_sha256"] = {key: hashlib.sha256(value.encode("utf-8")).hexdigest()
                                       for key, value in inputs.items() if value is not None}
    except (OSError, ValueError, UnicodeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
