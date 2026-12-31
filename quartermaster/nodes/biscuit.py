"""Biscuit node mode: a spare USB adapter with 6 GHz scans 6 GHz for a Biscuit, Biscuit Pro or Biscuit Ultra,
which logs it all with its own GPS.

The radio helper runs the node on a monitor interface it owns. It reports to the Biscuit as a Biscuit Pager node
(`Pager:v1.1.0`) and sends what CodeHedge's Pager node sends. As with that node, there is no pairing here: the node
asks on channel 6 until the Biscuit adds it from a node search in the Biscuit manager app. It scans 6 GHz only and
goes to 2.4 GHz channel 6 only to talk to the Biscuit. Closing the helper connection stops the node and puts the
adapter back.
"""

import errno
import threading
import time

from quartermaster.radio import helper_client
from quartermaster.system import faults

OFF, STARTING, SEARCHING, JOINED, SCANNING, SECURE, OLD, STOPPING, FAILED = (
    "off", "starting", "searching", "joined", "scanning", "secure", "old", "stopping", "failed")
FIRMWARE = "Pager:v1.1.0"
TAG = " QUARTERMASTER"
OLD_HELPER = "The radio helper is still the last version. Try again in a minute."
GONE = "The 6 GHz adapter went away. Plug it back in and press OK to start again."
SIX_GHZ = range(5955, 7116)
HOME = 2437
DRIVERS = ("mt7921u", "mt7925u")
ADAPTER_WAIT = 3.0


class _Stopped(Exception):
    """A run was cancelled before its next startup step."""


def pick_adapter(adapters):
    """The USB adapter node mode can use: monitor mode, 6 GHz and channel 6 allowed, not in use for a network."""
    usable = [a for a in adapters if a.get("usb") and a.get("monitor") and not a.get("connected") and
              not a.get("default_route") and a.get("driver") in DRIVERS and HOME in a.get("freqs", ()) and
              any(f in SIX_GHZ for f in a.get("freqs", ()))]
    return min(usable, key=lambda a: a["interface"]) if usable else None


def why_none(adapters):
    """Why pick_adapter found none, in the words the screen shows."""
    usb = [a for a in adapters if a.get("usb")]
    six = [a for a in usb if any(f in SIX_GHZ for f in a.get("freqs", ()))]
    if not usb:
        return "Plug in a 6 GHz USB adapter, such as an ALFA AWUS036AXM."
    if not six:
        # These bounded helper facts explain a refusal; frequencies remain the
        # sole band-eligibility input. Older helpers keep their existing reason.
        if any(a.get("phy_probe") in ("failed", "unknown") or a.get("six_ghz") == "unknown" for a in usb):
            return "USB Wi-Fi capability check unavailable. Open Wi-Fi availability and retry."
        if any(a.get("six_ghz") == "disabled" for a in usb):
            return "Linux has disabled 6 GHz on the USB adapter. Check OS Wi-Fi country, driver and firmware."
        if any(a.get("six_ghz") == "unreported" for a in usb):
            return "USB driver reports no 6 GHz channels. Check the exact adapter model, driver and firmware."
        return ("No 6 GHz channels on the USB adapter. It needs a Wi-Fi 6E chip (MT7921AU or MT7925U) and a country "
                "that allows 6 GHz.")
    six = [a for a in six if a.get("driver") in DRIVERS]
    if not six:
        return "Node mode needs a 6 GHz adapter with an MT7921AU or MT7925U chip."
    six = [a for a in six if a.get("monitor")]
    if not six:
        return "The 6 GHz adapter has no monitor mode."
    if not [a for a in six if HOME in a.get("freqs", ())]:
        return "Node mode talks on 2.4 GHz channel 6, and the 6 GHz adapter does not have it."
    return "The 6 GHz adapter is in use for a network. Disconnect it first."


class NodeLink:
    """A node mode as the screens see it. One thread owns each run from the helper connection to its close."""
    LABEL = "Node"
    LIVE = ()

    def __init__(self, connect=helper_client.connect, diy=False):
        self.connect, self.diy = connect, diy
        self.state, self.error = OFF, ""
        self.live = {}
        self.ack_support = None
        self.adapter = ""
        self.started = None
        self._client = None
        self._vif = None
        self._thread = None
        self._wanted = False
        self._run_id = None
        self._lock = threading.Lock()

    @property
    def running(self):
        return self.state not in (OFF, FAILED)

    @property
    def first(self):
        """The state while the helper starts the node."""
        return self.LIVE[0]

    def start(self):
        with self._lock:
            if self.running:
                return False
            self.state, self.error = STARTING, ""
            self.live, self.adapter, self.started = {}, "", time.monotonic()
            self.ack_support = None
            self._wanted = True
            run = self._run_id = object()
            self._thread = threading.Thread(target=self._run, args=(run,), daemon=True, name=self.LABEL.lower())
            self._thread.start()
        return True

    def _begin(self, client, vif):
        """Ask the helper to run the node on the monitor."""
        raise NotImplementedError

    def _check_run(self, run, client=None):
        with self._lock:
            if run is not self._run_id or not self._wanted or client is not None and client is not self._client:
                raise _Stopped()

    def _run_error(self, run, client, error):
        with self._lock:
            if run is self._run_id and self._wanted and (client is None or client is self._client):
                self.error = self.error or error
                return True
        return False

    def _run(self, run):
        client = None
        try:
            client, state, detail = self.connect()
            with self._lock:
                if run is not self._run_id or not self._wanted:
                    raise _Stopped()
                self._client = client
            if client is None:
                raise helper_client.HelperError(helper_client.words(state, detail, diy=self.diy))
            self._check_run(run, client)
            adapters = client.request("adapters")["adapters"]
            self._check_run(run, client)
            end = time.monotonic() + ADAPTER_WAIT
            while pick_adapter(adapters) is None and time.monotonic() < end and not client.closed.wait(0.5):
                self._check_run(run, client)
                adapters = client.request("adapters")["adapters"]
                self._check_run(run, client)
            self._check_run(run, client)
            adapter = pick_adapter(adapters)
            if adapter is None:
                raise helper_client.HelperError(why_none(adapters))
            with self._lock:
                if run is not self._run_id or not self._wanted:
                    raise _Stopped()
                self.adapter = adapter["interface"]
            self._check_run(run, client)
            vif = client.request("monitor_start", iface=adapter["interface"])["vif"]
            self._check_run(run, client)
            client.biscuit = lambda message: self._message(message, run=run, client=client)
            self._check_run(run, client)
            started = self._begin(client, vif)
            with self._lock:
                if run is not self._run_id or not self._wanted:
                    raise _Stopped()
                self._vif = vif
                answers = started.get("answers") if isinstance(started, dict) else None
                self.ack_support = answers if isinstance(answers, bool) else None
                if self.state == STARTING:
                    self.state = self.first
            while self._wanted and not client.closed.wait(0.5):
                pass
            self._run_error(run, client, "The radio helper stopped.")
        except _Stopped:
            pass
        except helper_client.HelperError as exc:
            self._run_error(run, client, str(exc)[:120] or "Node mode could not start.")
        except Exception:
            faults.note(self.LABEL)
            self._run_error(run, client, "Node mode hit a problem. See errors.log.")
        finally:
            try:
                if client is not None:
                    client.biscuit = None
                    client.close()
            finally:
                with self._lock:
                    if run is self._run_id:
                        self._client = self._vif = self._run_id = None
                        self.state = FAILED if self._wanted else OFF
                        self._wanted = False

    def _message(self, message, *, run=None, client=None):
        closing = None
        with self._lock:
            if run is not None and (run is not self._run_id or client is not self._client or not self._wanted or
                                    client.closed.is_set()):
                return
            kind = message.get("kind")
            if kind == "status":
                self.live = message
                if self._wanted and message.get("state") in self.LIVE:
                    self.state = message["state"]
            elif kind == "error":
                error = str(message.get("error", ""))
                gone = any("[Errno %d]" % code in error for code in (errno.ENETDOWN, errno.ENODEV))
                self.error = GONE if gone else error[:120]
                closing = self._client
        if closing is not None:
            closing.close()

    def stop(self, wait=False):
        client = None
        with self._lock:
            thread = self._thread
            if self.running and self.state != STOPPING:
                self._wanted = False
                self.state = STOPPING
                client = self._client
        if client is not None:
            client.close()
        if wait and thread is not None and thread is not threading.current_thread():
            thread.join(10)

    def status(self):
        return dict(self.live, state=self.state, error=self.error, adapter=self.adapter,
                    ack_support=self.ack_support,
                    seconds=int(time.monotonic() - self.started) if self.started and self.running else 0)


class BiscuitLink(NodeLink):
    """Biscuit node mode."""
    LABEL = "Biscuit node"
    LIVE = (SEARCHING, JOINED, SCANNING, SECURE, OLD)

    def __init__(self, device="cardputer", connect=helper_client.connect, diy=False):
        super().__init__(connect=connect, diy=diy)
        self.device = device
        self.tag = False

    @property
    def name(self):
        return self.live.get("name") or ""

    @property
    def firmware(self):
        """What the node tells the Biscuit it is: what the helper says it sends, or what it will be asked to send."""
        return self.live.get("firmware") or FIRMWARE + (TAG if self.tag else "")

    def _begin(self, client, vif):
        try:
            return client.request("biscuit_node", vif=vif, device=self.device, **({"tag": True} if self.tag else {}))
        except helper_client.HelperError as exc:
            if self.tag and "unexpected argument" in str(exc):
                raise helper_client.HelperError(OLD_HELPER)
            raise
