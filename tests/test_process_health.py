import json
from types import SimpleNamespace
import sys
import threading

import pytest

from quartermaster.system import performance, process_health


def sample(cpu=10.0, faults=4, swap=100):
    return dict(rss_bytes=1000, peak_rss_bytes=2000, swap_bytes=swap,
                cpu_seconds=cpu, major_faults=faults)


def test_sampling_is_bounded_and_finish_freezes_process_deltas():
    now, calls = [0.0], []

    def read():
        calls.append(now[0])
        return sample(cpu=10 + now[0], faults=4 + int(now[0]), swap=int(now[0]) * 100)

    health = process_health.ProcessHealth(clock=lambda: now[0], reader=read)
    for _ in range(10000):
        assert health.snapshot()["samples"] == 1
    now[0] = 5.0
    assert health.snapshot()["cpu_seconds"] == 5.0
    now[0] = 6.0
    final = health.snapshot(finish=True)
    assert final["major_faults"] == 6
    assert final["peak_sampled_swap_bytes"] == 600
    now[0] = 100.0
    assert health.snapshot() == final
    assert calls == [0.0, 5.0, 6.0]
    final["rss_bytes"] = -1
    assert health.snapshot()["rss_bytes"] == 1000


def test_unavailable_measurements_leave_recording_counters_working():
    def unavailable():
        raise OSError("proc unavailable")

    health = process_health.ProcessHealth(reader=unavailable)
    counters = performance.DrivePerformance(clock=lambda: 10.0, health=health)
    counters.gps(True)
    counters.batch({"interface": "test"}, {"observations": 3}, 0.1)
    counters.finish()
    saved = counters.snapshot()
    assert "process" not in saved
    assert saved["complete"] and saved["gps_losses"] == 0
    assert saved["radios"][0]["observations"] == 3


def test_report_keeps_only_numeric_process_measurements():
    counters = performance.DrivePerformance(health=process_health.ProcessHealth(reader=sample))
    report = counters.snapshot()
    report["process"].update(name="private process", command="private command", path="private path")
    clean = performance._report(report)
    assert clean["process"] == dict(sample(cpu=0.0, faults=0), samples=1, peak_sampled_swap_bytes=100)
    assert "private" not in json.dumps(clean)


@pytest.mark.parametrize("value", [-1, True, float("nan"), float("inf"), "3"])
def test_invalid_saved_measurements_are_not_accepted(value):
    with pytest.raises(ValueError):
        performance._report({"schema": 1, "process": {"major_faults": value}})


def test_measure_reads_only_fixed_proc_fields_and_caps_file_size(tmp_path, monkeypatch):
    path = tmp_path / "status"
    path.write_text("Name:\tprivate\nVmRSS:\t10 kB\nVmHWM:\t20 kB\nVmSwap:\t3 kB\n")
    monkeypatch.setattr(process_health, "STATUS", path)
    monkeypatch.setitem(sys.modules, "resource", SimpleNamespace(RUSAGE_SELF=0,
        getrusage=lambda _: SimpleNamespace(ru_utime=2.0, ru_stime=1.0, ru_majflt=7)))
    assert process_health.measure() == dict(rss_bytes=10240, peak_rss_bytes=20480, swap_bytes=3072,
                                          cpu_seconds=3.0, major_faults=7)
    path.write_text("x" * 65537)
    assert process_health.measure() == {}
    path.unlink()
    assert process_health.measure() == {}


def test_sampling_never_holds_the_gps_and_scan_counters_lock():
    now, calls = [0.0], []
    entered, release, counted = threading.Event(), threading.Event(), threading.Event()

    def read():
        calls.append(now[0])
        if len(calls) == 2:
            entered.set()
            assert release.wait(5)
        return sample(cpu=10 + now[0])

    health = process_health.ProcessHealth(clock=lambda: now[0], reader=read)
    counters = performance.DrivePerformance(clock=lambda: now[0], health=health)
    now[0] = 5.0
    sampler = threading.Thread(target=counters.snapshot)

    def count():
        counters.gps(True)
        counters.sweep({"interface": "test"}, 1, True, outcome="completed")
        counted.set()

    worker = threading.Thread(target=count)
    try:
        sampler.start()
        assert entered.wait(2)
        worker.start()
        assert counted.wait(1)
    finally:
        release.set()
        sampler.join(3)
        if worker.ident is not None:
            worker.join(3)
    assert not sampler.is_alive() and not worker.is_alive()
    now[0] = 6.0
    counters.finish()
    now[0] = 10.0
    counters.batch({"interface": "test"}, {"observations": 2}, 0.1)
    assert counters.snapshot()["radios"][0]["scan_outcomes"]["completed"] == 1
    counters.finish()
    assert calls == [0.0, 5.0, 6.0]


def test_failed_final_sample_retains_and_freezes_latest_success():
    now = [0.0]

    def read():
        if now[0] == 0 or now[0] >= 6:
            raise OSError("unavailable")
        return sample(cpu=20.0, faults=9)

    health = process_health.ProcessHealth(clock=lambda: now[0], reader=read)
    assert health.snapshot() == {}
    now[0] = 5.0
    valid = health.snapshot()
    assert valid["cpu_seconds"] == 0 and valid["major_faults"] == 0
    now[0] = 6.0
    assert health.snapshot(finish=True) == valid
    now[0] = 20.0
    assert health.snapshot() == valid
