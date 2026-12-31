#!/usr/bin/env python3
"""Offline long-drive retention and summary-repair benchmark. No radios or real recordings are opened."""

import argparse
import gc
import json
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import time
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from quartermaster.logbook.tracker import Device, Tracker, WIFI  # noqa: E402
from quartermaster.modes.engine import MAX_TRACKED_EXTREMES, _mend  # noqa: E402

EPOCH = 1800000000
FIX = {"valid": True, "latitude": 35.0, "longitude": -110.0, "accuracy": 5.0}


def retained_devices():
    return sum(isinstance(item, Device) for item in gc.get_objects())


def tracker_retention(count):
    gc.collect()
    existing = retained_devices()
    tracemalloc.start()
    tracker = Tracker(extremes=True, accuracy=lambda fix: fix["accuracy"])
    began = time.perf_counter()
    for index in range(count):
        address = "02:00:%02X:%02X:%02X:%02X" % (
            index >> 24 & 255, index >> 16 & 255, index >> 8 & 255, index & 255)
        tracker.observe(WIFI, address, -60, EPOCH + index, FIX,
                        name="Synthetic %d" % index, security="WPA2", channel=6, frequency=2437, band="2.4")
    ingest_seconds = time.perf_counter() - began
    tracker.take_extremes()
    before, peak = tracemalloc.get_traced_memory()
    began = time.perf_counter()
    gone = tracker.forget(MAX_TRACKED_EXTREMES, EPOCH + count)
    removed = len(gone)
    del gone
    gc.collect()
    upkeep_seconds = time.perf_counter() - began
    after, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    alive = retained_devices() - existing
    result = {"networks": count, "active_devices": len(tracker.devices), "evicted_devices": removed,
              "retained_device_objects": alive, "journal_rows": tracker.kept,
              "traced_before_bytes": before, "traced_after_bytes": after, "traced_peak_bytes": peak,
              "ingest_seconds_with_tracing": round(ingest_seconds, 4),
              "upkeep_seconds_with_tracing": round(upkeep_seconds, 4)}
    assert tracker.summary()["wifi"] == count and tracker.kept == count
    assert tracker.reset_part() == count
    result["reset_rows_preserved"] = True
    return result


def summary_repair(count, repeats):
    # Fixed-size synthetic rows make memory/I/O growth comparable between revisions.
    row = b"synthetic-summary," + b"x" * 237 + b"\n"
    with tempfile.TemporaryDirectory(prefix="quartermaster-bench-") as folder:
        path = Path(folder) / "summary.part"
        with path.open("wb") as stream:
            for _ in range(count):
                stream.write(row)
        durations = []
        tracemalloc.start()
        for _ in range(repeats):
            began = time.perf_counter()
            _mend(path)
            durations.append(time.perf_counter() - began)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        size = path.stat().st_size
        assert size == count * len(row)
        return {"summary_rows": count, "summary_bytes": size, "repair_peak_bytes": peak,
                "repair_median_seconds": round(statistics.median(durations), 6), "rows_preserved": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts", type=int, nargs="+", default=[30000, 100000])
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if any(count < 1 for count in args.counts) or args.repeats < 1:
        parser.error("counts and repeats must be positive")
    print(json.dumps({"scope": "Synthetic Python allocations and local file repair; not device RSS or radio throughput",
                      "python": platform.python_version(), "platform": platform.system(),
                      "results": [{"tracker": tracker_retention(count),
                                   "summary": summary_repair(count, args.repeats)} for count in args.counts]}, indent=2))


if __name__ == "__main__":
    main()
