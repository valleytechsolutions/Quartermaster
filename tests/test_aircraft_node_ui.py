"""Passive aircraft-node UI discovery and shared decoded-only viewer behavior."""

import os
from types import SimpleNamespace

import pytest

from quartermaster.aircraft import adsb, skyview
from quartermaster.ui import gfx
from quartermaster.ui.screens import hardware, nodes
from quartermaster.ui.square import SquareUI
from tests.fakes import FIX, Gps
from tests.test_core import NOW


class PassiveNodes:
    def __init__(self, available=True):
        self.available = available
        self.reads = 0

    def aircraft_available(self):
        self.reads += 1
        return self.available

    def aircraft_status(self):
        self.reads += 1
        return {"present": int(self.available), "sources": int(self.available),
                "ready": int(self.available), "detail": ""}

    def aircraft_feed(self, owner):
        pytest.fail("Hardware discovery must not acquire an aircraft subscription")


def app_for(*, source="auto", square=False, available=True, setting="auto"):
    return SimpleNamespace(
        cfg={"adsb_source": source, "adsb": setting}, square=square, wardriving=False,
        hw=SimpleNamespace(sdr=[], decoder="", sky_use="", hackrfs=[], adsbees=[]),
        nodes=PassiveNodes(available), sticks=SimpleNamespace(holder=""))


@pytest.mark.parametrize("size", [0, 128, 240])
def test_auto_aircraft_nodes_are_visible_and_ready_without_sdr_or_decoder(size, tmp_path, monkeypatch):
    app = app_for(square=SquareUI(size) if size else None)
    card = hardware.Hardware.aircraft_card(app, None)
    assert card["tag"] == "NODE"
    assert "Aircraft" in str(card["title"]) and "ADSBee" in str(card["title"])
    assert "RTL-SDR" not in str(card["title"])
    assert str(card["detail"]) == "Ready"
    assert hardware.sky_ready(app) == (True, "")
    assert "viewer" in str(card["right"]) or "Aircraft" in str(card["right"])
    assert app.nodes.reads > 0
    assert not app.hw.sdr and not app.hw.decoder
    assert app.cfg == {"adsb_source": "auto", "adsb": "auto"}
    screen = hardware.Hardware()
    monkeypatch.setattr(screen, "cards", lambda app: [card])
    drawn = []
    original = gfx.Canvas.put
    def record(canvas, xy, text, face, *args, **kwargs):
        drawn.append((xy, str(text), face.size))
        return original(canvas, xy, text, face, *args, **kwargs)
    monkeypatch.setattr(gfx.Canvas, "put", record)
    canvas = app.square.canvas() if size else gfx.Canvas()
    if size:
        app.square.heading(canvas, "HARDWARE")
        app.square.hardware(canvas, app, screen)
        bottom = app.square.bottom
    else:
        screen.render(canvas, app)
        bottom = gfx.CONTENT_BOTTOM
    assert any("ADSBee" in text for _, text, _ in drawn)
    ready = [(xy, face) for xy, text, face in drawn if text == "Ready"]
    assert ready and all(xy[1] + face <= bottom for xy, face in ready)
    canvas.image.save(tmp_path / ("aircraft-node-hardware-%s.png" % (size or "cardputer")))


def test_missing_optional_manager_and_no_node_keep_existing_rtl_behavior():
    app = app_for(available=False)
    assert hardware.Hardware.aircraft_card(app, None) is None
    assert hardware.sky_ready(app) == (False, "No RTL-SDR stick is plugged in")
    app.nodes = None
    assert hardware.Hardware.aircraft_card(app, None) is None
    assert hardware.sky_ready(app) == (False, "No RTL-SDR stick is plugged in")
    app.hw.sdr = [{"usb_id": "0bda:2838"}]
    app.hw.decoder = "/usr/bin/rtl_adsb"
    assert hardware.sky_ready(app) == (True, "")
    assert hardware.Hardware.aircraft_card(app, None)["tag"] == "SDR"


@pytest.mark.parametrize("source", ["adsbee", "hackrf"])
def test_explicit_receiver_choice_does_not_fall_back_to_nodes(source):
    app = app_for(source=source)
    app.nodes.aircraft_available = lambda: pytest.fail("Explicit source must not query the node fallback")
    assert hardware.sky_ready(app)[0] is False
    card = hardware.Hardware.aircraft_card(app, None)
    assert card["tag"] != "NODE"
    assert "viewer" not in str(card.get("right", ""))


def test_node_source_remains_ready_when_an_unrelated_sdr_tool_is_busy():
    app = app_for()
    app.hw.sdr = [{"usb_id": "0bda:2838"}]
    app.hw.sky_use = adsb.BUSY
    app.sticks.holder = "spectrum"
    assert hardware.sky_ready(app) == (True, "")
    assert str(hardware.Hardware.aircraft_card(app, None)["detail"]) == "Ready"


def test_existing_system_aircraft_feed_still_has_its_running_state():
    app = app_for()
    app.hw.sky_use = adsb.SYSTEM
    card = hardware.Hardware.aircraft_card(app, None)
    assert card["detail"] == adsb.WORDS[adsb.SYSTEM]
    assert hardware.sky_ready(app) == (True, "")


def test_disabled_recording_and_missing_drive_receiver_are_preserved():
    app = app_for(setting=False)
    assert hardware.Hardware.aircraft_card(app, None)["detail"] == adsb.WORDS[adsb.OFF]
    # Off controls wardrive recording; the on-demand viewer remains available.
    assert hardware.sky_ready(app) == (True, "")
    app.wardriving = True
    app.drive = SimpleNamespace(aircraft=None)
    assert hardware.sky_ready(app) == (False, "This wardrive does not listen for aircraft")


def test_live_node_count_does_not_require_an_rtl_device():
    app = app_for()
    status = {"state": adsb.RUNNING, "aircraft": 12, "detail": "Running"}
    app.wardriving = True
    app.drive = SimpleNamespace(aircraft=SimpleNamespace(status=lambda: status))
    card = hardware.Hardware.aircraft_card(app, {"adsb": status})
    assert card["tag"] == "NODE" and "12 aircraft" in str(card["right"])
    assert hardware.sky_ready(app)[0] is True


@pytest.mark.parametrize("board", ["adsbee-s3", "adsbee-s", "adsbee"])
def test_full_and_short_aircraft_board_names_are_not_scanner_firmware(board):
    node = {"board": board}
    assert nodes.board_name(node) == "ADSBee"
    assert nodes.old_firmware(node) is False


@pytest.mark.parametrize("board, receiver", [("adsbee-s3", False), ("adsbee-s", False),
                                           ("adsbee", False), ("esp32-s3", True)])
def test_aircraft_port_is_consumed_before_flash_target_exclusion(tmp_path, monkeypatch, board, receiver):
    aircraft_port = str(tmp_path / "ttyACM0")
    blank_port = str(tmp_path / "ttyACM1")
    known = {"connected": True, "port": aircraft_port, "board": board,
             "aircraft_receiver": receiver}
    manager = SimpleNamespace(known=lambda: [known], found=lambda: [], detected=lambda: [])
    ports = [{"real": os.path.realpath(path), "path": path, "native": True, "name": os.path.basename(path)}
             for path in (aircraft_port, blank_port)]
    app = SimpleNamespace(nodes=manager, hw=SimpleNamespace(serial_ports=ports), cfg={})
    monkeypatch.setattr(nodes.hardware, "port_mark", lambda path: None)
    targets = nodes.flash_targets(app)
    assert len(targets) == 1 and targets[0]["path"] == blank_port and targets[0]["mode"] == "first"


@pytest.mark.parametrize("decoder, process, expected_raw", [(None, None, False),
                                                          (object(), None, True),
                                                          (None, object(), True)])
def test_shared_node_only_viewer_does_not_claim_raw_capture(tmp_path, decoder, process, expected_raw):
    clock = lambda: 1000.0
    receiver = SimpleNamespace(
        source="auto", feed=None, decoder=decoder, proc=process, tap=None, state=adsb.RUNNING,
        node_decoded_feed=lambda: {"now": clock(), "aircraft": [], "generation": 1},
        status=lambda: {"state": adsb.RUNNING, "detail": "Running"})
    viewer = skyview.Viewer(
        tmp_path, Gps(FIX), drive=lambda: SimpleNamespace(aircraft=receiver),
        source="auto", node_feed_factory=lambda: pytest.fail("The shared viewer must reuse the recorder's feed"),
        mono=clock, clock=lambda: NOW, dongles=lambda: [], which=lambda name: None,
        feeds=(), threads=False)
    try:
        viewer.step()
        status = viewer.status()
        assert status["shared"] and status["listening"]
        assert status["raw"] is expected_raw
        assert viewer.proc is None and receiver.tap == viewer.take
    finally:
        viewer.stop()
    assert receiver.tap is None
