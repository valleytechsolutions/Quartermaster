"""Explain header-cap prerequisites without changing routes, boot files or ownership."""

from quartermaster.lora import sx1262
from quartermaster.system.language import message as ui_message
from quartermaster.ui.gfx import AMBER, GOLD, GREEN, MUTED
from quartermaster.ui.screens.base import Details


def blocked(app):
    """Return a concrete host blocker, not a claim that a physical cap is absent."""
    cap = getattr(app.cap, "cap", app.cap)
    if not getattr(app, "cardputer", False):
        return "platform", ui_message("CardputerZero only")
    from quartermaster.system import cap_startup
    header = cap_startup.inspect()
    startup = getattr(app, '_cap_startup_reason', '') or header.reason
    if startup:
        return "startup", startup
    runtime = header.runtime
    if runtime is not None and (runtime.get("blocked") or runtime.get("runtime_pending")):
        return "runtime", runtime.get("reason") or ui_message("Cap runtime ownership is not verified. Open Switch cap.")
    if getattr(app, "_top_connector_fault", False):
        return "route", ui_message("Header routing could not be verified. Header probes are paused; check the host setup.")
    if getattr(app, "companion_top_reserved", False):
        return "scout", ui_message("Scout GPIO owns the header. LoRa cap detection is paused.")
    if getattr(getattr(app, "top_board", None), "active", False) or getattr(cap, "reserved", False):
        return "reserved", ui_message("The selected top board owns the header. LoRa detection is paused.")
    if getattr(cap, "usb_selected", False):
        return "usb", ui_message("Header USB is active")
    spi = getattr(cap, "spi", None)
    if spi is not None and not spi.exists():
        return "spi", ui_message("LoRa SPI driver unavailable. Check the host profile before retrying.")
    mux = getattr(cap, "mux", None)
    if mux is not None:
        try:
            sx1262._header_gpio(mux)
        except sx1262.RadioError as exc:
            if str(exc) == sx1262.USB_ACTIVE:
                return "usb", ui_message("Header USB is active")
            return "route", ui_message("Header USB route unavailable")
    return "", ""


def sandbox_reason(app):
    """What Switch cap says in an app sandbox, where it can never run. The next step is on this page or the host."""
    code, reason = blocked(app)
    if not code:
        return ui_message("This app session cannot switch caps. A fitted LoRa/GPS cap needs no switch here; use Check LoRa cap.")
    return help_text(code, sandboxed=True) if code == "spi" else reason


def help_text(code, *, sandboxed=False):
    if sandboxed and code == "spi":
        return ui_message("LoRa SPI is missing and this app session cannot enable it. Enable SPI on the host, restart it, then use Check LoRa cap.")
    if sandboxed and code == "startup":
        return ui_message("Cap ownership cannot be checked here. Keep the header paused, use USB radios or USB GPS, and check the host's cap configuration before reopening this app.")
    if sandboxed and code == "scout":
        code = "route"
    if code == "scout":
        return ui_message("Open Switch cap to activate the fitted LoRa cap. The app restarts without a system reboot.")
    if code == "spi":
        return ui_message("Open Switch cap to check runtime support and activate the fitted cap.")
    if code == "startup":
        return ui_message("Open Switch cap to check or select the fitted cap. USB radios and USB GPS remain available.")
    if code == "runtime":
        return ui_message("Check runtime ownership before using either cap. No boot preparation is applied automatically.")
    if code in ("usb", "reserved", "route"):
        return ui_message("Use Top connector for the intended accessory. Stop and save before changing hardware or routing.")
    return ui_message("Checking identifies the fitted LoRa radio. It does not change USB routing, Scout, GPS or saved settings.")


class LoraCapCheck(Details):
    """One explicit check with the same ownership guards as automatic discovery."""

    refresh = .5

    def __init__(self):
        super().__init__(ui_message("LORA CAP CHECK"))

    def rows(self, app):
        if not getattr(app, "cardputer", False):
            return [("", ui_message("CardputerZero only"), MUTED)]
        code, reason = blocked(app)
        cap = getattr(app.cap, "cap", app.cap)
        off = app.cfg.get("lora", "auto") is False
        if off:
            reason = ui_message("Off in Settings")
        elif not reason:
            reason = ui_message("LoRa cap detected") if cap.found else sx1262.WORDS.get(cap.state, cap.state)
        spi = getattr(cap, "spi", None)
        rows = [(ui_message("Header"), reason, MUTED if off else AMBER if code else GREEN if cap.found else MUTED)]
        # A pending LoRa choice is distinct from the running Scout reservation.
        # Keep it visible here as well as on Switch cap; checking never applies it.
        read = getattr(app, "cap_profile_status", None)
        if code in ("scout", "spi") and callable(read):
            status = read()
            if isinstance(status, dict) and not status.get("blocked") and status.get("pending") is True \
                    and status.get("prepared_profile") == "lora" and not status.get("transaction_pending"):
                rows.append((ui_message("LoRa profile"), ui_message("Prepared for next boot"), GOLD))
        if spi is not None:
            rows.append((ui_message("LoRa SPI"), ui_message("Available") if spi.exists() else ui_message("Unavailable")))
        from quartermaster.nodes import scout_route
        if scout_route.requested(app.cfg) != getattr(app, "_top_connector_effective", "auto"):
            rows.append(("", ui_message("Saved for a later power cycle. Current routing stays unchanged."), AMBER))
        from quartermaster.system import sandbox
        rows.append(("", help_text(code, sandboxed=bool(sandbox.hidden_owner())), MUTED))
        return rows

    def hints(self, app):
        return [("R", ui_message("Check cap")), ("OK", ui_message("Switch cap")),
                ("F/X", ui_message("Scroll")), ("Esc", ui_message("Back"))]

    def handle(self, key, app):
        if not getattr(app, "cardputer", False):
            return super().handle(key, app)
        if key == "ENTER" and not key.repeat:
            from quartermaster.ui.cap_switch import CapSwitch
            app.push(CapSwitch("lora"))
            return True
        if key == "R" and not key.repeat:
            from quartermaster.ui.top_connector import busy_reason
            code, reason = blocked(app)
            reason = busy_reason(app) or reason
            if app.cfg.get("lora", "auto") is False:
                reason = ui_message("Off in Settings")
            if not reason and getattr(app, "lora", None) is not None:
                reason = ui_message("The radio is still stopping. Try again.")
            if reason:
                app.toast(reason, AMBER, 6)
            else:
                cap = getattr(app.cap, "cap", app.cap)
                check = getattr(cap, "check_again", None)
                started = callable(check) and check()
                app.toast(ui_message("Looking for it") if started else ui_message("The radio is still being checked. Try again."),
                          GOLD if started else AMBER, 4)
            app.stale()
            return True
        return super().handle(key, app)
