"""A returning netdevice cannot inherit an in-flight scan's results or worker."""
import threading
from types import SimpleNamespace

import pytest

from quartermaster.radio import wifi


def radio(index=4, **more):
    return dict(interface="wlan1", phy="phy1", ifindex=index, usb_id="0e8d:7961", driver="mt7921u",
                radio_id="wifi:" + "1" * 32, **more)


class Scanner(wifi.AdapterScanner):
    def __init__(self, adapter):
        super().__init__(adapter, requester=SimpleNamespace(close=lambda: None),
                         health_reader=lambda *args: {"rfkill": "", "admin_up": True})


@pytest.mark.parametrize("stop_queued", [False, True])
def test_new_ifindex_discards_old_batches_and_waits_for_old_cleanup_before_scanning(stop_queued):
    entered, release, closing, cleaned, next_scan = (threading.Event() for _ in range(5))
    heard, measured, order = [], [], []

    class Held(Scanner):
        def _scan(self):
            index = self.scan_adapter["ifindex"]
            order.append(("scan", index))
            if index == 4:
                entered.set()
                assert release.wait(3)
                self.handover([4])
            else:
                next_scan.set()
            self._scan_outcome = "completed"
            return [index]

        def close(self):
            if self.adapter["ifindex"] == 4:
                closing.set()
                assert cleaned.wait(3)
            super().close()
            order.append(("closed", self.adapter["ifindex"]))

    received = threading.Event()
    def sink(rows, adapter):
        heard.append((rows, adapter["ifindex"]))
        received.set()
    fleet = wifi.WifiFleet([radio()], sink, interval=60, scanner=Held)
    fleet.performance = SimpleNamespace(sweep=lambda adapter, *args, **kw: measured.append(adapter["ifindex"]))
    stopped = None
    fleet.start()
    try:
        assert entered.wait(2)
        original = fleet.scanners[0]
        fleet.refresh([radio(104)])
        assert original.halt.is_set() and fleet.scanners[0] is not original
        release.set()
        assert closing.wait(2)
        assert not next_scan.is_set() and heard == [] and measured == [4]
        if stop_queued:
            stopped = threading.Thread(target=fleet.stop)
            stopped.start()
            assert fleet.stopped.wait(2)
        cleaned.set()
        if stopped is not None:
            stopped.join(2)
            assert not stopped.is_alive() and not next_scan.is_set() and heard == []
        else:
            assert received.wait(2)
            assert heard == [([104], 104)] and measured == [4, 104]
            assert order.index(("closed", 4)) < order.index(("scan", 104))
    finally:
        release.set()
        cleaned.set()
        fleet.stop()
        if stopped is not None:
            stopped.join(2)
    assert not fleet._workers and not fleet._ifindices


@pytest.mark.parametrize("failed", [False, True])
def test_same_attachment_refresh_keeps_each_partial_final_and_metric_with_its_plan(failed):
    entered, release, next_scan = (threading.Event() for _ in range(3))
    heard, measured, prepared = [], [], []

    def plan(name):
        def prepare(adapter, halt):
            prepared.append(name)
            return dict(adapter, assignment=name)
        return SimpleNamespace(prepare=prepare, release=lambda _: None, failed=lambda *args: None)

    class Held(Scanner):
        def _scan(self):
            name = self.scan_adapter["assignment"]
            if name == "old":
                entered.set()
                assert release.wait(3)
                self.handover([name])
                if failed:
                    raise wifi.ScanUnavailable("synthetic old-plan failure")
            self._scan_outcome = "completed"
            return [name]

    def sink(rows, adapter):
        heard.append((rows[0], adapter["assignment"]))
        if rows[0] == "new":
            next_scan.set()
    fleet = wifi.WifiFleet([radio(scan_plan=plan("old"))], sink, interval=.01, scanner=Held)
    fleet.performance = SimpleNamespace(sweep=lambda adapter, *args, **kw: measured.append(adapter["assignment"]))
    fleet.start()
    try:
        assert entered.wait(2)
        original = fleet.scanners[0]
        fleet.refresh([radio(scan_plan=plan("new"), label="updated inventory")])
        assert fleet.scanners == [original] and not original.halt.is_set()
        release.set()
        assert next_scan.wait(2)
        expected = [("old", "old")] * (1 if failed else 2) + [("new", "new")]
        assert heard[:len(expected)] == expected
        assert measured[:2] == prepared[:2] == ["old", "new"]
    finally:
        release.set()
        fleet.stop()


MISSING = object()


@pytest.mark.parametrize("initial,unknown", [(4, v) for v in (MISSING, None, True, 0, -1, "4", 2**31)] + [(None, None)],
                         ids=["missing", "none", "bool", "zero", "negative", "string", "oversized", "initial-unknown"])
def test_unknown_index_never_restarts_or_erases_last_confirmed_attachment(initial, unknown):
    entered, release = threading.Event(), threading.Event()

    class Held(Scanner):
        def _scan(self):
            entered.set()
            assert release.wait(3)
            return []

    fleet = wifi.WifiFleet([radio(initial)], lambda *args: None, interval=60, scanner=Held)
    fleet.start()
    try:
        assert entered.wait(2)
        original = fleet.scanners[0]
        incomplete = radio(unknown)
        if unknown is MISSING:
            incomplete.pop("ifindex")
        for adapter in (incomplete, incomplete, radio()):
            fleet.refresh([adapter])
            assert fleet.scanners == [original] and not original.halt.is_set()
        fleet.refresh([incomplete])
        fleet.refresh([radio(104)])
        assert original.halt.is_set() and fleet.scanners[0] is not original
    finally:
        release.set()
        fleet.stop()
