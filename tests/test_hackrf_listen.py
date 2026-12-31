"""Receive-only Listen contract, synthetic pipes and receiver ownership."""
import subprocess
import sys
import threading
import time
import pytest
from quartermaster.aircraft import hackrf
from quartermaster.sdr import hackrf_listen as radio
from quartermaster.sdr import listen, runner
from quartermaster.system import receive_demod
from tests.test_hackrf import SERIAL, TRANSFER_HELP, fake_tools, read_until, script

LINUX = pytest.mark.skipif(sys.platform != "linux", reason="Linux pipes/flock")


def test_commands_are_receive_only_with_explicit_gain_and_offset():
    request = radio.Request(121_500_000, "am", 48, 50)
    rx, demod = radio.commands(hackrf.Tools("transfer", "demod"), SERIAL, request, ("nice",))
    assert rx == ["nice", "transfer", "-d", SERIAL, "-r", "-", "-f", "121750000", "-s", "8000000",
                  "-b", "1750000", "-a", "0", "-p", "0", "-l", "24", "-g", "24"]
    assert demod == ["nice", "demod", "--mode", "am", "--deemphasis", "50"]
    assert "-t" not in rx and "-c" not in rx
    assert radio.Transport.convert_iq(bytes(range(256))) == bytes(range(256))
    assert hackrf.Transport.convert_iq(bytes(range(256))) == bytes(range(256)).translate(hackrf.XOR)


@pytest.mark.parametrize("tuning", [radio.Request(500_000, "am"), radio.Request(6_000_000_000, "wfm"),
    radio.Request(100_000_000, "tx"), radio.Request(100_000_000, "am", 7), radio.Request(100_000_000, "am", 32, 0)])
def test_invalid_capability_or_settings_are_rejected_before_open(tuning):
    with pytest.raises(ValueError):
        radio.commands(hackrf.Tools("t", "d"), SERIAL, tuning)


def test_pro_has_explicit_hf_capability_and_gains_keep_rf_amp_off():
    radio.commands(hackrf.Tools("t", "d"), SERIAL, radio.Request(500_000, "am", pro=True))
    for gain in radio.GAINS:
        lna, vga = radio.gains(gain)
        assert lna % 8 == 0 and 0 <= lna <= 40 and vga % 2 == 0 and 0 <= vga <= 62
        assert lna+vga == gain


@LINUX
def test_probe_only_runs_help_and_protocol_and_rejects_wrong_helper(tmp_path):
    marker = tmp_path/"opened"
    transfer = script(tmp_path, "transfer", "if sys.argv[1:] == ['-h']:\n print(%r)\nelse:\n open(%r,'w').close()\n" %
                      (TRANSFER_HELP, str(marker)))
    helper = script(tmp_path, "demod", "print(%r)\n" % receive_demod.PROTOCOL)
    assert radio.probe(transfer, helper, subprocess.Popen) == hackrf.Tools(transfer, helper)
    assert not marker.exists()
    helper = script(tmp_path, "bad-demod", "print('wrong protocol')\n")
    with pytest.raises(hackrf.Unavailable, match="incompatible protocol"):
        radio.probe(transfer, helper, subprocess.Popen)
    assert not marker.exists()


@LINUX
def test_listen_holds_same_lock_as_aircraft_preserves_signed_iq_and_releases(tmp_path):
    tools = fake_tools(tmp_path)
    transport = radio.Transport(tools, SERIAL, radio.Request(100_000_000, "wfm"), lock_dir=tmp_path/"locks")
    try:
        assert read_until(transport.stdout, 16384) == bytes(range(256))*64
        with pytest.raises(hackrf.Unavailable):
            hackrf.acquire(SERIAL, tmp_path/"locks")
    finally:
        transport.close()
    assert transport.poll() is not None
    assert all(child.poll() is not None for child in transport._children)
    hackrf.acquire(SERIAL, tmp_path/"locks").close()


@LINUX
def test_receiver_failure_closes_decoder_and_returns_actual_reason(tmp_path):
    tools = fake_tools(tmp_path, receiver="os.write(2,b'USB unavailable\\n')\nsys.exit(1)\n")
    transport = radio.Transport(tools, SERIAL, radio.Request(100_000_000, "wfm"), lock_dir=tmp_path/"locks")
    try:
        transport.wait(5)
        assert transport.poll() != 0 and "USB unavailable" in transport.stderr_tail()["HackRF"]
        assert transport.error
    finally:
        transport.close()
    assert all(child.poll() is not None for child in transport._children)


@LINUX
def test_session_retunes_and_cancels_all_receiver_children_with_no_hardware(tmp_path, monkeypatch):
    transfer = script(tmp_path, "transfer", "if '-h' in sys.argv:\n print(%r)\n sys.exit()\n"
        "while True:\n os.write(1, bytes(range(256))*256)\n time.sleep(0.01)\n" % TRANSFER_HELP)
    helper = script(tmp_path, "demod", "if '--protocol' in sys.argv:\n print(%r)\n sys.exit()\n"
        "import struct, math\n"
        "tone=b''.join(struct.pack('<h',int(4000*math.sin(2*math.pi*1000*n/32000))) for n in range(640))\n"
        "while os.read(0,65536): os.write(1,tone)\n" % receive_demod.PROTOCOL)
    player = script(tmp_path, "player", "while os.read(0,8192): pass\n")
    original = hackrf.acquire
    monkeypatch.setattr(hackrf, "acquire", lambda serial, lock_dir=None: original(serial, tmp_path/"locks"))
    children = []
    def launch(*args, **kwargs):
        child = subprocess.Popen(*args, **kwargs)
        children.append(child)
        return child
    stop = threading.Event()
    broker = runner.Broker(launcher=launch, which=lambda name: {"hackrf_transfer": transfer, "pw-play": player}.get(name),
                           folder=tmp_path/"run", rest=0)
    session = radio.Session(listen.Want(100_000_000, "wfm", 32, 0, 0), hackrf_serial=SERIAL,
                            helper=helper, gain=lambda: ("speaker", 1.0))
    job = runner.Stream("listen", session.body, cancel=stop.is_set)
    def until(condition):
        deadline = time.monotonic()+5
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.01)
        assert condition(), (job.error, session.view)
    try:
        assert broker.start(job) == ""
        until(lambda: session.view.state == listen.PLAYING)
        session.tune(session.want._replace(hz=101_000_000))
        until(lambda: session.view.state == listen.PLAYING and session.view.hz == 101_000_000)
        with pytest.raises(hackrf.Unavailable):
            original(SERIAL, tmp_path/"locks")
        stop.set()
        until(lambda: job.over and not broker.holder)
        assert not job.error
        assert all(child.poll() is not None for child in children)
        original(SERIAL, tmp_path/"locks").close()
    finally:
        broker.close()
        hackrf.close_all()
