"""Explicit managed GPIO connection for the reviewed experimental Scout profile.

The normal application requires an administrator-enabled host profile. Merely
rendering this page never opens a port, changes boot configuration or modifies GPS.
"""

import threading
import time
import math

from quartermaster.system.language import message as ui_message
from quartermaster.nodes.scout_managed import FirmwareProfile, ScoutConnector
from quartermaster.nodes.scout_companion import CompanionProfile, CompanionConnector
from quartermaster.ui import scout_gpio
from quartermaster.ui.gfx import AMBER, GOLD, MUTED, TEXT, W, font
from quartermaster.ui.screens.base import TOP, Screen, empty_state


_RESETS = {
    0: ui_message("Unknown"), 1: ui_message("Power on"), 2: ui_message("External"), 3: ui_message("Software"), 4: ui_message("Panic"),
    5: ui_message("IRQ watchdog"), 6: ui_message("Task watchdog"), 7: ui_message("Watchdog"), 8: ui_message("Wake"),
    9: ui_message("Brownout"), 10: "SDIO", 11: "USB", 12: "JTAG", 13: "eFuse",
    14: ui_message("Power glitch"), 15: ui_message("CPU lockup"),
}
_FAILURES = {
    "clock-timeout": ui_message("UART clock check timed out"), "host-check": ui_message("Host check failed"),
    "write-timeout": ui_message("Serial write timed out"), "write-interrupted": ui_message("Serial write interrupted"),
    "reply-timeout": ui_message("Reply timed out"), "invalid-reply": ui_message("Invalid reply"),
    "reply-interrupted": ui_message("Reply interrupted"),
    "session-limit": ui_message("Session limit reached"),
}
_EXPLICIT_ERRORS = frozenset((
    "Finishing the previous Scout check",
    "This node is already connected on USB",
    "Scout experimental transport is not enabled and accepted",
    "Scout experimental connection is already open",
    "Scout automatic recovery is still finishing",
    "Stop and save the current activity before recovering Scout",
    "Scout experimental identity is incomplete",
    "Scout connection was cancelled",
    "This node is already connected or the node limit is reached",
))
_HOST_ERRORS = frozenset((
    "Scout GPIO link is not configured.", "CardputerZero only", "CardputerZero model not verified",
    "Top connector GPIO switch driver is not verified", "Top connector GPIO switch is not binary",
    "Top connector GPIO switch has an active or unknown trigger", "Top connector GPIO switch state is not verified",
    "Scout power is off", "FLOW2 UART still owns the Scout pins", "FLOW2 UART module is loaded",
    "FLOW2 UART remains enabled in device tree", "FLOW2 UART driver is bound",
    "Display SPI chip select still reserves BCM7", "Secondary SPI chip select must already be disabled",
    "Second SPI device is active",
))


def available(app):
    profile = getattr(app, "_scout_profile", None)
    from quartermaster.nodes.scout_route import gpio_allowed
    if not scout_gpio.supported(app) or not gpio_allowed(app):
        return False
    if type(profile) is CompanionProfile:
        return CompanionConnector(cardputer=True, enabled=True, profile=profile).available()
    if profile is None and scout_gpio.companion_ready_to_enable(app):
        return True
    return isinstance(profile, FirmwareProfile) and \
        ScoutConnector(cardputer=True, enabled=True, profile=profile).available()


def busy(app):
    worker = getattr(app, "_scout_link_worker", None)
    return worker is not None and worker.is_alive()


def _cancelled_text(app, *, compact=False):
    text = ui_message("Check cancelled") if compact else ui_message("Scout connection was cancelled")
    if scout_gpio.recovery_required(app):
        detail = ui_message("Recovery required. No automatic retry.") if compact else \
            ui_message("Scout link needs recovery before reconnecting.")
        text = str(text) + " · " + str(detail)
    return text


def _format_error(error):
    if not error:
        return ""
    from quartermaster.ui.screens.nodes import node_status
    return node_status(scout_gpio.scout_error(error))


class ScoutLink(Screen):
    title = ui_message("SCOUT CAP")
    refresh = .5

    def __init__(self):
        self.worker = None
        self.connector = None
        self.cancel = threading.Event()
        self.error = ""
        self.recovering = False

    def hints(self, app):
        if self.worker:
            return [("Esc", ui_message("Cancel"))]
        recovery = scout_gpio.recovery_required(app)
        if available(app) and not scout_gpio.blocked(app, recovery=recovery, allow_preempt_auto=True):
            return [("OK", ui_message("Recover C5") if recovery else ui_message("Connect C5")),
                    ("Esc", ui_message("Back"))]
        return super().hints(app)

    def handle(self, key, app):
        if key == "ENTER" and not key.repeat:
            self.start(app)
            return True
        return super().handle(key, app)

    def start(self, app):
        recovery = scout_gpio.recovery_required(app)
        if app.screen is not self or self.worker or self.cancel.is_set() or \
                not available(app) or scout_gpio.blocked(app, recovery=recovery, allow_preempt_auto=True):
            return
        self.error = ""
        self.recovering = recovery
        enabling = getattr(app, "_scout_profile", None) is None and scout_gpio.companion_ready_to_enable(app)
        prev_auto = app.cancel_scout_auto(disconnect_stale=True) if hasattr(app, "cancel_scout_auto") else None
        active_profile = CompanionProfile(accepted=True, require_obsclock=True) if enabling else app._scout_profile
        connector_type = CompanionConnector if type(active_profile) is CompanionProfile else ScoutConnector
        connector = connector_type(cardputer=True, enabled=True, profile=active_profile,
                                   cancelled=self.cancel.is_set, scan_band=app.cfg.get("scout_scan_band", "5"),
                                   rails=getattr(app.gps, "rails", None), recovery=recovery)
        self.connector = connector

        def finish(node_id, error):
            if self.cancel.is_set():
                latest = getattr(app, "_scout_link_worker", None) is self.worker
                self.worker = None
                if app.running and latest and (not isinstance(app.screen, ScoutLink) or app.screen is self):
                    detail = _cancelled_text(app, compact=True) if not error or error == "Scout connection was cancelled" else \
                        _format_error(error)
                    app.toast(detail, AMBER, 5)
                return
            self.worker = None
            self.error = error
            app._scout_gpio_presence = None
            app._scout_companion_host = None
            app._scout_companion_marker = None
            app.dirty = True
            if node_id:
                if enabling:
                    prev_enabled = app.cfg.get("scout_companion_enabled")
                    app.cfg["scout_companion_enabled"] = True
                    if app.save():
                        app._scout_profile = CompanionProfile(accepted=True, require_obsclock=True)
                        if hasattr(app, "reserve_companion_top"):
                            app.reserve_companion_top()
                        else:
                            app.companion_top_reserved = True
                    else:
                        app.cfg["scout_companion_enabled"] = prev_enabled
                        app.nodes.disconnect_scout()
                        return
                added = True
                if type(getattr(app, "_scout_profile", None)) is CompanionProfile:
                    info = app.nodes.node(node_id)
                    if info.get("connected") and not info.get("configured") and not info.get("error"):
                        from quartermaster.ui.screens.nodes import saved_name
                        added = app.add_node(node_id, saved_name(info))
                # Use the same identity review and add/settings flow as USB nodes.
                app.pop()
                app.open_nodes(node_id)
                if added:
                    app.toast(ui_message("Scout C5 recovered through the top connector") if recovery else
                              ui_message("Scout C5 connected through the top connector"), GOLD, 5)

        def run():
            node_id, error = None, ""
            try:
                if prev_auto is not None and prev_auto.is_alive():
                    prev_auto.join(5.0)
                    if prev_auto.is_alive():
                        raise OSError("Finishing the previous Scout check")
                if getattr(app, "_scout_auto_connected", False) or (
                        hasattr(app.nodes, "scout_top_connected") and app.nodes.scout_top_connected()):
                    app._scout_auto_connected = False
                    app.nodes.disconnect_scout()
                if self.cancel.is_set():
                    error = "Scout connection was cancelled"
                    return
                node_id = app.nodes.connect_scout(connector)
            except Exception as exc:
                explicit = str(exc) if str(exc) in _EXPLICIT_ERRORS else ""
                error = connector.error or explicit or ui_message("Could not connect the Scout C5; GPS is unchanged")
            finally:
                if self.cancel.is_set():
                    app.nodes.disconnect_scout()
                app.call_soon(lambda: finish(node_id, error))

        self.worker = threading.Thread(target=run, name="scout-gpio-connect", daemon=True)
        app._scout_link_worker = self.worker
        app._scout_gpio_workers = scout_gpio.active_checks(app) + [(self.worker, self.cancel)]
        self.worker.start()
        app.dirty = True

    def closed(self, app):
        if self.worker is not None:
            self.cancel.set()
            app.nodes.disconnect_scout()
            self.worker.join(.35)

    def render(self, c, app):
        if not available(app):
            return empty_state(c, "chip", ui_message("Scout connection unavailable"), ui_message("Enable Scout GPIO setup first"))
        c.text((10, TOP + 2), ui_message("Scout Cap · Top connector"), font("bold", 12), TEXT)
        gps, color = scout_gpio.gps_status(app)
        c.text((10, TOP + 28), ui_message("Host GPS"), font("ui", 10), MUTED)
        c.text((95, TOP + 28), gps, font("bold", 10), color)
        c.text((10, TOP + 48), ui_message("C5 link"), font("ui", 10), MUTED)
        interrupted = scout_gpio.recovery_required(app)
        automatic = scout_gpio.recovery_view(app) if not self.worker else None
        progress = self.connector.progress_snapshot() if self.worker and self.connector is not None else {}
        remaining = progress.get("remaining_seconds")
        waiting = self.recovering and progress.get("phase") == "waiting" and remaining != 0
        if automatic:
            word = automatic["word"]
            if automatic["state"] == "waiting" and automatic.get("remaining_seconds"):
                word = str(word) + " %ds" % automatic["remaining_seconds"]
        elif self.worker:
            if waiting:
                word = ui_message("Recovering…")
            elif progress.get("phase") == "preparing":
                word = ui_message("Checking…")
            else:
                word = ui_message("Connecting…")
            if waiting and remaining is not None:
                word = str(word) + " %ds" % remaining
        else:
            word = ui_message("Interrupted") if interrupted else ui_message("Not connected")
        c.text((95, TOP + 48), word, font("bold", 10), automatic["color"] if automatic else AMBER if interrupted else GOLD,
               width=W - 105)
        if automatic:
            detail = automatic["detail"]
        elif self.worker:
            detail = (ui_message("Waiting for the old C5 session to expire. Recovery takes about 32 seconds.")
                      if waiting else ui_message("Verifying the installed node firmware. GPS keeps running."))
        else:
            detail = scout_gpio.blocked(app, recovery=interrupted, allow_preempt_auto=True) or (
                ui_message("Press OK to recover the C5 connection. GPS keeps running.") if interrupted else
                ui_message("Press OK to connect the reviewed node firmware."))
        if self.error and not automatic:
            detail = _format_error(self.error) or detail
        if not automatic and self.error == "Scout connection was cancelled" and interrupted:
            detail = _cancelled_text(app)
        for index, line in enumerate(c.wrap(detail, W - 20, font("ui", 10))[:3]):
            c.text((10, TOP + 73 + index * 13), line, font("ui", 10), AMBER if interrupted or self.error else MUTED)
        companion = type(app._scout_profile) is CompanionProfile or (
            app._scout_profile is None and scout_gpio.companion_ready_to_enable(app))
        footer = ui_message("Pingequa Companion · test profile") if companion else \
            ui_message("Saved node settings are unchanged.") if interrupted else ui_message("Factory firmware needs a separate status check.")
        c.text((10, TOP + 117), footer, font("ui", 9), MUTED)


class ScoutHelp(Screen):
    title = ui_message("SCOUT CAP")
    DETAILS = (
        ui_message("Keep Scout seated with its USB socket empty."),
        ui_message("GPIO link checks host readiness without changing pins."),
        ui_message("Use supported Companion 0.4.1 or newer for this GPIO link."),
        ui_message("Use Connect C5 or Recover C5 only when offered."),
        ui_message("Scanner uses the selected bands and Bluetooth. Hub relays nodes."),
    )

    @staticmethod
    def legacy_gpio(app):
        from quartermaster.ui.scout_usb import current_companion
        return (scout_gpio.supported(app) and getattr(app, "_scout_profile", None) is None and
                scout_gpio.factory_bands_available(app) and not current_companion(app) and
                not app.nodes.scout_top_connected())

    def hints(self, app):
        if scout_gpio.supported(app):
            from quartermaster.ui.scout_usb import current_companion
            if not current_companion(app):
                legacy = [("G", ui_message("Legacy GPIO check"))] if self.legacy_gpio(app) else []
                return [*legacy, ("U", ui_message("Legacy USB check")), ("Esc", ui_message("Back"))]
        return super().hints(app)

    def handle(self, key, app):
        if key == "G" and not key.repeat and self.legacy_gpio(app):
            app.push(scout_gpio.ScoutGPIO())
            return True
        if key == "U" and not key.repeat and scout_gpio.supported(app):
            from quartermaster.ui.scout_usb import ScoutUSB
            app.push(ScoutUSB())
            return True
        return super().handle(key, app)

    def render(self, c, app):
        if not scout_gpio.supported(app):
            return empty_state(c, "chip", ui_message("Scout link unavailable"), ui_message("CardputerZero only"))
        c.text((10, TOP + 1), ui_message("Troubleshooting"), font("bold", 12), TEXT)
        y = TOP + 22
        for text in self.DETAILS:
            for line in c.wrap(text, W - 20, font("ui", 9)):
                c.text((10, y), line, font("ui", 9), MUTED)
                y += 12
            y += 3


class ScoutLinkStatus(Screen):
    title = ui_message("SCOUT GPIO LINK")
    refresh = .5

    def __init__(self, node_id=None):
        self.node_id = node_id
        self.checked_at = None
        self.host_result = None
        self.show_check = False

    def node(self, app):
        return app.nodes.node(self.node_id) if self.node_id else {}

    def host_check(self, app, *, refresh=False):
        """Inspect host prerequisites only; never open or recover a radio."""
        now = time.monotonic()
        if not refresh and self.checked_at is not None and 0 <= now - self.checked_at < 5:
            return self.host_result
        profile = getattr(app, "_scout_profile", None)
        if isinstance(profile, FirmwareProfile):
            ready = scout_gpio._flow_configured(app) and available(app)
            reason = "" if ready else "Scout GPIO link is not configured."
        else:
            from quartermaster.nodes.scout_companion_profile import host_ready
            try:
                ready, reason = host_ready(cardputer=getattr(app, "cardputer", False) is True)
            except (OSError, ValueError):
                ready, reason = False, ""
        from quartermaster.nodes.scout_route import gpio_allowed
        ready = ready is True
        if reason == "Top connector USB mux must already be disabled":
            reason = ui_message("Header USB is enabled. Scout GPIO cannot connect in this mode.")
        elif reason == "FLOW2 profile is configured":
            reason = ui_message("Legacy Scout GPIO profile is configured.")
        elif type(reason) is str and reason in _HOST_ERRORS:
            reason = scout_gpio.scout_error(reason)
        elif not ready or reason:
            ready, reason = False, ui_message("Host check unavailable. Review the Scout GPIO setup.")
        if ready and not gpio_allowed(app):
            ready, reason = False, ui_message("Scout GPIO is not the active connector mode.")
        self.checked_at = now
        self.host_result = bool(ready), reason
        return self.host_result

    def connection_action(self, app):
        node = self.node(app)
        if not scout_gpio.supported(app) or busy(app) or node.get("wireless"):
            return None
        recovery = scout_gpio.recovery_required(app, node or None)
        # A status check on a live link must never call ScoutLink.start(), which
        # deliberately replaces an existing connection during explicit recovery.
        if node.get("connected") and not recovery:
            return None
        from quartermaster.nodes.esp32 import IDENTITY_REVIEW, IDENTITY_SAVE_FAILED, IDENTITY_SAVING
        if node.get("error") in (IDENTITY_REVIEW, IDENTITY_SAVE_FAILED, IDENTITY_SAVING):
            return None
        expected = getattr(getattr(app, "_scout_profile", None), "expected_factory_id", None)
        if self.node_id and (node.get("board") != "scout-c5" or expected and expected != self.node_id):
            return None
        if any(other.get("connected") and other.get("id") != self.node_id
               for other in scout_gpio.scout_nodes(app)):
            return None
        if (not self.host_check(app)[0] or not available(app) or
                scout_gpio.blocked(app, recovery=recovery, allow_preempt_auto=True)):
            return None
        return ui_message("Recover C5") if recovery else ui_message("Connect C5")

    def hints(self, app):
        if not scout_gpio.supported(app):
            return super().hints(app)
        action = self.connection_action(app)
        return ([('OK', action)] if action else []) + [("R", ui_message("Check GPIO")),
                                                     ("S", ui_message("Switch cap")), ("Esc", ui_message("Back"))]

    def handle(self, key, app):
        if not key.repeat and scout_gpio.supported(app):
            if key == "S":
                from quartermaster.ui.cap_switch import CapSwitch
                app.push(CapSwitch("scout"))
                return True
            if key == "R":
                self.host_check(app, refresh=True)
                self.show_check = True
                return True
            if key == "ENTER":
                # Recheck on the explicit action in case the host changed since
                # the page was drawn. The actual connector repeats its preflight.
                self.host_check(app, refresh=True)
                if self.connection_action(app):
                    app.push(ScoutLink())
                return True
        return super().handle(key, app)

    def render_check(self, c, app, node):
        ready, reason = self.host_check(app)
        gps, gps_color = scout_gpio.gps_status(app)
        usb = node.get("connected") and not node.get("transport", "").startswith("scout-gpio-")
        if usb:
            reason = ui_message("Scout is connected by USB. GPIO has not been verified.")
        sampled = (node.get("transport_status") or {}).get("sampled_at")
        fresh = type(sampled) in (int, float) and math.isfinite(sampled) and 0 <= time.monotonic() - sampled <= 5
        automatic = scout_gpio.recovery_view(app, node or None)
        interrupted = scout_gpio.recovery_required(app, node or None)
        link = ui_message("Not connected")
        if usb:
            link = ui_message("USB connection")
        elif automatic:
            link = automatic["word"]
        elif interrupted:
            link = ui_message("Interrupted")
        elif node.get("connected"):
            link = ui_message("Live") if fresh else ui_message("Waiting for status")
        c.text((10, TOP + 2), ui_message("Scout Cap · GPIO link"), font("bold", 12), TEXT)
        rows = ((ui_message("Host GPS"), gps, gps_color),
                (ui_message("C5 link"), link, MUTED),
                (ui_message("Host check"), ui_message("Ready") if ready else ui_message("Unavailable"), GOLD if ready else AMBER))
        for index, (label, value, color) in enumerate(rows):
            y = TOP + 25 + index * 17
            c.text((10, y), label, font("ui", 10), MUTED)
            c.text((98, y), value, font("bold", 10), color, width=W - 108)
        action = self.connection_action(app)
        expected = getattr(getattr(app, "_scout_profile", None), "expected_factory_id", None)
        identity_ok = (not node.get("wireless") and node.get("board") == "scout-c5" and
                       (expected is None or expected == node.get("id")))
        live = (ready and fresh and node.get("connected") and not usb and identity_ok and
                not node.get("error") and not interrupted and
                (not automatic or automatic.get("state") == "connected"))
        blocker = "" if reason else scout_gpio.blocked(app, recovery=interrupted, allow_preempt_auto=True)
        # Only activity-only connection blockers are irrelevant to this verified
        # live link. A worker or another owner can still require attention.
        if live and blocker in (ui_message("Stop the wardrive first"), ui_message("Stop Recon first")):
            blocker = ""
        detail = reason or blocker or (
            automatic["detail"] if automatic and not live else
            ui_message("Scout link needs recovery before reconnecting.") if interrupted else
            _format_error(node.get("error")) or (
            ui_message("Scout link unavailable") if node.get("connected") and not identity_ok else
            ui_message("The existing Scout connection is unchanged.") if live else
            ui_message("Waiting for status") if node.get("connected") else
            ui_message("Press OK to connect the reviewed node firmware.") if action else
            ui_message("Enable Scout GPIO setup first")))
        for index, line in enumerate(c.wrap(detail, W - 20, font("ui", 10))[:3]):
            c.text((10, TOP + 79 + index * 12), line, font("ui", 10), MUTED if ready else AMBER)
        c.text((10, TOP + 119), ui_message("This check does not change pins or connect the C5."), font("ui", 9), MUTED,
               width=W - 20)

    def render(self, c, app):
        if not scout_gpio.supported(app):
            return empty_state(c, "chip", ui_message("Scout link unavailable"), ui_message("CardputerZero only"))
        node = self.node(app)
        status = node.get("transport_status") or {}
        sampled = status.get("sampled_at")
        interrupted = scout_gpio.recovery_required(app, node)
        automatic = scout_gpio.recovery_view(app, node)
        if self.show_check or not interrupted and not automatic and (
                not node.get("connected") or not node.get("transport", "").startswith("scout-gpio-")):
            return self.render_check(c, app, node)
        current = (not interrupted and node.get("connected") and type(sampled) in (int, float) and
                   math.isfinite(sampled) and 0 <= time.monotonic() - sampled <= 5)
        current = current and not (automatic and automatic["state"] in ("waiting", "recovering", "failed", "cancelled"))
        heading = automatic["word"] if automatic else ui_message("Connection interrupted") if interrupted else ui_message("Top connector · ") + (ui_message("Live") if current else ui_message("Waiting for status"))
        if automatic and automatic["state"] == "waiting" and automatic.get("remaining_seconds"):
            heading = str(heading) + " %ds" % automatic["remaining_seconds"]
        c.text((10, TOP + 1), heading, font("bold", 11), automatic["color"] if automatic else AMBER if interrupted else GOLD if current else MUTED,
               width=W - 20)
        reason = status.get("reset_reason")
        if current and type(reason) is int:
            c.text_right(W - 12, TOP + 2, ui_message("Last boot · ") + _RESETS.get(reason, ui_message("Unknown")), font("ui", 9), MUTED)
        rows = ((ui_message("Pending replies"), status.get("queued")),
                (ui_message("Queue retries · power cycle"), status.get("capacity_refusals")),
                (ui_message("Abandoned · power cycle"), status.get("abandoned")),
                (ui_message("Invalid · power cycle"), status.get("invalid")),
                (ui_message("Unplaced · this connection"), status.get("unplaced")),
                (ui_message("Rejected · this connection"), status.get("rejected")))
        companion = node.get("transport") == "scout-gpio-sync2w-v1"
        if companion:
            rows = ((ui_message("Pending replies"), status.get("queued")),
                    (ui_message("Received records"), status.get("received")),
                    (ui_message("Data frames"), status.get("uplink_data_frames")),
                    (ui_message("CRC retries"), status.get("uplink_crc_retries")),
                    (ui_message("Unplaced · this connection"), status.get("unplaced")),
                    (ui_message("Rejected · this connection"), status.get("rejected")))
        for index, (label, value) in enumerate(rows):
            y = TOP + 22 + index * 14
            c.text((10, y), label, font("ui", 10), MUTED)
            c.text_right(W - 12, y, "—" if value is None else "{:,}".format(value), font("mono", 10), TEXT)
        c.text((10, TOP + 106), automatic["detail"] if automatic else ui_message("Recovery required. No automatic retry.") if interrupted else
               ui_message("Unplaced records have no verified GPS time.") if companion else
               ui_message("Queue retries are not a lost-record count."), font("ui", 9), AMBER if interrupted else MUTED, width=W - 20)
        failure = _FAILURES.get(status.get("failure_reason")) if interrupted else None
        c.text((10, TOP + 119), ui_message("Last fault · ") + failure if failure else
               ui_message("Counters show the last verified status.") if interrupted and sampled is not None else
               ui_message("No cached status is available.") if interrupted else
               ui_message("Counters show the last verified status.") if companion else
               ui_message("Unplaced records have no verified GPS time."), font("ui", 9), MUTED)
