"""A read-only GPIO check describes the existing link during activity."""

from types import SimpleNamespace

import pytest

from quartermaster.ui import scout_gpio, scout_link
from quartermaster.ui.gfx import Canvas, GREEN


ONE, OTHER = "001122334455", "66778899aabb"
UNCHANGED = "The existing Scout connection is unchanged."


@pytest.fixture
def check(monkeypatch):
    node = dict(id=ONE, board="scout-c5", connected=True, wireless=False, hub=False,
                error="", transport="scout-gpio-sync2w-v1", transport_status={"sampled_at": 100.0})
    state = dict(ready=True, reason="", interrupted=False, automatic=None,
                 blocked="Stop the wardrive first", action=None)
    app = SimpleNamespace(_scout_profile=SimpleNamespace(expected_factory_id=ONE))
    page = scout_link.ScoutLinkStatus(ONE)
    monkeypatch.setattr(scout_link.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(page, "host_check", lambda app: (state["ready"], state["reason"]))
    monkeypatch.setattr(page, "connection_action", lambda app: state["action"])
    monkeypatch.setattr(scout_gpio, "gps_status", lambda app: ("Locked", GREEN))
    monkeypatch.setattr(scout_gpio, "recovery_required", lambda *a, **kw: state["interrupted"])
    monkeypatch.setattr(scout_gpio, "recovery_view", lambda *a, **kw: state["automatic"])
    blockers = []

    def blocked(*args, **kwargs):
        blockers.append(kwargs)
        return state["blocked"]

    monkeypatch.setattr(scout_gpio, "blocked", blocked)

    def render():
        canvas, drawn = Canvas(), []
        text = canvas.text

        def capture(point, value, *args, **kwargs):
            drawn.append(str(value))
            return text(point, value, *args, **kwargs)

        monkeypatch.setattr(canvas, "text", capture)
        page.render_check(canvas, app, node)
        return " ".join(" ".join(drawn).split())

    return node, state, render, blockers


@pytest.mark.parametrize("hub", [False, True])
@pytest.mark.parametrize("activity", ["Stop the wardrive first", "Stop Recon first"])
@pytest.mark.parametrize("restored", [False, True])
def test_live_scanner_or_hub_keeps_healthy_explanation_during_activity(check, hub, activity, restored):
    node, state, render, blockers = check
    node["hub"] = hub
    state["blocked"] = activity
    if restored:
        state["automatic"] = {"state": "connected", "word": "Resumed"}
    text = render()
    assert UNCHANGED in text and activity not in text
    assert ("Resumed" if restored else "Live") in text
    assert "Locked" in text and "Ready" in text
    assert blockers == [{"recovery": False, "allow_preempt_auto": True}]


@pytest.mark.parametrize("case,label", [
    ("disconnected", "Not connected"), ("stale", "Waiting for status"),
    ("future", "Waiting for status"), ("missing", "Waiting for status"),
    ("nan", "Waiting for status"), ("wrong-id", "C5 link"),
    ("wrong-board", "C5 link"), ("wireless", "C5 link"),
    ("identity-error", "C5 link"), ("interrupted", "Interrupted"),
])
def test_activity_blocker_is_not_bypassed_for_unverified_or_interrupted_link(check, case, label):
    node, state, render, blockers = check
    if case == "disconnected":
        node["connected"] = False
    elif case in ("stale", "future", "missing", "nan"):
        node["transport_status"]["sampled_at"] = {"stale": 94, "future": 101,
                                                   "missing": None, "nan": float("nan")}[case]
    elif case == "wrong-id":
        node["id"] = OTHER
    elif case == "wrong-board":
        node["board"] = "c5"
    elif case == "wireless":
        node["wireless"] = True
    elif case == "identity-error":
        node["error"] = "identity-review"
    elif case == "interrupted":
        state["interrupted"] = True
    text = render()
    assert label in text and state["blocked"] in text and UNCHANGED not in text
    assert blockers == [{"recovery": state["interrupted"], "allow_preempt_auto": True}]


@pytest.mark.parametrize("recovery,label", [("waiting", "Waiting"), ("recovering", "Reconnecting…"),
                                           ("failed", "Recover manually"), ("cancelled", "Interrupted")])
def test_pending_or_failed_recovery_does_not_get_live_explanation(check, recovery, label):
    _, state, render, _ = check
    state["automatic"] = {"state": recovery, "word": label}
    text = render()
    assert label in text and UNCHANGED not in text
    assert state["blocked"] in text


@pytest.mark.parametrize("connected", [False, True])
def test_host_unavailability_keeps_specific_reason_ahead_of_activity(check, connected):
    node, state, render, blockers = check
    node["connected"] = connected
    state.update(ready=False, reason="Header USB is enabled. Scout GPIO cannot connect in this mode.")
    text = render()
    assert state["reason"] in text and "Unavailable" in text
    assert UNCHANGED not in text and state["blocked"] not in text and not blockers


def test_usb_connection_is_not_described_as_verified_gpio(check):
    node, state, render, blockers = check
    node["transport"] = "usb"
    text = render()
    assert "USB connection" in text and "Scout is connected by USB. GPIO has not been verified." in text
    assert UNCHANGED not in text and state["blocked"] not in text and not blockers


def test_idle_disconnected_ready_node_still_gets_explicit_connect_instruction(check):
    node, state, render, _ = check
    node["connected"] = False
    state.update(blocked="", action="Connect C5")
    text = render()
    assert "Press OK to connect the reviewed node firmware." in text and UNCHANGED not in text


@pytest.mark.parametrize("hub", [False, True])
@pytest.mark.parametrize("blocker", ["Wait for the Scout connection to finish",
                                     "Finishing the previous Scout check", "Scout GPIO link is busy"])
def test_live_cache_does_not_hide_a_connection_worker_or_ownership_blocker(check, hub, blocker):
    node, state, render, _ = check
    node["hub"] = hub
    state["blocked"] = blocker
    text = render()
    assert blocker in text and UNCHANGED not in text


@pytest.mark.parametrize("case,detail", [
    ("stale", "Waiting for status"), ("wrong-id", "Scout link unavailable"),
    ("wrong-board", "Scout link unavailable"), ("wireless", "Scout link unavailable"),
    ("identity-error", "Identity changed. Settings kept; review in My nodes."),
    ("interrupted", "Scout link needs recovery before reconnecting."),
])
def test_idle_connected_flag_does_not_hide_missing_verification_or_fault(check, case, detail):
    node, state, render, _ = check
    state["blocked"] = ""
    if case == "stale":
        node["transport_status"]["sampled_at"] = 94
    elif case == "wrong-id":
        node["id"] = OTHER
    elif case == "wrong-board":
        node["board"] = "c5"
    elif case == "wireless":
        node["wireless"] = True
    elif case == "identity-error":
        node["error"] = detail
    elif case == "interrupted":
        state["interrupted"] = True
    text = render()
    assert detail in text and UNCHANGED not in text


@pytest.mark.parametrize("recovery,label,detail", [
    ("waiting", "Waiting", "Scout recovery is automatic. GPS and other radios are unchanged."),
    ("recovering", "Reconnecting…", "Scout recovery is automatic. GPS and other radios are unchanged."),
    ("failed", "Recover manually", "Save the drive before using Recover C5."),
    ("cancelled", "Interrupted", "Automatic recovery stopped."),
])
def test_idle_connected_cache_keeps_recovery_guidance(check, recovery, label, detail):
    _, state, render, _ = check
    state.update(blocked="", automatic={"state": recovery, "word": label, "detail": detail})
    text = render()
    assert label in text and detail in text and UNCHANGED not in text
