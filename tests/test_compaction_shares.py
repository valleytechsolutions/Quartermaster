"""A large part is finished a share of its devices at a time, and gives the same log as all at once."""

import csv
import io
import random

import pytest

from quartermaster.logbook import wigle


def journal(tmp_path, rows, seed=1):
    path = wigle.journal_path(tmp_path / "quartermaster_20260101-000000.wigle.csv")
    pick, out = random.Random(seed), io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    for at in range(rows):
        device = pick.randrange(rows // 5)
        name = pick.choice(["", "Net %d" % device, "Net %d" % device, "caf\u00e9, %d" % device, 'say "%d"' % device])
        writer.writerow(["02:00:00:00:%02X:%02X" % (device >> 8, device & 255), name,
                         pick.choice(["", "[WPA2][ESS]", "[ESS]"]), "2026-01-01 00:%02d:%02d" % (at // 600, at // 10 % 60),
                         6, 2437, -pick.randrange(40, 95), 35.1, -110.2, 0, pick.choice(["", "4.0", "90.0"]), "", "",
                         pick.choice(["WIFI", "WIFI", "BLE"])])
        if at % 97 == 0:
            out.write("damaged,row\n")
    path.write_bytes(("WigleWifi-1.6,appRelease=x\n" + ",".join(wigle.COLUMNS) + "\n" + out.getvalue()).encode())
    return path


def finish(path, monkeypatch, share, names):
    monkeypatch.setattr(wigle, "SHARE_BYTES", share)
    chosen, log = [], wigle.log_of(path)
    counts = wigle.compact(path, log, names, selected=chosen.append)
    return counts, chosen, log.read_bytes()


def rename(kind, mac, ssid, auth):
    if mac.endswith("7"):
        return None
    return (ssid + " x", auth) if mac.endswith("3") else (ssid, auth)


@pytest.mark.parametrize("names", [None, rename])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_shares_give_the_same_log_counts_and_order(tmp_path, monkeypatch, names, seed):
    path = journal(tmp_path, 3000, seed)
    whole = finish(path, monkeypatch, 1 << 30, names)
    shared = finish(path, monkeypatch, path.stat().st_size // 7, names)
    assert shared == whole and len(whole[1]) == sum(whole[0].values()) > 500


def test_every_kept_row_has_its_devices_last_name(tmp_path, monkeypatch):
    path = journal(tmp_path, 3000)
    last = {}
    for row in csv.reader(path.read_text(encoding="utf-8").splitlines()[2:]):
        if len(row) == len(wigle.COLUMNS):
            known = last.setdefault((row[13], row[0]), ["", ""])
            known[:] = row[1] or known[0], row[2] or known[1]
    _, _, log = finish(path, monkeypatch, 40_000, None)
    for row in csv.reader(log.decode().splitlines()[2:]):
        assert [row[1], row[2]] == last[(row[13], row[0])]


def test_a_journal_with_only_damaged_rows_is_kept(tmp_path, monkeypatch):
    path = journal(tmp_path, 5)
    path.write_bytes(b"\n".join(path.read_bytes().split(b"\n")[:2]) + b"\n" + b"damaged,row\n" * 500)
    with pytest.raises(OSError):
        finish(path, monkeypatch, 1000, None)
    assert path.exists() and not wigle.log_of(path).exists()
