"""Rotating Bluetooth deduplication must not retain evicted device graphs."""

import gc
import weakref

from quartermaster.alerts import drive_watch
from tests.fakes import Clock
from tests.test_drive_watch import FLIPPER_BLE, watch


def item(number):
    return dict(FLIPPER_BLE, address="C0:00:00:%02X:%02X:%02X" %
                (number >> 16, (number >> 8) & 255, number & 255), address_type=1)


def observe(subject, clock, number):
    clock.advance(.001)
    sample = item(number)
    subject._process(("ble", sample))
    return subject.devices[("ble", 1, sample["address"])]


def test_thirty_thousand_rotating_addresses_keep_only_bounded_live_device_records(tmp_path, monkeypatch):
    clock = Clock()
    subject = watch(tmp_path, clock, drive_alert_types=["hacker"], drive_alert_tones=False)
    written = []
    monkeypatch.setattr(subject, "_write", lambda record: written.append(record["address"]))
    references = []
    try:
        for number in range(30000):
            references.append(weakref.ref(observe(subject, clock, number)))
            if number + 1 in (8000, 15000, 30000):
                gc.collect()
                assert sum(reference() is not None for reference in references) == drive_watch.MAX_DEVICES
                assert len(subject.devices) == drive_watch.MAX_DEVICES
                assert len(subject._cache) == drive_watch.CLASSIFICATION_CACHE_LIMIT
                assert all(len(drive_watch._handoff_children(device.get("handed_to"))) <= drive_watch.MAX_DEVICES
                           for device in subject.devices.values())
        assert len(written) == 30000 and len(set(written)) == 30000
        alerts = subject.alert_list()
        assert len(alerts) == 1 and alerts[0]["count"] == 30000
        assert subject.dropped == 0
    finally:
        subject.stop()


def test_evicted_ancestor_and_descendant_are_not_owned_by_handoff_links(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_watch, "MAX_DEVICES", 3)
    clock = Clock()
    subject = watch(tmp_path, clock, drive_alert_types=["hacker"], drive_alert_tones=False)
    monkeypatch.setattr(subject, "_write", lambda record: None)
    try:
        ancestor = observe(subject, clock, 0)
        descendant = observe(subject, clock, 1)
        parent_ref, child_ref = weakref.ref(ancestor), weakref.ref(descendant)
        followers = ancestor["handed_to"]
        assert drive_watch._handed(descendant) is ancestor
        assert drive_watch._handoff_children(followers) == [descendant]
        del ancestor, descendant
        for number in range(2, 6):
            observe(subject, clock, number)
        gc.collect()
        assert parent_ref() is None and child_ref() is None
        assert not drive_watch._handoff_children(followers)
        assert len(subject.devices) == 3
        oldest = next(iter(subject.devices.values()))
        assert drive_watch._handed(oldest) is None
    finally:
        subject.stop()


def test_multiple_live_followers_replay_and_expired_followers_are_pruned(tmp_path, monkeypatch):
    clock = Clock()
    subject = watch(tmp_path, clock, drive_alert_types=["hacker"], drive_alert_tones=False)
    monkeypatch.setattr(subject, "_write", lambda record: None)
    try:
        parent = observe(subject, clock, 0)
        first = observe(subject, clock, 1)
        second = observe(subject, clock, 2)
        drive_watch._link_handoff(parent, second)
        followers = parent["handed_to"]
        assert drive_watch._handoff_children(followers) == [first, second]
        observe(subject, clock, 0)
        assert len(subject.alert_list()) == 3
        assert first["hits"] == second["hits"] == 1
        assert drive_watch._handed(first) is drive_watch._handed(second) is None
        first_reference = weakref.ref(first)
        subject.devices.pop(("ble", 1, item(1)["address"]))
        del first
        gc.collect()
        assert first_reference() is None
        assert drive_watch._handoff_children(followers) == [second]
    finally:
        subject.stop()


def test_expired_single_follower_is_replaced_without_retaining_its_evidence():
    parent = drive_watch._Device()
    first = drive_watch._Device()
    drive_watch._link_handoff(parent, first)
    reference = weakref.ref(first)
    del first
    gc.collect()
    assert reference() is None
    second = drive_watch._Device()
    drive_watch._link_handoff(parent, second)
    assert drive_watch._handoff_children(parent["handed_to"]) == [second]
    assert drive_watch._handed(second) is parent


def test_live_predecessor_reappearance_replays_child_as_a_distinct_device(tmp_path, monkeypatch):
    clock = Clock()
    subject = watch(tmp_path, clock, drive_alert_types=["hacker"], drive_alert_tones=False)
    records = []
    monkeypatch.setattr(subject, "_write", records.append)
    try:
        first = observe(subject, clock, 0)
        second = observe(subject, clock, 1)
        assert drive_watch._handed(second) is first
        assert len(subject.alert_list()) == 1
        observe(subject, clock, 0)
        assert drive_watch._handed(second) is None
        assert second["alert"] is not first["alert"]
        assert {alert["address"] for alert in subject.alert_list()} == {item(0)["address"], item(1)["address"]}
        assert any(record["address"] == item(1)["address"] and record["alert"] for record in records)
        assert second["hits"] == 1  # A replay is not another radio observation.
    finally:
        subject.stop()


def test_dead_predecessor_detaches_replay_without_erasing_existing_alert(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_watch, "MAX_DEVICES", 2)
    clock = Clock()
    subject = watch(tmp_path, clock, drive_alert_types=["hacker"], drive_alert_tones=False)
    monkeypatch.setattr(subject, "_write", lambda record: None)
    try:
        reference = weakref.ref(observe(subject, clock, 0))
        second = observe(subject, clock, 1)
        shown = second["alert"]
        observe(subject, clock, 2)
        gc.collect()
        assert reference() is None and drive_watch._handed(second) is None
        observe(subject, clock, 1)
        assert "handed" not in second and "replay" not in second
        assert second["alert"] is shown
        assert len(subject.alert_list()) == 2  # The live second/third pair still separates on reappearance.
    finally:
        subject.stop()
