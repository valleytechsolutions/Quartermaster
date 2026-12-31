"""Keep an unconfirmed remembered cap passive during normal app startup.

The durable preference is a privileged owner's decision, not hardware detection.
The app can use independent resources without restoring or probing the header.
Explicit Use this cap activates it; same-boot verified owners stay usable.
"""
from pathlib import Path
import re

from quartermaster.system.language import message as ui_message

_startup_failure = ''
OWNED = ui_message('The selected cap owns the header. Use Switch cap for Scout or LoRa; other header modes need separate setup.')
CONFIRM_FITTED = ui_message('Header paused. Open Switch cap to use a fitted cap. USB radios and USB GPS remain available.')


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


def owns_header():
    """Durable and current-boot owners both retain their claim until released."""
    from quartermaster.system import cap_preference_state, cap_runtime_state
    return cap_preference_state.status() is not None or cap_runtime_state.status() is not None


def setting_reason(key, value):
    """Reject an incompatible preference before any settings or mux writes."""
    allowed = {'top_board': ('standard',), 'top_module': ('none', ''), 'top_usb': (False,),
               'top_port': ('gps',), 'top_connector_mode': ('auto',)}
    if key in allowed and value not in allowed[key] and owns_header():
        return OWNED
    return ''


def configuration_reason(cfg):
    """External settings edits also cannot override a remembered owner."""
    if not owns_header():
        return ''
    for key, default in (('top_board', 'standard'), ('top_module', 'none'), ('top_usb', False),
                         ('top_port', 'gps'), ('top_connector_mode', 'auto')):
        if setting_reason(key, cfg.get(key, default)):
            return ui_message('Saved header settings conflict with the remembered cap. Header use is paused; review Switch cap and Top connector.')
    current = _boot_id()
    for key in ('top_connector_after_boot', 'top_connector_uart_after_boot'):
        value = cfg.get(key, '')
        if value and (not _valid_boot(value) or not _valid_boot(current) or value == current):
            return ui_message('A saved connector change conflicts with the remembered cap. Header use is paused; review its settings.')
    return ''


def header_reason(*, root=Path('/'), owner=0):
    """Return a passive startup blocker; never opens devices or runs a helper."""
    from quartermaster.system import cap_preference_state
    if Path(root) == Path('/') and _startup_failure:
        return _startup_failure
    value = cap_preference_state.status(root=root, owner=owner)
    if value is not None and value.get('startup_restore_needed'):
        return CONFIRM_FITTED
    if value is not None and (value.get('blocked') or value.get('startup_restore_needed') or
                              value.get('preference_pending')):
        return value.get('preference_reason') or ui_message(
            'Remembered cap ownership is not ready. Open Switch cap to check it.')
    return ''


def begin(*, probe=False, cfg=None):
    """Inspect only; a fresh boot waits for an explicit fitted-cap choice.

    Probe is deliberately passive too. It reports the paused header while
    continuing independent USB inventory; no helper is launched here.
    """
    global _startup_failure
    from quartermaster.system import cap_preference_state, cap_profile_client as client
    _startup_failure = configuration_reason(cfg) if cfg is not None else ''
    if _startup_failure:
        return _startup_failure
    value = cap_preference_state.status()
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
    return _startup_failure or header_reason()
