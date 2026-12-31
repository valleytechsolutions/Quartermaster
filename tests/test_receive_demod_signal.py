"""Generated non-musical test tones only: no RF device, broadcast, or speaker."""
import shutil
import subprocess
import sys
import pytest
from quartermaster.system import receive_demod

np = pytest.importorskip("numpy")
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux native receive helper")


@pytest.fixture(scope="module")
def helper(tmp_path_factory):
    compiler = shutil.which("cc")
    if not compiler:
        pytest.skip("C compiler unavailable")
    path = tmp_path_factory.mktemp("receive-demod") / "receive-demod"
    subprocess.run([compiler, "-O3", "-std=c99", "-Wall", "-Wextra", "-Werror",
                    str(receive_demod.SOURCE), "-lm", "-o", str(path)], check=True, timeout=30)
    return str(path)


def iq(mode, *, offset=0, seconds=0.12):
    t = np.arange(int(8_000_000*seconds), dtype=np.float64)/8_000_000
    phase = 2*np.pi*(-250_000+offset)*t
    if mode == "am":
        amplitude = 0.5+0.25*np.sin(2*np.pi*1000*t)
    else:
        amplitude = 0.6
        phase -= (2000 if mode == "nfm" else 45000)/1000*np.cos(2*np.pi*1000*t)
    raw = np.empty((len(t), 2), dtype=np.int8)
    raw[:, 0] = np.rint(amplitude*127*np.cos(phase)).astype(np.int8)
    raw[:, 1] = np.rint(amplitude*127*np.sin(phase)).astype(np.int8)
    return raw.tobytes()


def demod(helper, mode, raw, deemphasis=75):
    result = subprocess.run([helper, "--mode", mode, "--deemphasis", str(deemphasis)], input=raw,
                            capture_output=True, timeout=15, check=True)
    assert result.stderr == b""
    return np.frombuffer(result.stdout, dtype="<i2").astype(np.float64)


def test_protocol_and_cpu_only_selftest(helper):
    assert subprocess.check_output([helper, "--protocol"], text=True).strip() == receive_demod.PROTOCOL
    assert subprocess.check_output([helper, "--self-test"], text=True).strip() == "SELF-TEST PASS"


@pytest.mark.parametrize("mode,rate", [("am", 12000), ("nfm", 16000), ("wfm", 32000)])
def test_synthetic_modulation_has_correct_rate_tone_and_low_distortion(helper, mode, rate):
    pcm = demod(helper, mode, iq(mode))
    assert len(pcm) == int(rate*0.12)
    tone = pcm[int(rate*0.02):]
    tone -= tone.mean()
    spectrum = abs(np.fft.rfft(tone))
    at = int(np.argmax(spectrum))
    assert at*rate/len(tone) == pytest.approx(1000, abs=10)
    assert np.sqrt(np.sum(np.delete(spectrum, [at])**2))/spectrum[at] < 0.08
    assert 500 < np.sqrt(np.mean(tone*tone)) < 12000
    assert abs(pcm).max() < 32767


def test_am_channel_filter_rejects_an_out_of_channel_carrier(helper):
    wanted = demod(helper, "am", iq("am"))[240:]
    unwanted = demod(helper, "am", iq("am", offset=100_000))[240:]
    assert np.sqrt(np.mean(unwanted**2)) < np.sqrt(np.mean(wanted**2))*0.01


def test_deemphasis_changes_wfm_only(helper):
    raw = iq("wfm")
    lower = demod(helper, "wfm", raw, 75)[640:]
    upper = demod(helper, "wfm", raw, 50)[640:]
    assert np.std(upper) > np.std(lower)*1.04
    raw = iq("am")
    assert np.array_equal(demod(helper, "am", raw, 50), demod(helper, "am", raw, 75))


def test_stream_rejects_incomplete_iq_and_invalid_options(helper):
    for arguments, raw in [(["--mode", "am", "--deemphasis", "75"], b"\x01"),
                           (["--mode", "am", "--deemphasis", "0"], b""),
                           (["--mode", "tx", "--deemphasis", "75"], b"")]:
        result = subprocess.run([helper]+arguments, input=raw, capture_output=True, timeout=3)
        assert result.returncode != 0 and not result.stdout


def test_fragmented_odd_sized_writes_preserve_iq_pairing(helper):
    raw = iq("am", seconds=0.04)
    expected = demod(helper, "am", raw).astype("<i2").tobytes()
    child = subprocess.Popen([helper, "--mode", "am", "--deemphasis", "75"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        at = 0
        while at < len(raw):
            piece = raw[at:at+8191]
            child.stdin.write(piece)
            child.stdin.flush()
            at += len(piece)
        child.stdin.close()
        assert child.stdout.read() == expected
        assert child.stderr.read() == b"" and child.wait(timeout=3) == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=3)
        child.stdout.close()
        child.stderr.close()
