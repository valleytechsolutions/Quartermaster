"""Keep an unconfirmed remembered cap passive during normal app startup.

The durable preference is a privileged owner's decision, not hardware detection.
The app can use independent resources without restoring or probing the header.
Explicit Use this cap activates it; same-boot verified owners stay usable.
"""
from pathlib import Path
import re
from typing import NamedTuple, Optional

from quartermaster.system import sandbox
from quartermaster.system.language import message as ui_message

_startup_failure = ''
OWNED = ui_message('The selected cap owns the header. Use Switch cap for Scout or LoRa; other header modes need separate setup.')
CONFIRM_FITTED = ui_message('Header paused. Open Switch cap to use a fitted cap. USB radios and USB GPS remain available.')
UNVERIFIABLE = ui_message('Cap ownership cannot be verified in this app session. The header stays paused; USB radios and USB GPS remain available.')
# An administrator's Scout approval reserves the header too.
APPROVALS = ('/etc/quartermaster/scout-companion.json', '/etc/quartermaster/scout-gpio.json')

HEADER_DEFAULTS = {'top_board': ('standard',), 'top_module': ('none', ''), 'top_usb': (False,),
                   'top_port': ('gps',), 'top_connector_mode': ('auto',)}


def expected_pause(reason):
    """An inactive header is optional; an uncertain owner is still a failure."""
    return reason == CONFIRM_FITTED


def _valid_boot(value):
    return type(value) is str and re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', value) is not None


def _boot_id():
    try:
        value = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:
        return ''
    return value if _valid_boot(value) else ''


def _hidden(owner, hidden=None):
    """How this check reads file owners: 0 for the strict readers, else the sandbox's overflow ID.

    Decide once, then pass the answer to every record the same check reads. A
    second look that failed would mix the two rules and could skip a record.
    """
    if owner is not None:
        return 0
    return sandbox.hidden_owner() if hidden is None else hidden


def _unverified_preference():
    return dict(preference_enabled=True, remembered_profile=None, startup_restore_needed=False,
                preference_pending=True, preference_reason=UNVERIFIABLE, blocked=True)


def _unverified_runtime():
    return dict(blocked=True, runtime_profile=None, runtime_pending=True, reason=UNVERIFIABLE)


def preference(*, root=Path('/'), owner=None, hidden=None):
    """The remembered cap record. A sandbox can confirm only that there is none."""
    from quartermaster.system import cap_preference_state
    hidden = _hidden(owner, hidden)
    if not hidden:
        return cap_preference_state.status(root=root, owner=owner or 0)
    return None if sandbox.absent(cap_preference_state.DIRECTORY, hidden, root=root) else _unverified_preference()


def runtime(*, root=Path('/'), owner=None, hidden=None):
    """This boot's active cap record. A sandbox can confirm only that there is none."""
    from quartermaster.system import cap_runtime_state
    hidden = _hidden(owner, hidden)
    if not hidden:
        return cap_runtime_state.status(root=root, owner=owner or 0)
    return None if sandbox.absent(cap_runtime_state.DIRECTORY, hidden, root=root) else _unverified_runtime()


class Header(NamedTuple):
    """One complete look at the header's owners: why it is paused, and both cap records."""
    reason: str
    preference: Optional[dict]
    runtime: Optional[dict]


def _sandboxed(hidden, *, root=Path('/')):
    """A sandbox cannot check who wrote a header reservation, so any one keeps the header paused.

    The reason and both records come from the same looks, so they always agree.
    The second pass catches a record that appears during the first. One written
    after both is left to the next check.
    """
    from quartermaster.system import cap_preference_state, cap_runtime_state
    names = (cap_preference_state.DIRECTORY, cap_runtime_state.DIRECTORY, *APPROVALS)
    first, second = ([sandbox.absent(name, hidden, root=root) for name in names] for _ in range(2))
    clear = [a and b for a, b in zip(first, second)]
    return Header('' if all(clear) else UNVERIFIABLE, None if clear[0] else _unverified_preference(),
                  None if clear[1] else _unverified_runtime())


def _paused(value):
    """Why a strictly read preference keeps the header paused, or nothing."""
    if value is not None and value.get('startup_restore_needed'):
        return CONFIRM_FITTED
    if value is not None and (value.get('blocked') or value.get('preference_pending')):
        return value.get('preference_reason') or ui_message(
            'Remembered cap ownership is not ready. Open Switch cap to check it.')
    return ''


def owner_reason(*, hidden=None):
    """Durable and current-boot owners both retain their claim until released."""
    hidden = _hidden(None, hidden)
    if preference(hidden=hidden) is None and runtime(hidden=hidden) is None:
        return ''
    return UNVERIFIABLE if hidden else OWNED


def owns_header():
    return bool(owner_reason())


def setting_reason(key, value):
    """Reject an incompatible preference before any settings or mux writes."""
    return owner_reason() if key in HEADER_DEFAULTS and value not in HEADER_DEFAULTS[key] else ''


def configuration_reason(cfg, *, hidden=None, owned=None):
    """External settings edits also cannot override a remembered owner."""
    hidden = _hidden(None, hidden)
    owned = owner_reason(hidden=hidden) if owned is None else owned
    if hidden or not owned:
        return owned  # A sandbox cannot tell what an existing record remembers.
    for key, default in (('top_board', 'standard'), ('top_module', 'none'), ('top_usb', False),
                         ('top_port', 'gps'), ('top_connector_mode', 'auto')):
        if cfg.get(key, default) not in HEADER_DEFAULTS[key]:
            return ui_message('Saved header settings conflict with the remembered cap. Header use is paused; review Switch cap and Top connector.')
    current = _boot_id()
    for key in ('top_connector_after_boot', 'top_connector_uart_after_boot'):
        value = cfg.get(key, '')
        if value and (not _valid_boot(value) or not _valid_boot(current) or value == current):
            return ui_message('A saved connector change conflicts with the remembered cap. Header use is paused; review its settings.')
    return ''


def header_reason(*, root=Path('/'), owner=None, seen=None):
    """Return a passive startup blocker; never opens devices or runs a helper."""
    if Path(root) == Path('/') and _startup_failure:
        return _startup_failure
    if seen is not None:
        return seen.reason
    hidden = _hidden(owner)
    return _sandboxed(hidden, root=root).reason if hidden else _paused(preference(root=root, owner=owner, hidden=0))


def inspect(cfg=None):
    """Read everything one admission decision needs, with a single answer about hidden owners.

    The reason is taken from the records returned with it, never from another
    read. Nothing is kept between calls: a record may appear while the app runs.
    """
    hidden = _hidden(None)
    if hidden:
        seen = _sandboxed(hidden)
    else:
        value = preference(hidden=0)
        seen = Header(_paused(value), value, runtime(hidden=0))
    owned = '' if seen.preference is None and seen.runtime is None else UNVERIFIABLE if hidden else OWNED
    reason = configuration_reason(cfg, hidden=hidden, owned=owned) if cfg is not None else ''
    return seen._replace(reason=reason or header_reason(seen=seen))


def begin(*, probe=False, cfg=None):
    """Inspect only; a fresh boot waits for an explicit fitted-cap choice.

    Probe is deliberately passive too. It reports the paused header while
    continuing independent USB inventory; no helper is launched here.
    """
    global _startup_failure
    from quartermaster.system import cap_profile_client as client
    hidden = _hidden(None)
    if hidden:
        _startup_failure = _sandboxed(hidden).reason  # Any doubt here lasts for this session.
        return _startup_failure
    _startup_failure = configuration_reason(cfg, hidden=0) if cfg is not None else ''
    if _startup_failure:
        return _startup_failure
    value = preference(hidden=0)
    if value is None:
        return ''
    # A result belongs to the immediately preceding explicit operation. A
    # timeout is not proof of failure, even if its owner later finishes.
    previous = client.pending_notice()
    if previous is not None and (previous.get('blocked') or previous.get('outcome_uncertain')):
        _startup_failure = previous.get('reason') or ui_message(
            'Cap startup was interrupted. Header use is paused; open Switch cap.')
    elif value.get('startup_restore_needed'):
        _startup_failure = CONFIRM_FITTED
    return _startup_failure or _paused(value) or header_reason(owner=0)
