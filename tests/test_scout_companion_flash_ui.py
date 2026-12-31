"""Scout flashing is an explicit firmware choice, never an implicit GPIO migration."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from quartermaster.nodes import flasher
from quartermaster.system import hardware
from quartermaster.ui.app import FlashJob
from quartermaster.ui.screens import nodes as ui
from tests.fakes import FakeFlasher, FakeNode
from tests.test_nodes import NATIVE, ONE, Rig
from tests.test_ui import finish, node_app, press


@pytest.fixture(autouse=True)
def released_ports():
    yield
    hardware._marks.clear()
    hardware._held.clear()


def target(tmp_path, **changes):
    return dict(node=None, path=str(tmp_path / "ttyACM0"), native=True, configured=False,
                title="Scout Cap", profile="scout-companion", **changes)


def test_current_companion_and_legacy_choices_are_unambiguous():
    options = ui.scout_flash_options()
    assert [row[0] for row in options] == ["scout-companion", "scout", "scout-gpio"]
    assert options[0][1] == "Scout Cap Companion" and "SYNC-2W v4" in options[0][2]
    assert all("Legacy" in row[1] and "not Companion" in row[2] for row in options[1:])


def test_companion_install_requires_erasure_and_detach_confirmations_without_migration(tmp_path):
    app, _ = node_app(tmp_path, ports={})
    before, gps = deepcopy(app.cfg), app.gps
    log = []
    app.flasher_class = FakeFlasher(log)
    app.ask_flash(target(tmp_path))
    press(app, "ENTER")
    assert app.screen.title == "Install Scout Companion?" and not log
    assert "erases the board" in app.screen.detail and "Host setup is a separate step" in app.screen.detail
    press(app, "Y")
    assert app.screen.title == "Scout detached?" and not log
    press(app, "Y")
    finish(app)
    assert app.flash_job.state == "done" and app.flash_job.manifest == flasher.SCOUT_COMPANION_MANIFEST
    assert log[-2:] == [("install", "first"), ("close",)]
    assert app.cfg == before and app.gps is gps
    assert app.screen.offer(app) == ("", None)
    text = " ".join(line for line, _ in app.screen.words(app))
    assert "firmware verified" in text and "Connect C5" in text
    assert "node is back" not in text and "Waiting" not in text


def test_companion_refuses_update_before_opening_any_port(tmp_path):
    rig, log = Rig(tmp_path, {}), []
    job = FlashJob(rig.manager, target(tmp_path, scout_detached=True), "update", FakeFlasher(log), cardputer=True)
    job.run()
    assert job.error == flasher.COMPANION_FIRST and log == []
    assert hardware.port_holder(job.target["path"]) is None


@pytest.mark.parametrize("name", ["ttyAMA0", "ttyS0", "serial0", "scout-companion"])
def test_companion_cannot_flash_over_its_gpio_runtime_port(tmp_path, name):
    rig, log = Rig(tmp_path, {}), []
    selection = target(tmp_path, scout_detached=True)
    selection["path"] = str(tmp_path / name)
    job = FlashJob(rig.manager, selection, "first", FakeFlasher(log), cardputer=True)
    job.run()
    assert job.error == flasher.SCOUT_USB and log == []


def test_companion_usb_reinstall_is_not_an_automatic_family_update(tmp_path, monkeypatch):
    app, rig = node_app(tmp_path, ports={"ttyACM0": ("303a:1001", NATIVE, FakeNode(ONE, board="scout-c5"))})
    node = rig.manager.node(ONE)
    node.update(firmware="0.4.0-rc", capabilities=["compat", "wifi24", "wifi5", "noled", "hub", "espnow"], top_port=False)
    # NodeManager returns copied snapshots. Supply this modified snapshot on
    # each lookup rather than expecting a local dictionary edit to mutate it.
    monkeypatch.setattr(app.nodes, "known", lambda: [])
    monkeypatch.setattr(app.nodes, "detected", lambda: [node])
    monkeypatch.setattr(app.nodes, "node", lambda _identity: node)
    selection = next(row for row in ui.flash_targets(app) if row["node"] == ONE)
    assert selection["profile"] == "scout-companion" and selection["mode"] == "first"
    assert not ui.old_firmware(node)
    app.ask_flash(selection)
    assert app.screen.title == "Install Scout Companion?"
    assert app.flash_job is None and "erases" in app.screen.detail


def test_verified_flash_does_not_claim_a_live_seated_connection():
    job = SimpleNamespace(state="done", target={"profile": "scout-companion"})
    page = ui.Flashing(job)
    assert page.offer(None) == ("", None)
    assert page.hints(None) == [("OK", "Done")]
    assert len(page.words(None)) == 3
