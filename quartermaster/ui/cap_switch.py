"""Activate an already fitted cap through the checked runtime owner."""

from quartermaster.system.language import message as ui_message
from quartermaster.ui.gfx import AMBER, GOLD, GREEN, MUTED, TEXT, W, font
from quartermaster.ui.screens.base import ListMixin, Screen, TOP, empty_state
from quartermaster.ui.top_connector import busy_reason


NAMES = {"scout": ui_message("Scout Cap"), "lora": ui_message("LoRa Cap")}
UNAVAILABLE = ui_message("Cap profile check unavailable. No changes made.")


class CapSwitch(Screen, ListMixin):
    """Request an app-close handoff to the fixed, privileged profile helper."""

    title = ui_message("SWITCH CAP")
    refresh = 1.0
    CHOICES = ("scout", "lora")

    def __init__(self, target=None, *, result=None):
        self.index = self.CHOICES.index(target) if target in self.CHOICES else 0
        self.top = 0
        # A live status refresh must not erase the outcome of the last request.
        self.result = dict(result) if result is not None else None

    def status(self, app, *, refresh=False):
        read = getattr(app, "cap_profile_status", None)
        if getattr(app, "cardputer", False) is not True or not callable(read):
            return {"can_prepare": False, "blocked": True, "reason": UNAVAILABLE}
        try:
            result = read(refresh=refresh)
        except (OSError, ValueError, TypeError):
            return {"can_prepare": False, "blocked": True, "reason": UNAVAILABLE}
        return result if isinstance(result, dict) else {
            "can_prepare": False, "blocked": True, "reason": UNAVAILABLE}

    def hints(self, app):
        if getattr(app, "cardputer", False) is not True:
            return super().hints(app)
        action = ui_message("Continue") if self.index == len(self.CHOICES) else ui_message("Use this cap")
        return [("OK", action), ("R", ui_message("Check")),
                ("F/X", ui_message("Choose")), ("Esc", ui_message("Back"))]

    def inactive(self, app, status):
        """Navigation cannot release a running or uncertain header owner."""
        from quartermaster.system import cap_startup
        return (cap_startup.expected_pause(getattr(app, '_cap_startup_reason', ''))
                and status.get('startup_restore_needed') is True
                and status.get('preference_enabled') is True
                and status.get('runtime_profile') is None
                and not status.get('runtime_pending') and not status.get('preference_pending')
                and not (self.result and (self.result.get('blocked') or self.result.get('outcome_uncertain'))))

    def choices(self, app, status):
        return self.CHOICES + (('none',) if self.inactive(app, status) else ())

    def blocked(self, app, status):
        reason = busy_reason(app)
        if reason:
            return reason
        eligible = status.get("can_remember", status.get("can_activate")) is True
        if not eligible or status.get("runtime_supported") is not True or \
                status.get("blocked") and status.get("can_remember") is not True:
            return status.get("preference_reason") or status.get("runtime_reason") or status.get("reason") or UNAVAILABLE
        return ""

    def activate(self, app, target):
        """Recheck after the confirmation; another activity may have begun."""
        status = self.status(app, refresh=True)
        reason = self.blocked(app, status)
        if reason:
            app.toast(reason, AMBER, 6)
            return
        request = getattr(app, "cap_profile_request", None)
        if not callable(request):
            app.toast(UNAVAILABLE, AMBER, 6)
            return
        request(target)

    def handle(self, key, app):
        if getattr(app, "cardputer", False) is not True:
            return super().handle(key, app)
        if not key.repeat and key == 'ENTER' and self.index == len(self.CHOICES):
            if self.inactive(app, self.status(app, refresh=True)):
                app.home()
                app.toast(ui_message("Header remains paused; remembered cap unchanged"), GOLD, 6)
            else:
                app.toast(ui_message("Header state changed. Check before continuing."), AMBER, 6)
            return True
        status = self.status(app)
        choices = self.choices(app, status)
        self.clamp(len(choices), len(choices))
        if self.move(key, len(choices), len(choices)):
            return True
        if not key.repeat and key == "R":
            self.status(app, refresh=True)
            app.dirty = True
            return True
        if not key.repeat and key == "ENTER":
            target = choices[self.index]
            status = self.status(app, refresh=True)
            reason = self.blocked(app, status)
            if reason:
                app.toast(reason, AMBER, 6)
            elif status.get("active_profile") == target and status.get("remembered_profile") == target \
                    and status.get("preference_enabled") and not status.get("runtime_pending") \
                    and not status.get("preference_pending") and not status.get("startup_restore_needed") \
                    and not getattr(app, '_cap_startup_reason', ''):
                app.toast(ui_message("This cap is active and remembered. Check its connection separately."),
                          GOLD, 6)
            else:
                # Keep the complete consequence visible in the four-line dialog.
                app.confirm(ui_message("Use %s?") % NAMES[target],
                            ui_message("Cap must already be fitted. App restarts; no system reboot. Remembers this cap. Settings stay unchanged. "
                                       "Power off before changing hardware."),
                            ui_message("Use this cap"), lambda: self.activate(app, target))
            return True
        return super().handle(key, app)

    def render(self, c, app):
        if getattr(app, "cardputer", False) is not True:
            return empty_state(c, "chip", ui_message("Cap switching unavailable"), ui_message("CardputerZero only"))
        status = self.status(app)
        inactive = self.inactive(app, status)
        active = None if inactive else status.get("active_profile")
        prepared = status.get("remembered_profile") if status.get("preference_enabled") else status.get("prepared_profile")
        selection_label = ui_message("Remembered cap") if status.get("preference_enabled") else ui_message("Next boot")
        for index, (label, profile) in enumerate(((ui_message("Host now"), active),
                                                (selection_label, prepared))):
            y = TOP + index * 15
            c.text((10, y), label, font("ui", 10), MUTED)
            label_value = ui_message("Paused") if index == 0 and inactive else NAMES.get(profile, ui_message("Not verified"))
            c.text((110, y), label_value, font("bold", 10),
                   GOLD if index and status.get("pending") else TEXT, width=W - 120)
        choices = self.choices(app, status)
        self.clamp(len(choices), len(choices))
        row_height = 19 if inactive else 24
        for index, target in enumerate(choices):
            y = TOP + 34 + index * row_height
            if self.index == index:
                c.select(y - 2, row_height - 1)
            name = ui_message("Continue without cap") if target == 'none' else NAMES[target]
            c.text((12, y + 2), name, font("bold", 11 if inactive else 12), TEXT)
            intended = status.get("intended_profile") or status.get("remembered_profile") or status.get("runtime_profile")
            badge = (ui_message("Unfinished") if target == intended and
                     (status.get("runtime_pending") or status.get("preference_pending")) else
                     ui_message("Active") if target == active else "")
            c.text_right(W - 12, y + 4, badge, font("ui", 9), GOLD if status.get("pending") else GREEN)
        reason = self.blocked(app, status)
        if self.result is not None and self.result.get('code') == 'cap_confirmation':
            detail, color = self.result['reason'], GOLD
        elif self.result is not None:
            target = self.result.get("requested_profile") or self.result.get("intended_profile") or self.result.get("prepared_profile")
            detail = ui_message("Last %s request: %s") % (NAMES.get(target, ui_message("cap")), self.result.get("reason") or UNAVAILABLE)
            color = AMBER if self.result.get("blocked") or self.result.get("transaction_pending") else GOLD
        elif reason:
            detail, color = reason, AMBER
        elif inactive:
            detail, color = ui_message("Header stays paused until Use this cap. USB radios and USB GPS remain available."), MUTED
        elif status.get("runtime_pending"):
            detail, color = status.get("runtime_reason") or ui_message("Activation was interrupted. Check the host status before retrying."), AMBER
        elif status.get("active_profile") in self.CHOICES:
            detail = status.get("preference_reason") or status.get("runtime_reason") or ui_message(
                "Use this cap activates and remembers the fitted cap. The app restarts; no extra system reboot.")
            color = MUTED
        else:
            detail, color = status.get("runtime_reason") or status.get("reason") or UNAVAILABLE, MUTED
        for index, line in enumerate(c.wrap(detail, W - 20, font("ui", 9))[:3]):
            c.text((10, TOP + (94 if inactive else 91) + index * 12), line, font("ui", 9), color)
