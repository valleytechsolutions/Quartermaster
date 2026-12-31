"""One entry for each finished drive in Logs. The files stay in parts, because the upload sites limit their size."""

from quartermaster.system import performance


def parts(entry):
    """Every file an entry stands for, first part first. An entry for a single file stands for itself."""
    return entry.get("parts") or [entry]


def names(entry):
    return tuple(part["name"] for part in parts(entry))


def _reports(entries):
    """entry index -> the bytes of its performance report. Identical reports have one size, so only those are read."""
    sizes = {}
    for index, entry in enumerate(entries):
        if entry["active"] or entry.get("aircraft") or entry.get("mesh") or entry.get("local"):
            continue
        path = performance.path_for(entry["path"])
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if 0 < size <= performance.MAX_BYTES:
            sizes.setdefault(size, []).append((index, path))
    found = {}
    for same in sizes.values():
        if len(same) < 2:
            continue
        for index, path in same:
            try:
                found[index] = path.read_bytes()
            except OSError:
                pass
    return found


def group(entries):
    """Join the parts of one drive, newest drive first as given.

    Saving a drive writes one report, with its unrounded timings, beside every part. Only byte-identical reports
    that also count more than one part are joined; anything else, such as a recovered recording, stays on its own.
    """
    drives = {}
    for index, raw in _reports(entries).items():
        drives.setdefault(raw, []).append(index)
    joined, dropped = {}, set()
    for indexes in drives.values():
        if len(indexes) < 2:
            continue
        found = performance.read(entries[indexes[0]]["path"])
        if not found or not found.get("complete") or type(found.get("parts")) is not int or \
                len(indexes) > found["parts"]:
            continue
        files = sorted((entries[index] for index in indexes), key=lambda entry: entry["name"])
        first = min(indexes, key=lambda index: entries[index]["name"])
        joined[first] = dict(files[0], size=sum(entry["size"] for entry in files), parts=files)
        dropped.update(set(indexes) - {first})
    return [joined.get(index, entry) for index, entry in enumerate(entries) if index not in dropped]
