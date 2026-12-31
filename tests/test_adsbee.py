"""CSBee vectors and fake USB only; no real receiver, GPS or serial probing."""
import threading
import time

import pytest

from quartermaster.aircraft import adsbee
from quartermaster.system import hardware

DEVICE = {"path": "/dev/fake-adsbee", "serial": "E66368254F123456", "usb_id": "2e8a:000a", "label": "ADSBee 1090"}
FLAGS = 0x3F8000FF


def sentence(body):
    data = (body + ",").encode("ascii")
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ (0x1021 if crc & 0x8000 else 0)) & 0xFFFF
    crc = (crc >> 8) | ((crc & 255) << 8)
    return data + f"{crc:X}\r\n".encode("ascii")


def aircraft(kind="A", address="ABC123", flags=FLAGS, frames=3, **changes):
    common = [f"#{kind}:{address}", f"{flags:X}", "TEST123", "400", "1", "37.12345", "-122.12345",
              "12000", "11950", "123", "215", "-640", "-600"]
    fields = common + (["E123", "0", "2", "-75", "2", "1", str(frames)] if kind == "A" else
                       ["0", "E123", "0", "2", "-75", "2", str(frames)])
    for index, value in changes.items():
        fields[int(index.removeprefix("f"))] = value
    return sentence(",".join(fields))


def stats(uptime=1, version=3):
    return sentence(f"#S:{version},10,20,18,10,8,5,4,10,0,{uptime}")


def round_into(parser, rows, now=10, uptime=1, version=3):
    for row in rows:
        parser.accept(row, now)
    assert parser.accept(stats(uptime, version), now)
    return parser.snapshot(now)["aircraft"]


def test_crc_matches_pinned_firmware_wire_order():
    assert adsbee.crc16(b"123456789") == 0xB129
    assert adsbee._fields(stats()) == ["#S:3", "10", "20", "18", "10", "8", "5", "4", "10", "0", "1"]


def test_decoded_1090_and_uat_units_validity_and_actual_icao():
    parser = adsbee.Parser()
    round_into(parser, [aircraft(f5="37.00000"), aircraft("U", "2123456", f5="37.00000")], now=9)
    rows = round_into(parser, [aircraft(), aircraft("U", "2123456")], uptime=2)
    a, u = rows
    assert a["hex"] == "abc123" and a["flight"] == "TEST123" and a["squawk"] == "0400"
    assert (a["lat"], a["lon"], a["alt_baro"], a["alt_geom"]) == (37.12345, -122.12345, 12000, 11950)
    assert a["track"] == 123 and a["baro_rate"] == -640 and a["geom_rate"] == -600
    assert a["seen"] == a["seen_pos"] == 0
    assert a["signal_dbm"] == -75 and "rssi" not in a and "gs" not in a
    assert u["hex"] == "123456" and u["type"] == "tisb_icao"
    assert not round_into(adsbee.Parser(), [aircraft("U", "1123456"), aircraft("A", "5123456")])


@pytest.mark.parametrize("version", [2, 3])
def test_version_footer_required_and_unknown_versions_fail_closed(version):
    parser = adsbee.Parser()
    parser.accept(aircraft(), 10)
    assert parser.snapshot(10)["aircraft"] == []
    assert parser.accept(stats(version=version), 10)
    assert len(parser.snapshot(10)["aircraft"]) == 1
    with pytest.raises(adsbee.Unavailable, match="version"):
        round_into(adsbee.Parser(), [aircraft()], version=99)


def test_repeated_cached_aircraft_and_positions_do_not_gain_new_timestamps():
    parser = adsbee.Parser()
    round_into(parser, [aircraft(f5="37.00000")], now=9, uptime=0)
    round_into(parser, [aircraft()], now=10)
    stale = aircraft(flags=0xFF, frames=0, f18="0")
    row = round_into(parser, [stale], now=30, uptime=2)[0]
    assert row["seen"] == row["seen_pos"] == 20
    heard = aircraft(flags=0xFF)
    row = round_into(parser, [heard], now=35, uptime=3)[0]
    assert row["seen"] == 0 and row["seen_pos"] == 25
    assert parser.snapshot(96)["aircraft"] == []
    first = round_into(adsbee.Parser(), [heard])[0]
    assert "lat" not in first and "lon" not in first and "seen_pos" not in first


def test_invalidated_positions_and_unknown_values_are_not_exported():
    parser = adsbee.Parser()
    round_into(parser, [aircraft()])
    row = round_into(parser, [aircraft(flags=0, f2="?", f3="?")], now=11, uptime=2)[0]
    assert "lat" not in row and "lon" not in row and "alt_baro" not in row
    assert not round_into(adsbee.Parser(), [aircraft(f5="nan"), aircraft(address="ABC124", f6="181")])
    assert not round_into(adsbee.Parser(), [aircraft(f5="-120.65432")])


def test_bad_checksums_unknown_rows_duplicate_footers_and_reboots():
    parser = adsbee.Parser()
    bad = aircraft().replace(b"TEST123", b"TEST124")
    assert not round_into(parser, [bad, sentence("#R:ABC123,1,2")])
    round_into(parser, [aircraft()], now=20, uptime=2)
    parser.accept(aircraft(), 40)
    assert parser.accept(stats(2), 40) is False
    row = parser.snapshot(40)["aircraft"][0]
    assert row["seen"] == 20
    with pytest.raises(adsbee.Unavailable, match="restarted"):
        parser.accept(stats(0), 41)


def test_cache_and_partial_round_are_bounded():
    parser = adsbee.Parser(limit=3)
    for number in range(10):
        parser.accept(aircraft(address=f"{number+1:06X}"), 10)
    assert len(parser.pending) == 3
    parser.accept(stats(), 10)
    assert len(parser.snapshot(10)["aircraft"]) == 3


def test_selection_is_pinned_to_unique_identity():
    assert adsbee.select_device([DEVICE]) == DEVICE
    other = dict(DEVICE, path="/dev/another", serial="OTHER")
    assert adsbee.select_device([DEVICE, other], DEVICE["serial"]) == DEVICE
    for choices, serial in [([], ""), ([DEVICE, other], ""), ([DEVICE, DEVICE], DEVICE["serial"]),
                            ([dict(DEVICE, serial="")], ""), ([other], DEVICE["serial"])]:
        with pytest.raises(adsbee.Unavailable):
            adsbee.select_device(choices, serial)


class FakeSerial:
    def __init__(self):
        self.values = {"LOG_LEVEL": "INFO", "PROTOCOL_OUT": "NONE"}
        self.input = bytearray()
        self.commands = []
        self.closed = False
        self.failure = None
        self.lock = threading.Lock()
        self.rejected = None

    def reset_input_buffer(self):
        with self.lock:
            self.input.clear()

    def feed(self, data):
        with self.lock:
            self.input.extend(data)

    def read(self, count):
        if self.failure:
            raise OSError(self.failure)
        with self.lock:
            out = bytes(self.input[:count])
            del self.input[:count]
        if not out:
            time.sleep(0.002)
        return out

    def write(self, data):
        assert data.endswith(b"\r\n")
        command = data.decode("ascii").strip()
        self.commands.append(command)
        if command.endswith("?"):
            name = command[3:-1]
            assert name in self.values
            prefix = "PROTOCOL_OUT=CONSOLE," if name == "PROTOCOL_OUT" else "LOG_LEVEL="
            self.feed((prefix + self.values[name] + "\r\n").encode("ascii"))
        else:
            name, value = command[3:].split("=", 1)
            assert name in self.values
            if name == "PROTOCOL_OUT":
                assert value.startswith("CONSOLE,")
                value = value.split(",", 1)[1]
            if self.rejected == (name, value):
                self.feed(b"ERROR\r\n")
            else:
                self.values[name] = value
                self.feed(b"OK\r\n")
        return len(data)

    def close(self):
        self.closed = True


def receiver(fake, inventory=None, clock=time.monotonic):
    def factory(path, **kwargs):
        assert path == hardware._real(DEVICE["path"])
        assert kwargs == {"baudrate": 115200, "timeout": adsbee.READ_TIMEOUT,
                          "write_timeout": adsbee.COMMAND_TIMEOUT, "exclusive": True}
        return fake
    return adsbee.Receiver(DEVICE, serial_factory=factory, inventory=inventory or (lambda: [DEVICE]), clock=clock)


def wait_for(predicate):
    deadline = time.monotonic() + 1
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert predicate()


def test_explicit_start_reads_and_restores_owned_settings_without_saving():
    fake = FakeSerial()
    transport = receiver(fake, clock=lambda: 10)
    assert not fake.commands
    transport.start()
    try:
        assert fake.values == {"LOG_LEVEL": "SILENT", "PROTOCOL_OUT": "CSBEE"}
        assert hardware.port_holder(DEVICE["path"]) == transport.owner
        fake.feed(aircraft() + stats())
        wait_for(lambda: transport.snapshot(10)["aircraft"])
        assert transport.poll() is None
    finally:
        assert transport.close()
    assert fake.closed and hardware.port_holder(DEVICE["path"]) is None
    assert fake.values == {"LOG_LEVEL": "INFO", "PROTOCOL_OUT": "NONE"}
    assert len(transport.snapshot(11)["aircraft"]) == 1
    assert all(command.startswith(("AT+LOG_LEVEL", "AT+PROTOCOL_OUT")) for command in fake.commands)
    assert not any(word in command for command in fake.commands for word in ("SAVE", "RESET", "BOOT", "DEVICE_INFO"))


def test_partial_configuration_failure_restores_earlier_change():
    fake = FakeSerial()
    fake.rejected = ("PROTOCOL_OUT", "CSBEE")
    transport = receiver(fake)
    with pytest.raises(adsbee.Unavailable, match="rejected"):
        transport.start()
    assert fake.values == {"LOG_LEVEL": "INFO", "PROTOCOL_OUT": "NONE"}
    assert fake.closed and hardware.port_holder(DEVICE["path"]) is None


def test_close_preserves_user_changes_and_does_not_write_replacement_device():
    fake = FakeSerial()
    transport = receiver(fake).start()
    fake.values["LOG_LEVEL"] = "WARNINGS"
    assert transport.close()
    assert fake.values == {"LOG_LEVEL": "WARNINGS", "PROTOCOL_OUT": "NONE"}
    fake = FakeSerial()
    found = [DEVICE]
    transport = receiver(fake, inventory=lambda: found).start()
    found[:] = [dict(DEVICE, serial="GPS-NOW")]
    before = list(fake.commands)
    assert transport.close()
    assert fake.commands == before


def test_usb_failures_are_sanitized_and_release_exclusive_ownership():
    fake = FakeSerial()
    transport = receiver(fake).start()
    fake.failure = "PRIVATE serial payload must not appear"
    wait_for(lambda: transport.poll() is not None)
    assert "PRIVATE" not in transport.error
    assert transport.close()
    assert hardware.port_holder(DEVICE["path"]) is None


def test_busy_or_unidentified_port_is_never_opened():
    fake = FakeSerial()
    hardware.hold_port(DEVICE["path"], "gps")
    try:
        with pytest.raises(adsbee.Busy):
            receiver(fake).start()
        assert not fake.commands
    finally:
        hardware.let_go_port(DEVICE["path"], "gps")
    with pytest.raises(adsbee.Unavailable, match="changed"):
        receiver(fake, inventory=lambda: []).start()
    assert not fake.commands


def test_overlong_input_is_discarded_without_swallowing_next_valid_line():
    fake = FakeSerial()
    transport = receiver(fake)
    transport.port = fake
    fake.feed(b"x" * 10000 + b"\r\n" + stats())
    for _ in range(42):
        transport._read()
        assert len(transport._buffer) <= adsbee.MAX_LINE
    assert list(transport._lines) == [stats().rstrip(b"\r\n")]


def test_footer_does_not_retime_observations_after_gps_gate_and_streams_coexist():
    parser = adsbee.Parser()
    round_into(parser, [aircraft(f5="37.00000")], now=9, uptime=0)
    parser.accept(aircraft(), 10)
    parser.accept(stats(), 12)
    assert parser.snapshot(12)["aircraft"][0]["seen_pos"] == 2
    # An inactive UAT cache row must not erase a newly heard 1090 observation.
    parser.accept(aircraft(f5="37.12346"), 13)
    parser.accept(aircraft("U", flags=0, frames=0), 14)
    parser.accept(stats(2), 15)
    row = parser.snapshot(15)["aircraft"][0]
    assert row["seen"] == row["seen_pos"] == 2
    assert row["messages"] == 12


def test_permission_and_busy_errors_are_actionable_without_raw_details():
    import errno
    for error, expected in [(PermissionError(errno.EACCES, "PRIVATE"), PermissionError),
                            (OSError(errno.EBUSY, "PRIVATE"), adsbee.Busy),
                            (ImportError("PRIVATE"), adsbee.Unavailable)]:
        def factory(*args, **kwargs):
            raise error
        transport = adsbee.Receiver(DEVICE, serial_factory=factory, inventory=lambda: [DEVICE])
        with pytest.raises(expected) as caught:
            transport.start()
        assert "PRIVATE" not in str(caught.value)
        assert hardware.port_holder(DEVICE["path"]) is None


def test_silent_stream_times_out_and_unsupported_version_reports_fixed_error():
    now = [0]
    fake = FakeSerial()
    transport = receiver(fake, clock=lambda: now[0]).start()
    now[0] = adsbee.HEARTBEAT_TIMEOUT + 1
    wait_for(lambda: transport.poll() == 1)
    assert "output stopped" in transport.error
    transport.close()
    fake = FakeSerial()
    transport = receiver(fake).start()
    fake.feed(stats(version=99))
    wait_for(lambda: transport.poll() == 1)
    assert "version" in transport.error
    transport.close()


def test_thread_start_failure_still_closes_and_restores(monkeypatch):
    fake = FakeSerial()
    transport = receiver(fake)

    def fail_start(self):
        raise RuntimeError("PRIVATE start failure")

    monkeypatch.setattr(threading.Thread, "start", fail_start)
    with pytest.raises(adsbee.Unavailable, match="setup failed"):
        transport.start()
    assert fake.closed and hardware.port_holder(DEVICE["path"]) is None
    assert fake.values == {"LOG_LEVEL": "INFO", "PROTOCOL_OUT": "NONE"}


def test_failed_port_close_retains_reservation_until_retry():
    class FailingClose(FakeSerial):
        fail = True

        def close(self):
            if self.fail:
                raise OSError("PRIVATE close failure")
            super().close()

    fake = FailingClose()
    transport = receiver(fake).start()
    assert not transport.close()
    assert hardware.port_holder(DEVICE["path"]) == transport.owner
    assert transport.port is fake and "PRIVATE" not in transport.error
    fake.fail = False
    assert transport.close()
    assert fake.closed and hardware.port_holder(DEVICE["path"]) is None


def test_concurrent_close_is_serialized_and_idempotent():
    fake = FakeSerial()
    transport = receiver(fake).start()
    results = []
    threads = [threading.Thread(target=lambda: results.append(transport.close())) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(2)
        assert not thread.is_alive()
    assert results == [True, True, True]
    assert fake.commands.count("AT+PROTOCOL_OUT=CONSOLE,NONE") == 1
    assert hardware.port_holder(DEVICE["path"]) is None


def test_sticky_updated_position_bit_does_not_refresh_cached_location():
    parser = adsbee.Parser()
    first = round_into(parser, [aircraft()], now=10)[0]
    assert "lat" not in first
    moved = round_into(parser, [aircraft(f5="37.12346")], now=11, uptime=2)[0]
    assert moved["seen_pos"] == 0 and moved["lat"] == 37.12346
    unchanged = round_into(parser, [aircraft(f5="37.12346")], now=21, uptime=3)[0]
    assert unchanged["seen"] == 0 and unchanged["seen_pos"] == 10


@pytest.mark.parametrize("snapshot_between", [False, True])
def test_expired_aircraft_requires_new_position_change_again(snapshot_between):
    parser = adsbee.Parser()
    round_into(parser, [aircraft()], now=10)
    round_into(parser, [aircraft(f5="37.12346")], now=11, uptime=2)
    if snapshot_between:
        assert parser.snapshot(80)["aircraft"] == []
    row = round_into(parser, [aircraft(f5="37.99999")], now=81, uptime=3)[0]
    assert "lat" not in row and "seen_pos" not in row
    row = round_into(parser, [aircraft(f5="37.99998")], now=82, uptime=4)[0]
    assert row["lat"] == 37.99998 and row["seen_pos"] == 0


def test_replayed_valid_footer_does_not_keep_a_stalled_receiver_healthy():
    now, seen = [0.0], []
    fake = FakeSerial()
    transport = receiver(fake, clock=lambda: now[0])
    accept = transport.parser.accept

    def observe(line, at):
        result = accept(line, at)
        seen.append((at, result))
        return result

    transport.parser.accept = observe
    transport.start()
    try:
        fake.feed(stats(1))
        wait_for(lambda: len(seen) >= 1)
        for index, timestamp in enumerate((5.0, 10.0), start=2):
            now[0] = timestamp
            fake.feed(stats(1))
            wait_for(lambda: len(seen) >= index)
        assert [result for _, result in seen] == [True, False, False]
        now[0] = adsbee.HEARTBEAT_TIMEOUT + 1
        wait_for(lambda: transport.poll() == 1)
        assert "output stopped" in transport.error
    finally:
        transport.close()
