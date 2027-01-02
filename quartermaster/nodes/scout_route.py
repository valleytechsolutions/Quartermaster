"""Keep header approval separate from a route requested for a later power cycle.

The setting never erases administrator approval or hot-switches a seated cap.
A different boot is required after the explicit hardware-change confirmation.
"""

from pathlib import Path
import os
import re


MODES = ("auto", "usb", "gpio", "scout")
BOOT_ID = "proc/sys/kernel/random/boot_id"


def valid_boot(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value) is not None


def boot_id(root=Path("/")):
    try:
        value = (Path(root) / BOOT_ID).read_text().strip()
    except OSError:
        return ""
    return value if valid_boot(value) else ""


def requested(cfg):
    value = cfg.get("top_connector_mode", "auto")
    return value if type(value) is str and value in MODES else "auto"


def effective(cfg, *, boot=None):
    """Do not apply a hardware change on an app restart in the same boot."""
    want = requested(cfg)
    if want == "auto":
        return want
    current = boot_id() if boot is None else boot
    after = cfg.get("top_connector_after_boot", "")
    previous = cfg.get("top_connector_previous", "auto")
    previous = previous if type(previous) is str and previous in MODES else "auto"
    if not valid_boot(current) or not valid_boot(after) or current == after:
        return previous
    return want


def effective_uart(cfg, *, boot=None):
    """A UART change also waits for a later boot, independently of USB4."""
    want = "node" if cfg.get("top_port") == "node" else "gps"
    after = cfg.get("top_connector_uart_after_boot", "")
    if not after:
        return want
    current = boot_id() if boot is None else boot
    previous = "node" if cfg.get("top_connector_uart_previous") == "node" else "gps"
    return want if valid_boot(current) and valid_boot(after) and current != after else previous


def uart_gps_selected(value, *, uart=None, resolve=os.path.realpath):
    """Recognize explicit header aliases without opening or probing a port."""
    if type(value) is not str or not value.startswith("/"):
        return False
    if uart is None:
        from quartermaster.system import hardware
        uart = hardware.cardputer_uart()
    aliases = ("/dev/serial0", "/dev/ttyS0") + ((str(uart),) if uart else ())
    return value in aliases or resolve(value) in {resolve(path) for path in aliases}


def legacy_present(root=Path("/")):
    """A broken or partial FLOW2 opt-in still needs explicit migration."""
    from quartermaster.nodes.scout_profile import MARKER
    from quartermaster.nodes import scout_gpio
    return os.path.lexists(Path(root) / MARKER) or scout_gpio.configured(cardputer=True)


def serial_enabled(cfg, *, reserved=False, boot=None):
    return (not reserved and cfg.get("top_board", "standard") == "standard" and
            effective_uart(cfg, boot=boot) == "node" and not legacy_present() and
            not uart_gps_selected(cfg.get("gps_source", "auto")))


def gpio_allowed(app):
    """Use session-start selection, never a preference saved for a later boot."""
    if getattr(app, "cardputer", False):
        if getattr(app, '_top_connector_fault', False) or getattr(app, '_cap_startup_reason', ''):
            return False
        from quartermaster.system import cap_startup
        header = cap_startup.inspect()
        if header.reason:
            return False
        runtime = header.runtime
        if runtime is not None and (runtime.get("blocked") or runtime.get("runtime_pending") or
                                    runtime.get("runtime_profile") != "scout"):
            return False
    return (getattr(app, "_top_connector_effective", "auto") not in ("usb", "gpio") and
            not getattr(app, "_top_serial_enabled", False))


def reserved(profile, cfg, *, cardputer=False, boot=None, header=None):
    """Startup passes the look it already took, so every later choice follows the same answer."""
    if cardputer is not True:
        return False
    from quartermaster.system import cap_startup
    header = cap_startup.inspect() if header is None else header
    if header.reason:
        return True
    runtime = header.runtime
    if runtime is not None:
        # Any unverifiable in-flight ownership blocks discovery in both drivers.
        return runtime.get("blocked") or runtime.get("runtime_pending") or runtime.get("runtime_profile") != "lora"
    mode = effective(cfg, boot=boot)
    if mode in ("usb", "gpio"):
        return False
    from quartermaster.nodes.scout_companion_profile import companion_reserved
    return mode == "scout" or companion_reserved(profile, cardputer=True)


def usb_wanted(cfg, *, mode):
    return mode == "usb" or mode == "auto" and cfg.get("top_usb") is True


def prepare_gpio(*, cardputer=False, root=Path("/"), switch=None):
    """Apply only the explicitly selected USB-to-GPIO mux at a later boot.

    Structural preparation is read-only and must pass before the write. This
    never migrates boot config, unloads a driver, powers GPS down or opens C5.
    The ordinary connector still checks live ownership, power and firmware.
    """
    from quartermaster.nodes.scout_companion_profile import host_ready
    from quartermaster.system import hardware
    ready, reason = host_ready(cardputer=cardputer, root=root, require_usb_disabled=False)
    if not ready:
        return False, reason
    if switch is None:
        root = Path(root)
        switch = lambda enabled: hardware.set_top_usb(
            enabled, root / "sys/class/leds/ext_usb_gpio_fun/brightness",
            root / "sys/class/leds/ext_5v_out/brightness")
    if switch(False) is not True:
        return False, "Top connector USB mux must already be disabled"
    return host_ready(cardputer=cardputer, root=root)


def prepare_accessories(*, root=Path("/"), switch=None):
    """Disable header USB for a confirmed GPIO-accessory selection only."""
    from quartermaster.nodes.scout_companion_transport import _gpio_led_on
    from quartermaster.system import hardware
    root = Path(root)
    try:
        _gpio_led_on(root, "ext_usb_gpio_fun")
    except (OSError, ValueError):
        return False
    if switch is None:
        switch = lambda enabled: hardware.set_top_usb(
            enabled, root / "sys/class/leds/ext_usb_gpio_fun/brightness",
            root / "sys/class/leds/ext_5v_out/brightness")
    if switch(False) is not True:
        return False
    try:
        return _gpio_led_on(root, "ext_usb_gpio_fun") is False
    except (OSError, ValueError):
        return False
