"""A driver may reject owned scans while its ordinary scan path remains usable."""

import errno
import socket
import subprocess
import threading
from types import SimpleNamespace

import pytest

from quartermaster.radio import helper_client, managed_scan, shared_scan, wifi
from tests import test_exclusive_scans as exclusive
from tests.test_shared_scan import Harness, radio

owned = exclusive.owned


@pytest.fixture
def owned_shared(owned):
    """Keep the helper, lease worker protocol and proxy; replace OS I/O."""
    radios, helper, _ = owned
    lease, system, journal, _, order, client_type = exclusive.integrated_lease(owned)
    lease.connect = lambda: (client_type(helper.open_session(lambda _: None)), "ready", "")
    workers = []

    class LocalProxy(managed_scan.Proxy):
        def _start(self):
            self._disconnect()
            for worker in workers:
                worker.join(2)
                assert not worker.is_alive()
            parent, child = socket.socketpair()
            parent.settimeout(2)
            self.sock = parent

            def serve():
                try:
                    managed_scan.serve(child, lease)
                finally:
                    child.close()

            worker = threading.Thread(target=serve, daemon=True)
            workers.append(worker)
            worker.start()

    adapter = dict(radio(1, [2412, 5180]), ifindex=2)
    test = Harness([adapter], cfg={"wifi_channel_priority": "auto"})
    test.subject.proxy_class = LocalProxy
    yield test, radios, helper, system, journal, order
    radios.abort.clear()
    radios.events.completed = True
    test.finish()
    for worker in workers:
        worker.join(2)
        assert not worker.is_alive()


def prepare(source, test):
    plan = source.get("scan_plan")
    return plan.prepare(source, test.halt) if plan is not None else source


def test_auto_rejecting_scan_abort_returns_to_ordinary_only_after_real_release(owned_shared, monkeypatch):
    test, radios, helper, system, journal, order = owned_shared
    pinned = None
    for attempt in range(1, shared_scan.MAX_PHYSICAL_FAILURES + 1):
        radios.abort.append((1, "command failed: Operation not supported (-95)"))
        source = test.sources()[0]
        pinned = pinned or source
        with pytest.raises(wifi.ScanUnavailable) as failure:
            prepare(source, test)
        source["scan_plan"].failed(source, failure.value)
        assert source["scan_plan"].proxy.state in ("fallback", "restored")
        assert system.props["Managed"] and not journal.rows and not helper.exclusive
        assert order.index("exclusive_release") < order.index("managed:True")
        assert not any("trigger" in call for call in radios.calls)
        test.now += shared_scan.RETRY_SECONDS * attempt + 1

    resumed = prepare(test.sources()[0], test)
    assert "scan_freqs" not in resumed and "helper" not in resumed
    assert resumed.get("scan_policy", "auto") == "auto"
    # A scanner may still hold the pre-refresh controller at its next boundary.
    resumed_pinned = prepare(pinned, test)
    assert "scan_freqs" not in resumed_pinned and "helper" not in resumed_pinned
    assert order.count("exclusive_start") == shared_scan.MAX_PHYSICAL_FAILURES

    calls, requests = [], []
    text = radios.scan_text + "\tlast seen: 10 ms ago\n"

    def run(args, **options):
        calls.append(args)
        assert system.props["Managed"] and not journal.rows and not helper.exclusive
        if args == ["iw", "dev", "wlan1", "scan"]:
            return subprocess.CompletedProcess(args, 1, "", "command failed: Operation not permitted (-1)")
        assert args == ["iw", "dev", "wlan1", "scan", "dump"]
        return subprocess.CompletedProcess(args, 0, text.encode(), b"")

    def request():
        requests.append("NetworkManager scan")
        return True

    def advance(seconds):
        test.now += seconds

    monkeypatch.setattr(wifi.shutil, "which", lambda name: "/usr/bin/" + name)
    for adapter in (test.sources()[0], pinned):
        scanner = wifi.AdapterScanner(adapter, runner=run, clock=lambda: test.now,
            requester=SimpleNamespace(request=request, last_error="", close=lambda: None),
            health_reader=lambda *_: {"rfkill": "", "admin_up": True})
        scanner.sleep = advance
        try:
            assert [row["ssid"] for row in scanner.scan()] == ["Harbor"]
            assert scanner.method == "nm+iw" and scanner.sweeps == 1
        finally:
            scanner.close()
    assert len(requests) == 2 and len(calls) == 6


def test_auto_uncertain_scan_with_unsupported_abort_stays_paused(owned_shared):
    test, radios, helper, system, journal, order = owned_shared
    source = test.sources()[0]
    request = prepare(source, test)
    radios.events.completed = OSError(errno.ETIMEDOUT, "scan completion timed out")
    radios.abort.extend([(1, "command failed: Operation not supported (-95)")] * 100)
    with pytest.raises(helper_client.HelperError) as failure:
        request["helper"].request("scan", iface="wlan1", freqs=request["scan_freqs"])
    source["scan_plan"].failed(request, failure.value)
    assert source["scan_plan"].proxy.state == "pending"
    assert not system.props["Managed"] and journal.rows and helper.exclusive
    with pytest.raises(shared_scan._Transition):
        prepare(test.sources()[0], test)
    with pytest.raises(shared_scan._Transition):
        prepare(source, test)
    assert "managed:True" not in order
