import http.client
import io
import json
import sys
import wave

import pytest

from quartermaster.alerts import drive_watch, tones
from quartermaster.online.setup_server import MAX_SOUND_BODY, SetupServer
from quartermaster.system import config
from quartermaster.ui import screens
from quartermaster.ui.keys import Key
from tests.fakes import Display
from tests.test_setup import unlocked
from tests.test_square_ui import on_hat, words
from tests.test_ui import make_app, screen_text


def short_wav():
    data = io.BytesIO()
    with wave.open(data, "wb") as out:
        out.setparams((1, 2, 22050, 0, "NONE", ""))
        out.writeframes(b"\x00\x40\x00\xc0" * 1024)
    return data.getvalue()


def test_saved_sound_reference_survives_upgrade_and_an_unplugged_library(tmp_path, monkeypatch):
    # The sound ID and config key are shared with the board build that first supported custom sounds.
    monkeypatch.setattr(tones, "_folder", None)
    path = tmp_path / "config.json"
    chosen = "my:My.Test"
    kind = drive_watch.TYPES[0]
    other = drive_watch.TYPES[1]
    path.write_text(json.dumps({"sounds_version": 2, "drive_alert_sounds": {kind: chosen, other: ["bad"]},
                                "drive_alert_volume": "low"}))
    cfg = config.load(path)
    assert drive_watch.tone_for(cfg, kind) == chosen
    assert cfg["drive_alert_sounds"][other] != ["bad"]
    config.save(cfg, path)
    assert json.loads(path.read_text())["drive_alert_sounds"][kind] == chosen
    assert config.load(path)["drive_alert_volume"] == "low"
    assert not tones.known("my:../name") and not tones.known("my:.hidden")


def post_wav(server, cookie, token, data, **headers):
    # Exercise only the isolated, loopback setup page.
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=3)
    try:
        conn.request("POST", "/sound?name=Fixture", data, {"Cookie": cookie, "X-QM-CSRF": token, **headers})
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read())
    finally:
        conn.close()


def test_only_a_paired_setup_page_can_add_and_remove_a_sound(tmp_path):
    library = tmp_path / "tones"
    saved = []
    server = SetupServer(tmp_path / "logs", accounts_path=tmp_path / "accounts", port=0, host="127.0.0.1",
                         sounds_dir=library, on_sound=saved.append)
    server.start()
    try:
        browser = unlocked(server)
        data = short_wav()
        assert 'id="sound-form"' in browser.request("GET", "/")[1]
        assert post_wav(server, "", server.csrf, data)[0] == 403
        assert post_wav(server, browser.cookie, "", data)[0] == 403
        assert post_wav(server, browser.cookie, server.csrf, b"", **{"Content-Length": str(MAX_SOUND_BODY + 1)})[0] == 413
        assert not library.exists()
        with server.sound_upload:
            assert post_wav(server, browser.cookie, server.csrf, data)[0] == 429
        assert post_wav(server, browser.cookie, server.csrf, data)[1]["ok"]
        assert server.sounds() == saved == ["Fixture"]
        assert post_wav(server, browser.cookie, server.csrf, b"invalid")[1]["ok"] is False
        with wave.open(str(library / "Fixture.wav")) as clip:
            assert clip.getnframes() == 2048
        assert browser.request("POST", "/sound-remove", {"name": "Fixture"})[0] == 403
        assert server.sounds() == ["Fixture"]
        assert browser.request("POST", "/sound-remove", {"name": "Fixture", "csrf": server.csrf})[0] == 303
        assert not server.sounds()
    finally:
        server.stop()


def test_paired_upload_reports_missing_optional_numpy_and_preserves_sound(tmp_path, monkeypatch):
    library = tmp_path / "tones"
    library.mkdir()
    existing = library / "Fixture.wav"
    original = short_wav()
    existing.write_bytes(original)
    server = SetupServer(tmp_path / "logs", accounts_path=tmp_path / "accounts", port=0,
                         host="127.0.0.1", sounds_dir=library)
    server.start()
    try:
        browser = unlocked(server)
        monkeypatch.setitem(sys.modules, "numpy", None)
        status, body = post_wav(server, browser.cookie, server.csrf, original)
        assert status == 200 and body["ok"] is False and "NumPy" in body["detail"]
        assert existing.read_bytes() == original and server.sounds() == ["Fixture"]
        assert browser.request("GET", "/")[0] == 200
    finally:
        server.stop()


def test_library_refuses_extra_files_and_cleans_up_after_a_failed_replacement(tmp_path, monkeypatch):
    library = tmp_path / "tones"
    library.mkdir()
    server = SetupServer(tmp_path / "logs", sounds_dir=library)
    data = short_wav()
    for index in range(tones.MY_LIMIT):
        (library / ("%02d.wav" % index)).write_bytes(data)
    assert not server.save_sound("extra", data)[0]
    assert not server.save_sound("../outside", data)[0]
    assert not server.save_sound("extra", bytes(MAX_SOUND_BODY + 1))[0]
    import os
    def full(*args):
        raise OSError("storage full")
    monkeypatch.setattr(os, "replace", full)
    assert not server.save_sound("00", data)[0]
    assert (library / "00.wav").read_bytes() == data
    assert len(list(library.iterdir())) == tones.MY_LIMIT


@pytest.mark.parametrize("size", [320, 128, 240])
def test_custom_sound_settings_open_preview_and_return_on_all_displays(tmp_path, monkeypatch, drawn, size):
    if size != 320:
        monkeypatch.setattr(Display, "profile", {128: "st7735-128", 240: "st7789-240"}[size], raising=False)
        monkeypatch.setattr(Display, "width", size, raising=False)
        monkeypatch.setattr(Display, "height", size, raising=False)
    app = make_app(tmp_path)
    menu = screens.Settings(diy=size != 320)
    app.push(menu)
    menu.index = next(i for i, item in enumerate(menu.items) if item[0] == "my_sounds")
    menu.handle(Key("ENTER"), app)
    assert isinstance(app.screen, screens.MySounds)
    library = tmp_path / "tones"
    library.mkdir(exist_ok=True)
    (library / "Fixture.wav").write_bytes(short_wav())
    assert "Fixture" in (words(on_hat(app, monkeypatch)) if size != 320 else screen_text(app, drawn))
    played = []
    monkeypatch.setattr(app, "preview", played.append)
    app.screen.handle(Key("ENTER"), app)
    assert played == ["my:Fixture"]
    app.screen.handle(Key("ESC"), app)
    assert app.screen is menu


@pytest.mark.parametrize("route", ["handheld", "phone"])
def test_explicit_delete_restores_only_affected_choices_after_last_file(tmp_path, monkeypatch, route):
    app = make_app(tmp_path)
    monkeypatch.setattr(app, "call_soon", lambda callback: callback())
    monkeypatch.setattr(tones, "ffmpeg", lambda: "/usr/bin/ffmpeg")
    library = tmp_path / "tones"
    library.mkdir(exist_ok=True)
    first, other = drive_watch.TYPES[:2]
    chosen = "my:Fixture"
    (library / "Fixture.wav").write_bytes(short_wav())
    (library / "Fixture.mp3").write_bytes(b"second file for the same name")
    app.change("drive_alert_sounds", {first: chosen, other: "ping"})
    page = app.setup_server()
    messages = []
    monkeypatch.setattr(app, "toast", lambda text, *_args: messages.append(text))

    def remove():
        if route == "phone":
            empty, detail = page.remove_sound("Fixture")
            messages.append(detail)
            return empty
        screens.MySounds.delete(app, chosen)
        return not tones.my_path(chosen)

    assert not remove() and "remains" in messages[-1]
    assert app.cfg["drive_alert_sounds"][first] == chosen
    assert remove()
    expected = {first: drive_watch.DEFAULT_TONES.get(first, "blip"), other: "ping"}
    assert app.cfg["drive_alert_sounds"] == expected
    persisted = config.load(app.config_path)["drive_alert_sounds"]
    assert all(persisted[key] == tone for key, tone in expected.items())


def test_failed_file_deletion_preserves_the_choice_and_file(tmp_path, monkeypatch):
    from pathlib import Path
    app = make_app(tmp_path)
    library = tmp_path / "tones"
    library.mkdir(exist_ok=True)
    (library / "Fixture.wav").write_bytes(short_wav())
    kind = drive_watch.TYPES[0]
    app.change("drive_alert_sounds", {kind: "my:Fixture"})

    def denied(self):
        raise PermissionError("read-only storage")

    monkeypatch.setattr(Path, "unlink", denied)
    removed, detail = app.setup_server().remove_sound("Fixture")
    assert not removed and "Could not" in detail
    assert (library / "Fixture.wav").is_file() and app.cfg["drive_alert_sounds"][kind] == "my:Fixture"
