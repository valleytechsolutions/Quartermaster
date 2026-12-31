"""Optional receive-only HackRF Listen backend. Aircraft selection stays separate."""
from dataclasses import dataclass
import re

from quartermaster.aircraft import hackrf
from quartermaster.sdr import listen, runner
from quartermaster.system import receive_demod

GAINS = (0, 16, 32, 48, 64, 80)
RATE = 8_000_000
OFFSET = 250_000


def gains(total):
    if type(total) is not int or total not in GAINS:
        raise ValueError("Choose a supported HackRF Listen gain")
    lna = min(40, (total // 16) * 8)
    return lna, total-lna


@dataclass(frozen=True)
class Request:
    hz: int
    mode: str
    gain: int = 32
    deemphasis: int = 75
    pro: bool = False


def commands(tools, serial, request, prefix=()):
    serial = hackrf.serial_number(serial)
    if type(request.hz) is not int or not (100_000 if request.pro else 1_000_000) <= request.hz <= 6_000_000_000-OFFSET or \
            request.mode not in listen.MODES or request.deemphasis not in (50, 75):
        raise ValueError("Invalid HackRF Listen tuning")
    lna, vga = gains(request.gain)
    receiver = [tools.transfer, "-d", serial, "-r", "-", "-f", str(request.hz+OFFSET), "-s", str(RATE),
                "-b", "1750000", "-a", "0", "-p", "0", "-l", str(lna), "-g", str(vga)]
    decoder = [tools.decoder, "--mode", request.mode, "--deemphasis", str(request.deemphasis)]
    return list(prefix)+receiver, list(prefix)+decoder


def probe(transfer, helper, launcher, cancelled=None):
    text = hackrf._capture([transfer, "-h"], launcher, 3, cancelled)
    if "stdout" not in text.lower() or any(not re.search(r"(?<!\S)"+re.escape(flag)+r"(?=\s)", text.replace("[", " "))
            for flag in ("-d", "-r", "-f", "-s", "-b", "-a", "-p", "-l", "-g")):
        raise hackrf.Unavailable("HackRF tools lack the required receive options")
    protocol = hackrf._capture([helper, "--protocol"], launcher, 3, cancelled).strip()
    if protocol != receive_demod.PROTOCOL:
        raise hackrf.Unavailable("HackRF Listen helper has an incompatible protocol")
    return hackrf.Tools(transfer, helper)


class Transport(hackrf.Transport):
    decoder_ended = "The Listen demodulator ended (exit %d)"
    pipe_failed = "The Listen receiver pipe failed (%s)"

    def __init__(self, tools, serial, request, **kwargs):
        self.request = request
        super().__init__(tools, serial, **kwargs)

    def commands(self, tools, serial, lna, vga, prefix):
        return commands(tools, serial, self.request, prefix)

    @staticmethod
    def convert_iq(block):
        return block  # Native demodulator accepts signed IQ; aircraft decoder uses unsigned.


class Ear:
    def __init__(self, radio, gain):
        self.radio, self.gain = radio, "%d dB" % gain
        self.opened, self.gone, self.flooded = True, False, False
        self.v4 = self.v4l = False
        self.serial = self.blog_model = self.failure = self.text = ""
        self.notes = []

    def read(self):
        self.text = "\n".join(self.radio.stderr_tail().values())
        self.failure = self.radio.error
        self.gone = self.radio.poll() is not None


class Session(listen.Session):
    def __init__(self, *args, hackrf_serial, total_gain=32, deemphasis=75, helper=None, pro=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.hackrf_serial = hackrf.serial_number(hackrf_serial)
        self.total_gain, self.deemphasis = total_gain, deemphasis
        self.helper = helper
        self.pro = bool(pro)
        self._tools = None

    def _radio_binary(self, hold):
        import subprocess
        transfer = hold.find("hackrf_transfer")
        if not transfer:
            raise hackrf.Unavailable("Install compatible HackRF host tools for Listen")
        helper = self.helper or str(receive_demod.resolve())
        self._tools = probe(transfer, helper, hold.broker.launcher or subprocess.Popen, hold.stopping)
        return transfer

    def _spawn_radio(self, hold, binary, want, said):
        request = Request(want.hz, want.mode, want.gain, self.deemphasis, self.pro)
        self.total_gain = want.gain
        hold.opened = True
        return Transport(self._tools, self.hackrf_serial, request,
                         prefix=runner.gentle(hold.find, ("setpriv", "nice")), launcher=hold.broker.launcher or runner.launch)

    def _ear(self, said, radio):
        return Ear(radio, self.total_gain)

    def _release(self, hold, radio, ear, spawned):
        radio.close()
        return radio.poll() is not None

    def body(self, hold):
        try:
            return super().body(hold)
        except (hackrf.Unavailable, ValueError) as exc:
            return str(exc)
