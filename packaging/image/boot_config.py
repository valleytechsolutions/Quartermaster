"""Apply the display and the optional Wi-Fi country in quartermaster.txt on the boot partition.

Without a country line the Pi's own Wi-Fi country is never touched."""

import os
import re
import subprocess
import sys

PROFILES = ("st7735-128", "st7789-240")
ALIASES = {"1.44": "st7735-128", "1.44in": "st7735-128", "128": "st7735-128",
           "1.3": "st7789-240", "1.3in": "st7789-240", "240": "st7789-240"}
BOOT_FILE = "/boot/firmware/quartermaster.txt"
DISPLAY_FILE = "/etc/quartermaster/display"
CMDLINE_FILE = "/boot/firmware/cmdline.txt"


def parse(text):
    """The profile the last setting line names, None when no line names one; ValueError for an unknown display.

    A setting line is display=<name>, or any other line that ends with a HAT name."""
    chosen = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip().lower()
        setting = re.fullmatch(r"display\s*[=:]\s*(.*)", line)
        value = (setting.group(1) if setting else line).strip().strip("\"'").strip()
        value = ALIASES.get(value, value)
        if not setting and value not in PROFILES:
            value = re.split(r"[\s=:\"']+", value)[-1]
        if value in PROFILES:
            chosen = value
        elif setting:
            raise ValueError("unknown display %r, expected one of %s" % (value, ", ".join(PROFILES)))
    return chosen


def apply(boot_file=BOOT_FILE, display_file=DISPLAY_FILE):
    try:
        with open(boot_file, "rb") as handle:
            text = handle.read(65536).decode("utf-8-sig", "replace")
    except FileNotFoundError:
        return "no %s, keeping the current display" % boot_file
    try:
        profile = parse(text)
    except ValueError as exc:
        return "%s: %s, keeping the current display" % (boot_file, exc)
    if profile is None:
        return "%s names no display, keeping the current one" % boot_file
    try:
        with open(display_file) as handle:
            current = handle.readline().strip()
    except FileNotFoundError:
        current = None
    if current == profile:
        return "display is %s" % profile
    temporary = display_file + ".new"
    with open(temporary, "w") as handle:
        handle.write(profile + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o644)
    os.replace(temporary, display_file)
    return "display changed from %s to %s" % (current or "none", profile)


def parse_country(text):
    """The two-letter code on the last country= line, "" when it is empty or missing; ValueError for anything else."""
    chosen = ""
    for raw in text.splitlines():
        setting = re.fullmatch(r"country\s*[=:]\s*(.*)", raw.split("#", 1)[0].strip(), re.IGNORECASE)
        if setting:
            chosen = setting.group(1).strip().strip("\"'").strip().upper()
    if chosen and not re.fullmatch(r"[A-Z]{2}", chosen):
        raise ValueError("country takes a two-letter code such as US")
    return chosen


def apply_country(boot_file=BOOT_FILE, cmdline_file=CMDLINE_FILE, run=subprocess.run):
    """Hand a country the owner wrote on the card to raspi-config, once. "" when there is nothing to do."""
    try:
        with open(boot_file, "rb") as handle:
            country = parse_country(handle.read(65536).decode("utf-8-sig", "replace"))
        if not country:
            return ""
        with open(cmdline_file) as handle:
            current = re.findall(r"(?:^|\s)cfg80211\.ieee80211_regdom=(\S*)", handle.read())
        if current and current[-1] == country:
            return "Wi-Fi country is %s" % country
        done = run(["raspi-config", "nonint", "do_wifi_country", country], timeout=60, check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except ValueError as exc:
        return "%s: %s, keeping the current Wi-Fi country" % (boot_file, exc)
    except (OSError, subprocess.SubprocessError) as exc:
        return "could not set the Wi-Fi country: %s" % exc
    if done.returncode:
        return "raspi-config refused the Wi-Fi country %s" % country
    return "Wi-Fi country set to %s" % country


def main():
    print(apply())
    country = apply_country()
    if country:
        print(country)
    return 0


if __name__ == "__main__":
    sys.exit(main())
