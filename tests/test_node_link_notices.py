"""Node link evidence remains visible on the Cardputer and both DIY displays."""

import pytest

from quartermaster.nodes import biscuit, jcmk
from quartermaster.ui import biscuit_screen, jcmk_screen
from tests.test_biscuit import Link
from tests.test_jcmk import JLink
from tests import test_pi_words
from tests.test_ui import make_app, screen_text

device = test_pi_words.device


@pytest.mark.parametrize("protocol", ["biscuit", "jcmk"])
def test_missing_adapter_ack_support_is_visible_without_stopping_node(device, protocol, tmp_path, drawn):
    app = make_app(tmp_path)
    link = Link(biscuit.SCANNING, ack_support=False) if protocol == "biscuit" else \
        JLink(jcmk.SCANNING, ack_support=False)
    setattr(app, protocol, link)
    app.push(biscuit_screen.BiscuitNode() if protocol == "biscuit" else jcmk_screen.JcmkNode())
    text = " ".join(screen_text(app, drawn).split())
    assert "Adapter ACK unavailable" in text
    assert link.running and link.state == "scanning"


def test_stale_biscuit_contact_notice_is_visible_on_each_display(device, tmp_path, drawn):
    app = make_app(tmp_path)
    app.biscuit = Link(biscuit.SCANNING, last_contact_age=12, last_ack_age=None)
    app.push(biscuit_screen.BiscuitNode())
    assert "No recent core reply" in " ".join(screen_text(app, drawn).split())
    assert app.biscuit.running


@pytest.mark.parametrize("contact,ack", [(0, None), (4, 40), (40, 2), (None, None)])
def test_recent_contact_or_ack_and_old_helper_unknown_state_do_not_warn(contact, ack):
    assert not biscuit_screen.link_notice({"state": biscuit.SCANNING,
                                          "last_contact_age": contact, "last_ack_age": ack})


def test_jcmk_discovery_keeps_core_setup_guidance_when_adapter_ack_is_unavailable(device, tmp_path, drawn):
    app = make_app(tmp_path)
    app.jcmk = JLink(jcmk.PAIRING, ack_support=False)
    app.push(jcmk_screen.JcmkNode())
    assert str(jcmk_screen.LOOKING) in " ".join(screen_text(app, drawn).split())
    assert app.jcmk.running and app.jcmk.state == jcmk.PAIRING


@pytest.mark.parametrize("protocol,state", [("biscuit", biscuit.SECURE), ("biscuit", biscuit.OLD),
                                          ("jcmk", jcmk.SECURE), ("jcmk", jcmk.UNCONFIRMED)])
def test_optional_ack_notice_does_not_replace_core_recovery_guidance(device, protocol, state, tmp_path, drawn):
    app = make_app(tmp_path)
    module = biscuit_screen if protocol == "biscuit" else jcmk_screen
    link = Link(state, ack_support=False) if protocol == "biscuit" else JLink(state, ack_support=False)
    setattr(app, protocol, link)
    app.push(module.BiscuitNode() if protocol == "biscuit" else module.JcmkNode())
    text = " ".join(screen_text(app, drawn).split())
    assert str(module.WORDS[state][1]).split(".")[0] in text
