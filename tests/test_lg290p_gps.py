"""LG290P compatibility without receiver commands or bridge-based model guesses.

Coordinates are synthetic examples, not captured receiver positions. The LG290P
protocol uses standard multi-GNSS GGA/RMC; an RTK correction stream is not needed
to accept its ordinary autonomous position reports.
"""

from functools import reduce
from operator import xor
import sys
import threading
from types import SimpleNamespace

import pytest

from quartermaster.logbook import gnss
from quartermaster.system import hardware
from tests.fakes import usb_serial
from tests.test_core import ChattyPort, Uart, uart_clock


TALKERS = ("GP", "GL", "GA", "GB", "GQ", "GI", "GN")


def nmea(body):
    data = body.encode("ascii")
    return b"$%s*%02X\r\n" % (data, reduce(xor, data, 0))


def gga(talker="GN", quality=1, clock="123519.00"):
    return nmea(f"{talker}GGA,{clock},4807.03812345,N,01131.00012345,E,{quality},19,0.50,545.456,M,46.900,M,,")


def rmc(mode="A", status="A", clock="123519.00"):
    # Quectel's trailing navigation status is V even when the position status is A.
    return nmea(f"GNRMC,{clock},{status},4807.03812345,N,01131.00012345,E,1.0,0.0,291226,,,{mode},V")


@pytest.fixture
def isolated_ports(monkeypatch):
    monkeypatch.setattr(hardware, "_held", {})
    monkeypatch.setattr(hardware, "_marks", {})


@pytest.mark.parametrize("talker", TALKERS)
@pytest.mark.parametrize("quality", range(8))
def test_lg290p_gga_accepts_navigation_and_rtk_but_not_survey_positions(talker, quality):
    report = gnss.nmea_fix(gga(talker, quality))
    assert report is not None and report["satellites"] == 19 and report["hdop"] == 0.5
    gps = gnss.GPS()
    gps.update(report, now=100.0)
    fix = gps.snapshot(now=100.1)
    valid = quality in (1, 2, 3, 4, 5)
    assert fix["valid"] is valid
    if valid:
        assert fix["latitude"] == pytest.approx(48 + 7.03812345 / 60)
        assert fix["longitude"] == pytest.approx(11 + 31.00012345 / 60)
        assert fix["altMSL"] == pytest.approx(545.456)
        assert not gps.snapshot(now=111.0)["valid"]
    else:
        assert not {"latitude", "longitude", "altMSL"} & fix.keys()


@pytest.mark.parametrize("mode", ("A", "D", "F", "R"))
def test_lg290p_valid_rmc_with_trailing_navigation_v_keeps_date_and_fix(mode):
    report = gnss.nmea_fix(rmc(mode))
    assert report["mode"] == 2 and report["rmc"]
    assert report["time"] == "2026-12-29T12:35:19+00:00"
    gps = gnss.GPS()
    gps.update(report, now=100.1)
    gps.update(gnss.nmea_fix(gga(quality=4)), now=100.2)
    fix = gps.snapshot(now=100.3)
    assert fix["valid"] and fix["utc"] == report["time"]
    assert fix["speed"] == pytest.approx(0.514444)
    assert fix["altMSL"] == pytest.approx(545.456)
    gps.update(gnss.nmea_fix(rmc(mode, status="V")), now=100.4)
    assert not gps.snapshot(now=100.5)["valid"]


def test_lg290p_mixed_high_rate_output_preserves_positions_with_bounded_reads():
    ignored = [nmea("GNGSA,A,3,03,04,06,09,16,21,22,26,29,31,,,1.0,0.5,0.8,1"),
               nmea("GPGSV,1,1,04,03,45,111,38,04,15,270,32,06,10,010,25,13,06,292,21,1"),
               nmea("PQTMVERNO,LG290P,synthetic")]
    corrupt = gga()[:-4] + b"FF\r\n"
    assert gnss.nmea_fix(corrupt) is None
    burst = []
    for i in range(100):
        clock = f"1235{10 + i // 10:02d}.{i % 10}0"
        burst.extend([ignored[0], gga(clock=clock), ignored[1], rmc(clock=clock), ignored[2], corrupt])
    port = ChattyPort(b"".join(burst))
    lines = gnss.LineReader(port)
    received = [lines.line() for _ in burst]
    assert received == burst and lines.line() == b""
    reports = [report for line in received if (report := gnss.nmea_fix(line)) is not None]
    assert len(reports) == 200 and all(report["mode"] == 2 for report in reports)
    assert max(port.reads) <= gnss.CHUNK_MAX
    assert len(port.reads) < len(burst) / 10
    assert len(lines.buffer) == 0


def test_lg290p_falls_back_to_460800_without_commands_and_releases_on_unplug(tmp_path, monkeypatch,
                                                                          isolated_ports):
    clock, _ = uart_clock(monkeypatch)
    opened, closed, captured = [], [], []
    stopped = threading.Event()
    path = str(tmp_path / "ttyUSB0")
    gps = gnss.GPS("auto", candidates=lambda: [{"path": path, "kind": "usb", "label": "LG290P USB GPS"}],
                   power=False)

    class Serial(Uart):
        def __init__(self, port, baud, timeout, exclusive):
            assert port == path and exclusive is True and timeout == 0.5
            assert hardware.port_holder(path) == "gps"
            opened.append(baud)
            self.baud = baud
            data = rmc() + gga() if baud == 460800 else b""
            arrival = [clock.now + 0.1 + (i + 1) / 46080 for i in range(len(data))]
            super().__init__(clock, data, arrival, timeout)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            closed.append(self.baud)
            return False

        def read(self, size=1):
            if self.baud == 460800 and self.taken == len(self.data):
                captured.append(gps.snapshot())
                stopped.set()
                raise OSError("Receiver unplugged")
            return super().read(size)

        def write(self, data):
            pytest.fail("Automatic GPS acquisition must not send receiver commands")

    monkeypatch.setitem(sys.modules, "serial", SimpleNamespace(Serial=Serial))
    gps._serial(stopped)
    assert opened == closed == [115200, 9600, 38400, 460800]
    assert len(captured) == 1 and captured[0]["valid"] and captured[0]["satellites"] == 19
    assert captured[0]["source"] == f"LG290P USB GPS ({path})"
    assert gps.mode == "auto" and gps.power is False and gps.allow_uart is True
    assert gps.source == "none" and gps.port is None
    assert hardware.port_holder(path) is None and hardware.port_mark(path) is None
    assert "satellites" not in gps.snapshot()


@pytest.mark.parametrize(("usb_id", "product", "label", "likely"), [
    ("1a86:55d3", "USB Single Serial", "CH343 USB GPS", True),
    ("1a86:55d4", "USB Serial", "CH9102 USB GPS", True),
    ("10c4:ea60", "CP210x UART Bridge", "CP210x USB GPS", True),
    ("1ffb:0092", "LC29H", "LC29H USB GPS", True),
    ("1a86:55d3", "Waveshare LG290P GNSS Module", "LG290P USB GPS", True),
    ("1234:5678", "lg290p", "LG290P USB GPS", True),
    ("1234:5678", "LG290P_RTK", "LG290P USB GPS", True),
    ("1234:5678", "LG290PX", "LG290PX", False),
    ("1234:5678", "XLG290P", "XLG290P", False),
    ("1234:5678", "", "USB serial", False),
])
def test_receiver_model_needs_explicit_metadata_not_a_shared_bridge_id(tmp_path, isolated_ports,
                                                                     usb_id, product, label, likely):
    tty, dev, _ = usb_serial(tmp_path, {"ttyUSB0": (usb_id, "")})
    (tmp_path / "usb/ttyUSB0/product").write_text(product)
    found, = hardware.gps_candidates(tty, dev, cardputer=False)
    assert found == {"path": str(dev / "ttyUSB0"), "kind": "usb", "usb_id": usb_id,
                     "label": label, "likely": likely}
    assert hardware.port_mark(found["path"]) is None and hardware.port_holder(found["path"]) is None


@pytest.mark.parametrize("owner", ("native", "held", "marked"))
def test_lg290p_metadata_never_overrides_a_node_port(tmp_path, isolated_ports, owner):
    usb_id = hardware.NODE_NATIVE if owner == "native" else "1a86:55d3"
    tty, dev, _ = usb_serial(tmp_path, {"ttyACM0": (usb_id, "")})
    (tmp_path / "usb/ttyACM0/product").write_text("LG290P")
    path = str(dev / "ttyACM0")
    if owner == "held":
        assert hardware.hold_port(path, "node")
    elif owner == "marked":
        hardware.mark_port(path, "node")
    assert hardware.gps_candidates(tty, dev, cardputer=False) == []
    assert hardware.port_holder(path) == ("node" if owner == "held" else None)
    assert hardware.port_mark(path) == ("node" if owner == "marked" else None)
