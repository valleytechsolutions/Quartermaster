"""The final summary fills in each set-aside line's row count without parsing the line, and changes nothing else."""

import csv
import io

import pytest

from quartermaster.logbook import wigle
from quartermaster.modes import engine

NAMES = ("Home", "", "a,b", 'say "hi"', "caf\u00e9, 2", "  spaced ", "'=1+1", "tab\there")


def lines(names=NAMES):
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(
        ["02:00:00:00:00:%02x" % i, "WIFI", name, "[WPA2][ESS]", 6, 2437, "2.4", "2026-01-01 00:00:00",
         "2026-01-01 00:00:09", 4, 0, -50, 35.1, -110.2, "2026-01-01 00:00:01", -80, 35.2, -110.3,
         "2026-01-01 00:00:09", i + 7] for i, name in enumerate(names))
    return out.getvalue()


def test_filled_lines_match_what_the_parser_and_writer_make():
    text, wanted, made = lines(), io.StringIO(), []
    writer = csv.writer(wanted, lineterminator="\n")
    for row in csv.reader(io.StringIO(text)):
        visit = int(row.pop())
        row[engine._ROWS_AT] = visit * 2
        writer.writerow(row)
    for front, back, visit in engine._aside_rows(io.StringIO(text)):
        made.append("%s,%d,%s\n" % (front, visit * 2, back))
    assert "".join(made) == wanted.getvalue()


@pytest.mark.parametrize("damage", [
    lambda line: line.replace(",WIFI", "", 1),
    lambda line: line.rstrip("\n") + ",9\n",
    lambda line: line.rpartition(",")[0] + ",x\n",
    lambda line: "\n",
])
@pytest.mark.parametrize("name", ["Home", "a,b"])
def test_a_damaged_line_is_refused(damage, name):
    with pytest.raises(ValueError):
        list(engine._aside_rows(io.StringIO(lines(["ok"]) + damage(lines([name])))))


@pytest.mark.parametrize("name", NAMES)
def test_a_kept_row_takes_its_last_name_and_keeps_every_other_field(name):
    out = io.StringIO()
    row = ["02:00:00:00:00:01", name, "[ESS]", "2026-01-01 00:00:00", "6", "2437", "-50", "35.1", "-110.2", "0",
           "5.0", "", "", "WIFI"]
    csv.writer(out, lineterminator="\n").writerow(row)
    assert wigle._named(out.getvalue(), name, "[ESS]") == out.getvalue()
    changed = next(csv.reader([wigle._named(out.getvalue(), "new, name", "[WPA2]")]))
    assert changed == [row[0], "new, name", "[WPA2]", *row[3:]]
