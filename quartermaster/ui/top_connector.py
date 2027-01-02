"""One visible Cardputer connector page, without live hardware-route changes."""

from pathlib import Path
import time

from quartermaster.nodes import scout_route
from quartermaster.system.language import message as ui_message
from quartermaster.ui.gfx import AMBER, GOLD, MUTED, TEXT, W, font
from quartermaster.ui.screens.base import TOP, ListMixin, Screen, empty_state


NAMES = {"auto": ui_message("Existing setup"), "usb": ui_message("USB board"),
         "gpio": ui_message("GPIO accessories"), "scout": ui_message("Scout GPIO")}


def session_mode(app):
    mode = getattr(app, "_top_connector_effective", "auto")
    if mode == "auto" and getattr(app, "companion_top_reserved", False):
        return "scout"
    return mode


def setting_word(app):
    want = scout_route.requested(app.cfg)
    active = getattr(app, "_top_connector_effective", "auto")
    uart_want = "node" if app.cfg.get("top_port") == "node" else "gps"
    if want != active or uart_want != scout_route.effective_uart(app.cfg, boot=getattr(app, "_top_connector_boot", "")):
        return ui_message("Power cycle needed")
    return NAMES.get(session_mode(app), NAMES["auto"])


def busy_reason(app):
    """Rechecked at confirmation; a dialog is not permission to race an owner."""
    if getattr(app, "cardputer", False) is not True:
        return ui_message("CardputerZero only")
    if app.wardriving or app._drive_waits or getattr(app.drive, "state", "") == "stopping":
        return ui_message("Stop the wardrive first")
    if app.recon_running or getattr(app.recon, "state", "") == "stopping":
        return ui_message("Stop Recon first")
    if app.node_mode() or getattr(app, "fox_running", False) or getattr(app.nodes, "owner", None) is not None:
        return ui_message("Stop recording or node work before changing boards")
    if app.flashing():
        return ui_message("Wait for flashing to finish")
    from quartermaster.ui import scout_gpio
    if app.scout_connecting() or scout_gpio.recovery_busy(app) or scout_gpio.active_checks(app):
        return ui_message("Finishing the previous Scout check")
    if getattr(app.nodes, "_scout_connecting", False):
        return ui_message("Wait for the Scout connection to finish")
    if any(node.get("connected") and (node.get("hub") or node.get("updating") or
           node.get("pairing")) for node in app.nodes.known() + app.nodes.found()):
        return ui_message("Stop hub or node operations before changing the connector.")
    if getattr(getattr(app, "top_board", None), "active", False) or \
            app.cfg.get("top_board", "standard") != "standard":
        return ui_message("Choose Standard in Top board before changing the connector.")
    return ""


def save_request(app, mode, *, boot=None):
    """Persist intent only. Ordinary shutdown retains responsibility for C5 cleanup."""
    reason = busy_reason(app)
    if reason:
        app.toast(reason, AMBER, 5)
        return False
    if mode not in ("usb", "gpio", "scout"):
        return False
    from quartermaster.system import cap_startup
    reason = cap_startup.setting_reason('top_connector_mode', mode)
    if reason:
        app.toast(reason, AMBER, 7)
        return False
    if scout_route.legacy_present():
        app.toast(ui_message("Legacy FLOW2 needs its separate host migration first."), AMBER, 6)
        return False
    if mode == "scout" and app.cfg.get("top_port") == "node":
        app.toast(ui_message("Turn C5 Serial off before selecting Scout GPIO."), AMBER, 5)
        return False
    now = scout_route.boot_id() if boot is None else boot
    if not scout_route.valid_boot(now):
        app.toast(ui_message("Cannot verify the current boot. Connector choice was not saved."), AMBER, 6)
        return False
    current = getattr(app, "_top_connector_effective", "auto")
    keys = ("top_connector_mode", "top_connector_previous", "top_connector_after_boot")
    previous = {key: app.cfg[key] for key in keys if key in app.cfg}
    app.cfg.update(top_connector_mode=mode, top_connector_previous=current,
                   top_connector_after_boot=now)
    if not app.save():
        for key in keys:
            if key in previous:
                app.cfg[key] = previous[key]
            else:
                app.cfg.pop(key, None)
        return False
    app.toast(ui_message("Saved. Quit, power off, then change hardware before restarting."), GOLD, 8)
    app.stale()
    return True


def save_serial_request(app, enabled, *, boot=None):
    """Save the independent UART role without stealing GPS or switching pins."""
    reason = busy_reason(app)
    if reason:
        app.toast(reason, AMBER, 6)
        return False
    from quartermaster.system import cap_startup
    reason = cap_startup.owner_reason()
    if reason:
        app.toast(reason, AMBER, 7)
        return False
    if scout_route.legacy_present():
        app.toast(ui_message("Legacy FLOW2 needs its separate host migration first."), AMBER, 6)
        return False
    pending_standard = (scout_route.requested(app.cfg) in ("usb", "gpio") and
                        app.cfg.get("top_connector_after_boot") == getattr(app, "_top_connector_boot", ""))
    if enabled and ((getattr(app, "companion_top_reserved", False) and not pending_standard) or
                    scout_route.requested(app.cfg) == "scout"):
        app.toast(ui_message("Select USB board and complete its power cycle before enabling C5 Serial."), AMBER, 7)
        return False
    if enabled and scout_route.uart_gps_selected(app.cfg.get("gps_source", "auto")):
        app.toast(ui_message("UART GPS is selected. Choose a USB GPS source before enabling C5 Serial."), AMBER, 7)
        return False
    now = scout_route.boot_id() if boot is None else boot
    if not scout_route.valid_boot(now):
        app.toast(ui_message("Cannot verify the current boot. Connector choice was not saved."), AMBER, 6)
        return False
    keys = ("top_port", "top_connector_uart_previous", "top_connector_uart_after_boot")
    previous = {key: app.cfg[key] for key in keys if key in app.cfg}
    active = scout_route.effective_uart(app.cfg, boot=getattr(app, "_top_connector_boot", now))
    app.cfg.update(top_port="node" if enabled else "gps", top_connector_uart_previous=active,
                   top_connector_uart_after_boot=now)
    if not app.save():
        for key in keys:
            if key in previous:
                app.cfg[key] = previous[key]
            else:
                app.cfg.pop(key, None)
        return False
    app.toast(ui_message("Saved. Quit, power off, then change hardware before restarting."), GOLD, 8)
    app.stale()
    return True


def mux_status(root=Path("/")):
    """Report the observed switch, not TopUsb's requested/on bookkeeping."""
    from quartermaster.nodes.scout_companion_transport import _gpio_led_on
    try:
        return "usb" if _gpio_led_on(Path(root), "ext_usb_gpio_fun") else "gpio"
    except (OSError, ValueError):
        return "unknown"


class TopConnector(Screen, ListMixin):
    title = ui_message("TOP CONNECTOR")
    refresh = .5
    CHOICES = (("usb", ui_message("USB board")), ("gpio", ui_message("GPIO accessories")),
               ("scout", ui_message("Scout GPIO")),
               ("serial", "C5 Serial"))

    def __init__(self, node_id=None):
        self.index = self.top = 0
        self.node_id = node_id
        self._checked = None

    def prerequisites(self, app):
        now = time.monotonic()
        if self._checked is None or now - self._checked[0] >= 5 or now < self._checked[0]:
            from quartermaster.nodes import scout_companion_profile
            ready, reason = scout_companion_profile.host_ready(cardputer=True, require_usb_disabled=False)
            self._checked = (now, ready, reason, mux_status())
        return self._checked[1:]

    def hints(self, app):
        return [("OK", ui_message("Choose")), ("F/X", ui_message("Move")), ("Esc", ui_message("Back"))]

    def handle(self, key, app):
        if getattr(app, "cardputer", False) is not True:
            return super().handle(key, app)
        if self.move(key, len(self.CHOICES), len(self.CHOICES)):
            return True
        if key == "ENTER" and not key.repeat:
            reason = busy_reason(app)
            if reason:
                app.toast(reason, AMBER, 6)
                return True
            mode = self.CHOICES[self.index][0]
            from quartermaster.system import cap_startup
            reason = cap_startup.owner_reason()
            if reason:
                app.toast(reason, AMBER, 7)
                return True
            if mode == "serial":
                enabled = app.cfg.get("top_port") != "node"
                detail = (ui_message("Power off before wiring. Use matching C5 firmware and verified RX/TX, power and GND contacts. UART GPS cannot share these pins.")
                          if enabled else ui_message("Power off before removing C5 Serial or fitting UART GPS. USB routing stays unchanged."))
                app.confirm(ui_message("Enable C5 Serial?") if enabled else ui_message("Disable C5 Serial?"),
                            detail, ui_message("Save choice"), lambda: save_serial_request(app, enabled), danger=True)
                return True
            detail = (ui_message("Quit and power off. Remove Scout before fitting the USB board. Never stack Scout on active USB pins.")
                      if mode == "usb" else
                      ui_message("Quit and power off. Remove Scout before fitting GPIO accessories. Header USB will be off; Scout will stay disabled.")
                      if mode == "gpio" else
                      ui_message("Quit and power off before fitting Scout. Keep Scout USB empty. Host preparation and supported firmware are required."))
            app.confirm(ui_message("Use %s?") % NAMES[mode], detail, ui_message("Save choice"),
                        lambda: save_request(app, mode), danger=True)
            return True
        return super().handle(key, app)

    def render(self, c, app):
        if getattr(app, "cardputer", False) is not True:
            return empty_state(c, "chip", ui_message("Top connector"), ui_message("CardputerZero only"))
        want = scout_route.requested(app.cfg)
        active = session_mode(app)
        ready, setup_reason, mux = self.prerequisites(app)
        c.text((10, TOP), ui_message("Requested: %s") % NAMES[want], font("ui", 10), GOLD, width=W - 20)
        c.text((10, TOP + 15), ui_message("This session: %s") % NAMES[active], font("ui", 9), MUTED, width=W - 20)
        for index, (mode, name) in enumerate(self.CHOICES):
            y = TOP + 30 + index * 18
            if self.index == index:
                c.select(y - 2, 17)
            c.text((12, y), name, font("bold", 11), TEXT)
            if mode == "usb":
                word = ui_message("On") if mux == "usb" else ui_message("Off") if mux == "gpio" else ui_message("Unknown")
            elif mode == "gpio":
                word = ui_message("On") if mux == "gpio" else ui_message("Off") if mux == "usb" else ui_message("Unknown")
            elif mode == "scout":
                word = ui_message("Host prepared") if ready else ui_message("Host setup needed")
            else:
                active_uart = scout_route.effective_uart(app.cfg, boot=getattr(app, "_top_connector_boot", ""))
                if ("node" if app.cfg.get("top_port") == "node" else "gps") != active_uart:
                    word = ui_message("Power cycle needed")
                elif app.cfg.get("top_port") == "node" and not getattr(app, "_top_serial_enabled", False):
                    word = ui_message("Unavailable")
                else:
                    word = ui_message("On") if getattr(app, "_top_serial_enabled", False) else ui_message("Off")
            c.text_right(W - 12, y + 1, word, font("ui", 9), MUTED)
        reason = busy_reason(app)
        if reason:
            detail = reason
        elif getattr(app, "_top_connector_fault", False):
            detail = ui_message("Header routing could not be verified. Header probes are paused; check the host setup.")
        elif want != getattr(app, "_top_connector_effective", "auto"):
            detail = ui_message("Saved for a later power cycle. Current routing stays unchanged.")
        elif self.CHOICES[self.index][0] == "scout" and not ready:
            from quartermaster.ui.scout_gpio import scout_error
            detail = scout_error(setup_reason) if setup_reason else ui_message(
                "Prepare the Companion host profile first. No boot files or firmware are changed here.")
        elif self.CHOICES[self.index][0] == "serial":
            detail = ui_message("C5 Serial uses RX/TX, power and GND. USB can stay on; UART GPS cannot share it.")
        else:
            detail = ui_message("Power off before changing hardware. Settings and GPS preferences stay saved.")
        for row, line in enumerate(c.wrap(detail, W - 20, font("ui", 9))[:2]):
            c.text((10, TOP + 106 + row * 11), line, font("ui", 9), AMBER if reason else MUTED)
