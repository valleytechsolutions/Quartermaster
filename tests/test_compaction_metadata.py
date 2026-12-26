"""Memory sharing must preserve every selected row and its final metadata."""
import csv

from quartermaster.logbook import wigle


def test_shared_metadata_has_a_fixed_capacity_and_never_retains_oversized_text():
    pool = {}
    first = wigle._shared_text("Repeated network", pool)
    for number in range(1000):
        value = "Unique network %d" % number
        assert wigle._shared_text(value, pool) == value
    assert len(pool) == 128
    assert wigle._shared_text(first.encode().decode(), pool) is first
    before = dict(pool)
    for number in range(100):
        value = "Very long network %d " % number + "雪" * 300
        assert wigle._shared_text(value, pool) == value
    assert pool == before
    empty = {}
    assert wigle._shared_text("x" * 257, empty) == "x" * 257 and not empty


def test_compaction_preserves_varied_names_types_and_offsets_beyond_common_metadata_pool(tmp_path):
    journal, destination = tmp_path / "input.part", tmp_path / "output.csv"
    expected, offsets = {}, []
    with journal.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(wigle.pre_header())
        writer.writerow(wigle.COLUMNS)
        for number in range(180):
            mac = "02:00:00:00:00:%02x" % number
            for kind in ("WIFI", "BLE", "BT"):
                name = ('Repeated,"雪"' if number % 3 == 0 else "Name-%d-%s" % (number, kind))
                auth = "[ESS]" if number % 3 == 0 else "Capability-%d-%s" % (number, kind)
                if number % 7 == 0:
                    name, auth = name + "x" * 300, auth + "y" * 300
                expected[(kind, mac)] = name, auth
                for signal, seen_name, seen_auth in ((-50, "old", "old"), (-80, name, auth), (-60, "", "")):
                    offsets.append(stream.tell())
                    writer.writerow([mac, seen_name, seen_auth, "2026-12-25 12:00:00", 1, 2412,
                                     signal, 25, -77, 10, 3, "retained payload", "", kind])
    selected = []
    counts = wigle.compact(journal, destination, selected=selected.append)
    assert counts == {key: 2 for key in expected}
    assert selected == [offset for index, offset in enumerate(offsets) if index % 3 != 2]
    with destination.open(encoding="utf-8", newline="") as stream:
        next(stream)
        saved = list(csv.DictReader(stream))
    assert len(saved) == len(expected) * 2
    for row in saved:
        assert (row["SSID"], row["AuthMode"]) == expected[(row["Type"], row["MAC"])]
        assert row["RSSI"] in ("-50", "-80") and row["RCOIs"] == "retained payload"
