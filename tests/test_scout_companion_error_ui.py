"""Fixed Companion guidance is localized without changing backend identity."""

import pytest

from quartermaster.nodes import scout_companion
from quartermaster.system import language
from quartermaster.ui.scout_gpio import scout_error


@pytest.mark.parametrize("source", sorted(scout_companion._PUBLIC_ERRORS | {
    scout_companion.CONNECTION_FAILED, "Scout connection was cancelled"}))
def test_fixed_companion_guidance_is_explicitly_localized(monkeypatch, source):
    monkeypatch.setattr(language, "_code", "fr")
    monkeypatch.setattr(language, "_messages", {source: "Texte de test"})
    shown = scout_error(source)
    assert str(shown) == "Texte de test"
    assert shown == source
    assert type(source) is str
    arbitrary = "serial detail: " + source
    assert scout_error(arbitrary) is arbitrary


@pytest.mark.parametrize("code", language.CODES)
def test_companion_guidance_has_shipped_translations(code):
    pack = language.read_pack(code)
    keys = scout_companion._PUBLIC_ERRORS | {
        scout_companion.CONNECTION_FAILED, "Scout connection was cancelled"}
    assert keys <= pack["messages"].keys()
    if code != "en":
        assert pack["messages"][scout_companion.FIRMWARE_MISMATCH] != scout_companion.FIRMWARE_MISMATCH
        assert pack["messages"][scout_companion.CAPABILITY_MISMATCH] != scout_companion.CAPABILITY_MISMATCH


@pytest.mark.parametrize("code", language.CODES)
def test_fixed_companion_guidance_fits_the_connection_page(monkeypatch, code):
    from quartermaster.ui.gfx import Canvas, font

    pack = language.read_pack(code)
    monkeypatch.setattr(language, "_code", code)
    monkeypatch.setattr(language, "_messages", pack["messages"])
    canvas = Canvas()
    keys = scout_companion._PUBLIC_ERRORS | {scout_companion.CONNECTION_FAILED}
    for source in keys:
        assert len(canvas.wrap(scout_error(source), 300, font("ui", 10))) <= 3, source
