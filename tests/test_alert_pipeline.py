"""Real detector, banner and tone scheduler; an inert backend never plays sound."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch

import pytest

from quartermaster.alerts import drive_watch, recon, tones
from tests.test_core import FIX, NOW
from tests.test_engine import FakeGPS


TARGET = "00:25:DF:00:FA:01"


class FinishedChild:
    """Only the process-control interface; no subprocess, audio file or speaker."""
    def poll(self):
        return 0

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0


class DispatchPlayer(tones.Player):
    def __init__(self, folder):
        super().__init__(folder, popen=self._spawn, cardputer=False)
        self.command = "inert-audio-backend"
        self.dispatches = []
        self.admissions = []
        self._capture_lock = threading.Lock()
        request = self.queue.request

        def admitted(kind, *args, **kwargs):
            accepted = request(kind, *args, **kwargs)
            if accepted:
                # The real player lock remains held here, before dispatch can
                # consume this request on the worker thread.
                with self._capture_lock:
                    self.admissions.append((kind, time.perf_counter_ns()))
            return accepted
        self.queue.request = admitted

    def _spawn(self, argv, **kwargs):
        with self._capture_lock:
            self.dispatches.append((self._request[0], time.perf_counter_ns()))
        return FinishedChild()

    def prepare(self, wanted):
        return None

    def path(self, tone, volume, plain=False):
        return Path("inert-synthetic-alert.wav")

    def route(self, *, alert=False):
        return None

    def captured(self):
        with self._capture_lock:
            return list(self.admissions), list(self.dispatches)


def run_pipeline_probe(folder, *, ingress=None, hold_seconds=0.05, latency_limit=1.0, behavior="normal"):
    """Reusable at full recording history; returns software-phase timings only."""
    sound = DispatchPlayer(folder)
    cfg = {"drive_alert_types": ["mine", "axon"], "drive_alert_sounds": {"mine": "blip", "axon": "blip"},
           "drive_alert_volume": "low", "drive_alert_mute": ["axon"] if behavior == "muted" else []}
    saved_cfg = json.dumps(cfg, sort_keys=True)
    watch = drive_watch.DriveWatch(cfg, FakeGPS(FIX), folder, player=sound, threads=True)
    entered, release = threading.Event(), threading.Event()
    evaluated = threading.Event()
    stamps = {}
    faults = []
    original_fsync, process = drive_watch.wigle.fsync, watch._process

    def observed(item):
        target = item[0] == "wifi" and item[1].get("bssid") == TARGET
        if target:
            stamps["evaluation_ns"] = time.perf_counter_ns()
        result = process(item)
        if target:
            evaluated.set()
        return result

    def blocked_sync(fd):
        try:
            path = os.readlink("/proc/self/fd/%d" % fd)
        except OSError:
            path = ""
        if path == str(watch.log_path) and not entered.is_set():
            entered.set()
            if not release.wait(10):
                raise OSError("synthetic alert sync timeout")
        return original_fsync(fd)

    def feed():
        try:
            if ingress is not None:
                ingress()
        except Exception as exc:
            faults.append(repr(exc))

    watch._process = observed
    feeder = None
    with ExitStack() as patches:
        patches.enter_context(patch.object(drive_watch.wigle, "fsync", blocked_sync))
        try:
            watch.start(NOW)
            watch.offer_external({"category": "mine", "name": "Synthetic prefill",
                                  "confidence": recon.STRONG, "rssi": -50})
            assert entered.wait(3), "Alert writer did not enter the injected sync hold"
            deadline = time.monotonic() + 2
            while not sound.captured()[1] and time.monotonic() < deadline:
                time.sleep(0.002)
            assert sound.captured()[1][0][0] == "mine"
            # The prefill exists only to hold the writer. Remove its displayed
            # banner so the measurement is not the deliberate banner queue's
            # minimum display time; queue fairness has separate burst tests.
            assert watch.hide()
            if behavior == "quiet":
                assert watch.quiet()
            stamps["arrival_ns"] = time.perf_counter_ns()
            watch.offer_wifi([{"bssid": TARGET, "ssid": "", "rssi": -50, "frequency": 2437,
                               "channel": 6, "band": "2.4", "security": "WPA2"}])
            stamps["offer_return_ns"] = time.perf_counter_ns()
            feeder = threading.Thread(target=feed, name="synthetic-recording-ingress", daemon=True)
            feeder.start()
            deadline = time.monotonic() + latency_limit
            ready = False
            while time.monotonic() < deadline:
                view = watch.banner()
                if view is not None and view.get("alert", {}).get("address") == TARGET:
                    stamps.setdefault("banner_observed_ns", time.perf_counter_ns())
                admissions, dispatches = sound.captured()
                for kind, at in admissions:
                    if kind == "axon":
                        stamps.setdefault("queue_admitted_ns", at)
                for kind, at in dispatches:
                    if kind == "axon":
                        stamps.setdefault("backend_dispatch_ns", at)
                ready = evaluated.is_set() and (behavior != "normal" or "backend_dispatch_ns" in stamps)
                if ready and (behavior == "quiet" or "banner_observed_ns" in stamps):
                    break
                time.sleep(0.002)
            assert ready and (behavior == "quiet" or "banner_observed_ns" in stamps), (
                stamps, sound.audio_status(), watch.status())
            assert not release.is_set()
            if behavior == "normal":
                for key in ("evaluation_ns", "queue_admitted_ns", "banner_observed_ns", "backend_dispatch_ns"):
                    assert 0 <= stamps[key] - stamps["arrival_ns"] <= latency_limit * 1e9, (key, stamps)
                assert stamps["backend_dispatch_ns"] >= stamps["queue_admitted_ns"]
            else:
                assert not any(kind == "axon" for kind, _ in sound.captured()[0])
                assert not any(kind == "axon" for kind, _ in sound.captured()[1])
                assert behavior != "quiet" or watch.banner() is None
            remaining = hold_seconds - (time.perf_counter_ns() - stamps["arrival_ns"]) / 1e9
            if remaining > 0:
                release.wait(remaining)
            stamps["release_ns"] = time.perf_counter_ns()
            release.set()
            feeder.join(3)
            assert not feeder.is_alive() and not faults
            assert watch.idle(5)
        finally:
            release.set()
            if feeder is not None:
                feeder.join(3)
            watch.stop()
            sound.stop()
    rows = [json.loads(line) for line in watch.log_path.read_text().splitlines()]
    assert len(rows) == 2 and rows[-1]["address"] == TARGET and rows[-1]["category"] == "axon"
    assert watch.errors == watch.dropped == 0 and watch.status()["storage_written"] == 2
    assert not watch.status()["storage_pending"] and not watch.status()["storage_finishing"]
    assert watch._thread is None and sound._thread is None
    assert json.dumps(cfg, sort_keys=True) == saved_cfg
    return {"behavior": behavior, "arrival_to_ms": {
                key.removesuffix("_ns"): (at - stamps["arrival_ns"]) / 1e6
                for key, at in stamps.items() if key != "arrival_ns"},
            "storage": watch.status(), "audio": sound.audio_status(), "saved_alert_rows": len(rows),
            "limits": "Real detector/banner/ToneQueue scheduler; inert backend, no rendered frame or audible onset"}


@pytest.mark.parametrize("behavior", ["normal", "quiet", "muted"])
@pytest.mark.skipif(sys.platform != "linux", reason="Uses Linux fd identity to stall only alert fsync")
def test_real_wifi_classification_banner_and_dispatch_survive_storage_stall(tmp_path, behavior):
    result = run_pipeline_probe(tmp_path, behavior=behavior)
    assert result["saved_alert_rows"] == 2
