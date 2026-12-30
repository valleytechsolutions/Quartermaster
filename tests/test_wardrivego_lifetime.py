"""Relay ownership and cancellation without Bluetooth hardware."""
import gc
import json
import sys
import threading
import time
import weakref

from quartermaster.radio import wardrivego


FILTERS = dict(bands=[], min_rssi=-100, hidden=True, ignore_macs=set(), ignore_names=set())
AP = dict(bssid='02:00:00:00:00:01', ssid='Bench', frequency=5180, channel=36,
          rssi=-54, band='5', capabilities='[ESS]')


def test_completed_writes_release_relay_instances_and_threads(tmp_path):
    references = []
    for index in range(30):
        relay = wardrivego.Relay()
        relay._snapshot = tmp_path / f'live-{index}.json'
        references.append(weakref.ref(relay))
        relay.publish([AP], **FILTERS)
        assert relay.flush(timeout=1)
        assert relay.wait(timeout=1)
        assert json.loads(relay.snapshot.read_text())['rows'][0][1]['SSID'] == 'Bench'
        del relay
    gc.collect()
    assert all(reference() is None for reference in references)


def test_stop_is_prompt_but_wait_includes_inflight_writer(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def slow(path, data):
        entered.set()
        assert release.wait(3)

    monkeypatch.setattr(wardrivego, 'write_snapshot', slow)
    relay = wardrivego.Relay()
    relay._enabled = True
    relay._snapshot = tmp_path / 'live.json'
    relay.publish([AP], **FILTERS)
    try:
        assert entered.wait(1)
        began = time.monotonic()
        relay.stop()
        assert time.monotonic() - began < .5
        assert not relay.wait(timeout=.05)
        assert not relay.running and not relay._backlog
        assert relay._backlog_path is None and relay._write_pending is None
    finally:
        release.set()
    assert relay.wait(timeout=1)


def test_failed_writer_releases_its_worker_and_a_later_publish_recovers(tmp_path, monkeypatch):
    relay = wardrivego.Relay()
    relay._snapshot = tmp_path / 'live.json'
    original = wardrivego.write_snapshot

    def fail(path, data):
        raise ValueError('synthetic write failure')

    monkeypatch.setattr(wardrivego, 'write_snapshot', fail)
    relay.publish([AP], **FILTERS)
    assert relay.wait(timeout=1)
    monkeypatch.setattr(wardrivego, 'write_snapshot', original)
    relay.publish([dict(AP, ssid='Recovered')], **FILTERS)
    assert relay.flush(timeout=1) and relay.wait(timeout=1)
    assert json.loads(relay.snapshot.read_text())['rows'][-1][1]['SSID'] == 'Recovered'


def test_private_runtime_outlives_its_pending_file_write(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = wardrivego.write_snapshot
    child = tmp_path / 'worker.py'
    child.write_text('import os,time\nfrom pathlib import Path\n'
                     'p=Path(os.environ["QUARTERMASTER_WARDIVEGO_LIVE"])\n'
                     '(p.parent/"ready").touch()\n'
                     'time.sleep(90)\n')
    monkeypatch.setattr(wardrivego.Relay, 'command', lambda self: [sys.executable, str(child)])

    def slow(path, data):
        entered.set()
        assert release.wait(4)
        assert path.parent.exists()
        original(path, data)

    monkeypatch.setattr(wardrivego, 'write_snapshot', slow)
    relay = wardrivego.Relay()
    relay.set_enabled(True)
    try:
        with relay._changed:
            assert relay._changed.wait_for(lambda: relay._snapshot is not None, timeout=2)
        live = relay.snapshot
        relay.publish([AP], **FILTERS)
        assert entered.wait(1)
        relay.stop()
        assert not relay.wait(timeout=.1)
        assert live.parent.exists()
    finally:
        release.set()
        relay.stop()
        assert relay.wait(timeout=5)
    assert not live.parent.exists()


def test_old_worker_status_and_approval_are_ignored_after_restart(tmp_path):
    relay = wardrivego.Relay()
    live = tmp_path / 'live.json'
    status = tmp_path / 'status.json'
    relay._enabled = True
    relay._snapshot = live
    relay._revision = 1
    status.write_text(json.dumps(dict(connection=1, pending=True)))
    relay._poll_worker(tmp_path, 1)
    old_token = relay.pending_connection
    assert relay.approve(old_token)
    assert json.loads((tmp_path / 'approval.json').read_text()) == {'connection': 1, 'approved': True}
    (tmp_path / 'approval.json').unlink()
    relay.stop()
    # Simulate the next worker reusing its own first subscription number.
    relay._enabled = True
    relay._snapshot = live
    relay._revision += 1
    relay._poll_worker(tmp_path, relay._revision)
    new_token = relay.pending_connection
    assert old_token != new_token and not relay.approve(old_token)
    assert not (tmp_path / 'approval.json').exists()
    relay._poll_worker(tmp_path, 1)
    assert relay.pending_connection == new_token
    assert relay.approve(new_token, False)
    assert json.loads((tmp_path / 'approval.json').read_text()) == {'connection': 1, 'approved': False}
