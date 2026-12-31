"""Logs: every wardrive log, its upload state on each site, and its contents."""

import calendar
import os
import re
import threading
import time

from quartermaster.system.language import message as ui_message
from quartermaster.aircraft import adsb
from quartermaster.logbook import drives, unlocated, wigle
from quartermaster.lora import mesh
from quartermaster.online import accounts, uploads
from quartermaster.system import faults
from quartermaster.ui.gfx import (AMBER, BG, CYAN, FAINT, GOLD, GREEN, LINE, MUTED, RED,
                                  TEXT, W, font)
from quartermaster.ui.screens.base import TOP, WHITE, Details, ListMixin, Screen, empty_state, plural, size_text, when
from quartermaster.ui.screens.dialogs import Picker
from quartermaster.ui.screens.report import LogReport
from quartermaster.ui.screens.uploads import Uploads, open_clock, upload_line


STAMP = re.compile(r"quartermaster_(\d{8})-(\d{6})")


SITE_SHORT = {"wigle": "WiGLE", "wdgwars": "WDG", "wardrift": ui_message("DRIFT")}
LOG_TYPES = ("all", "wifi", "aircraft", "mesh")
TYPE_NAMES = {"all": ui_message("All"), "wifi": ui_message("Wi-Fi / BT"), "aircraft": ui_message("Aircraft"), "mesh": ui_message("Mesh")}
COUNT_CACHE_SIZE = 32
_counts = {}
_counting = threading.Lock()


def entry_active(app, entry):
    check = getattr(app, "is_active_log", None)
    return bool(check(entry["path"])) if check is not None else entry["path"] == app.active_log()


def drive_marks(app, entry, saved=None):
    """Per site, one mark for all the files of an entry: it is only done once every part is."""
    found = [app.uploader.marks(name, saved) for name in drives.names(entry)]
    if len(found) == 1:
        return found[0]
    out = {}
    for service in uploads.SERVICES:
        states = {marks[service] for marks in found}
        out[service] = next((state for state in ("rejected", "waiting", "", "done") if state in states), "none")
    return out


def upload_names(entry):
    """What to ask the uploader for: one name, or the names of all parts of the drive."""
    names = drives.names(entry)
    return names[0] if len(names) == 1 else names


def upload_entry(app, entry, *, service=None):
    """Upload a saved file only when it has a configured destination and still needs sending."""
    if entry.get("local") or unlocated.is_local(entry["path"]):
        return app.toast(ui_message("Local records without GPS are never uploaded"), AMBER, 5)
    ready = accounts.ready(app.accounts())
    if ready and entry_active(app, entry):
        return app.toast(ui_message("Still recording. It is sent after the wardrive stops."), AMBER)
    relevant = set(ready).intersection(uploads.sites(entry["name"]))
    if service is not None:
        if service not in uploads.sites(entry["name"]):
            return app.toast(ui_message("Not for %s") % accounts.SERVICE_NAMES[service], AMBER)
        relevant.intersection_update((service,))
        if service not in ready:
            return app.toast(ui_message("Save the %s key first") % accounts.SERVICE_NAMES[service], AMBER, 4)
    if not relevant and (entry.get("aircraft") or entry.get("mesh")):
        return app.toast(ui_message("Add a WDGWars or Wardrift key under Settings > Keys"), AMBER, 5)
    marks = drive_marks(app, entry, app.accounts())
    if relevant and not any(marks[site] in ("waiting", "rejected") for site in relevant):
        return app.toast(ui_message("Nothing to send for this log"), AMBER)
    if service is None:
        app.upload_now(upload_names(entry))
    else:
        app.upload_now(upload_names(entry), service=service)


def choose_upload_site(app, entry=None):
    """Choose a destination without changing automatic uploads or already queued work."""
    if entry is not None:
        if entry.get("local") or unlocated.is_local(entry["path"]):
            return app.toast(ui_message("Local records without GPS are never uploaded"), AMBER, 5)
        if entry_active(app, entry):
            return app.toast(ui_message("Still recording. It is sent after the wardrive stops."), AMBER)
    services = uploads.sites(entry["name"]) if entry is not None else uploads.SERVICES
    saved = app.accounts()
    options = [(service, accounts.SERVICE_NAMES[service],
                "" if accounts.configured(saved, service) else ui_message("No key saved")) for service in services]
    title = ui_message("Upload this log to") if entry is not None else ui_message("Upload all saved to")
    selected = (lambda service: upload_entry(app, entry, service=service)) if entry is not None else \
        (lambda service: app.upload_now(service=service))
    app.push(Picker(title, options, on_select=selected))


def log_epoch(name):
    match = STAMP.match(name)
    if not match:
        return None
    try:
        return calendar.timegm(time.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S"))
    except ValueError:
        return None


def line_count(path, headers, cancelled=None):
    return wigle.count_lines(path, headers, cancelled=cancelled)


def count_stamp(path):
    try:
        info = path.stat()
        return str(path), info.st_size, info.st_mtime_ns, info.st_ctime_ns
    except OSError:
        return str(path), None


def upload_mark(c, x, y, mark):
    """One dot per site: green sent, amber waiting, red refused, hollow when no key is saved."""
    box = (x - 4, y, x + 4, y + 8)
    if mark == "done":
        c.draw.ellipse(box, fill=GREEN)
    elif mark == "rejected":
        c.draw.ellipse(box, fill=RED)
    elif mark == "waiting":
        c.draw.ellipse(box, outline=AMBER, width=2)
    elif mark == "none":
        c.line((x - 3, y + 4, x + 3, y + 4), fill=FAINT)
    else:
        c.draw.ellipse(box, outline=LINE, width=1)


class Logs(Screen, ListMixin):
    """Every log with where it went, under one line on how the uploads stand. S opens the upload sites."""

    title = ui_message("Logs").upper()
    VISIBLE = 6
    refresh = 2.0
    COLUMNS = (222, 256, 290)
    LIST_TOP = TOP + 24

    def __init__(self, kind="all"):
        self.index = self.top = 0
        self.kind = kind if kind in LOG_TYPES else "all"
        self.title = ui_message("Logs").upper() if self.kind == "all" else TYPE_NAMES[self.kind].upper() + ui_message(" LOGS")

    def files(self, app):
        files = app.log_files()
        if self.kind == "all":
            return files
        if self.kind == "wifi":
            return [entry for entry in files if not (entry.get("aircraft") or entry.get("mesh"))]
        return [entry for entry in files if entry.get(self.kind)]

    def empty_words(self):
        if self.kind == "aircraft":
            return (ui_message("No aircraft wardrive logs"), ui_message("Record a wardrive with GPS and aircraft, then Stop + save. "
                    "Viewer captures are separate local files."))
        if self.kind == "mesh":
            return (ui_message("No mesh wardrive logs"), ui_message("Record a wardrive or LoRa wardrive with GPS and decoded nodes, "
                    "then Stop + save. Packet and chat views are not upload logs."))
        if self.kind == "wifi":
            return ui_message("No Wi-Fi / BT logs yet"), ui_message("Record a wardrive with GPS, then Stop + save.")
        return (ui_message("No wardrives saved yet"),
                ui_message("Start a wardrive from the menu. Each one is saved as a WiGLE file in quartermaster/logs."))

    def hints(self, app):
        files = self.files(app)
        if not files:
            return [("Tab", ui_message("Type")), ("S", ui_message("Sites")), ("Esc", ui_message("Back"))]
        self.clamp(len(files), self.VISIBLE)
        send = []
        if self.kind == "all":
            if any(not entry.get("local") for entry in files):
                send = [("U", (ui_message("Upload all saved") if app.square else ui_message("Upload all"))),
                        ("T", (ui_message("Upload to…") if app.square else ui_message("To…")))]
        elif not files[self.index].get("local"):
            send = [("U", (ui_message("Upload this log") if app.square else ui_message("Upload"))),
                    ("T", (ui_message("Upload to…") if app.square else ui_message("To…")))]
        return [("OK", ui_message("Details"))] + send + [("Tab", ui_message("Type")), ("S", ui_message("Sites")), ("Esc", ui_message("Back"))]

    def render(self, c, app):
        files = self.files(app)
        status = app.upload_status()
        # The wait for the next try counts down by the second. Nothing else here changes that fast.
        self.refresh = 1.0 if status["next_try"] and not status["current"] else 2.0
        if not files:
            empty_state(c, "folder", *self.empty_words())
            return
        local_only = all(entry.get("local") for entry in files)
        if local_only:
            c.text((8, TOP - 2), ui_message("Local records without GPS are never uploaded"),
                   font("bold", 10), AMBER, width=W - 16)
        elif self.kind == "all":
            self.clamp(len(files), self.VISIBLE)
            upload_line(c, app, status, "" if app.square else ui_message("Press U to send"))
        else:
            sites = ui_message("WiGLE + WDGWars + Wardrift") if self.kind == "wifi" else ui_message("WDGWars + Wardrift")
            c.text((8, TOP - 2), sites, font("bold", 10), MUTED, width=W - 100)
            c.text_right(W - 8, TOP - 1, ui_message("Automatic") if status["auto"] else ui_message("Manual"), font("ui", 9), MUTED)
        c.line((8, TOP + 11, W - 8, TOP + 11))
        c.text((11, TOP + 14), plural(len(files), "log"), font("bold", 7), FAINT)
        c.text((116, TOP + 14), TYPE_NAMES[self.kind], font("bold", 7), GOLD)
        if not local_only:
            for x, service in zip(self.COLUMNS, uploads.SERVICES):
                c.text_center(x, TOP + 14, SITE_SHORT[service], font("bold", 7), FAINT)
        self.clamp(len(files), self.VISIBLE)
        saved = app.accounts()
        for row, entry in enumerate(files[self.top:self.top + self.VISIBLE]):
            y = self.LIST_TOP + row * 17
            if self.top + row == self.index:
                c.select(y, 15)
            c.text((11, y + 2), when(entry["epoch"]), font("mono", 10), TEXT)
            if entry["active"]:
                c.pill(116, y + 2, "REC", font("monob", 8), WHITE, (150, 24, 28), height=11)
                continue
            if entry.get("aircraft"):
                c.pill(116, y + 2, "AIR", font("monob", 8), BG, GOLD, height=11)
            elif entry.get("mesh"):
                c.pill(116, y + 2, "MESH", font("monob", 8), BG, CYAN, height=11)
            elif entry.get("local"):
                c.pill(116, y + 2, "LOCAL", font("monob", 8), BG, AMBER, height=11)
            c.text_right(196, y + 3, size_text(entry["size"]), font("mono", 9), MUTED)
            if not local_only:
                marks = drive_marks(app, entry, saved)
                for x, service in zip(self.COLUMNS, uploads.SERVICES):
                    upload_mark(c, x, y + 4, marks[service])
        self.scrollbar(c, len(files), self.VISIBLE, y0=self.LIST_TOP)

    def handle(self, key, app):
        if open_clock(key, app):
            return True
        if key.name == "TAB":
            if not key.repeat:
                self.__init__(LOG_TYPES[(LOG_TYPES.index(self.kind) + 1) % len(LOG_TYPES)])
            return True
        files = self.files(app)
        self.clamp(len(files), self.VISIBLE)
        if self.move(key, len(files), self.VISIBLE):
            return True
        if key == "ENTER" and files:
            app.push(LogDetail(files[self.index]))
        elif key == "U" and files:
            if self.kind == "all" and any(not entry.get("local") for entry in files):
                app.upload_now()
            else:
                upload_entry(app, files[self.index])
        elif key == "T" and files:
            if self.kind == "all" and any(not entry.get("local") for entry in files):
                choose_upload_site(app)
            else:
                choose_upload_site(app, files[self.index])
        elif key == "S":
            app.push(Uploads())
        else:
            return super().handle(key, app)
        return True


class LogDetail(Details):
    def __init__(self, entry):
        super().__init__(ui_message("LOCAL RECORDING") if entry.get("local") else
                         ui_message("AIRCRAFT LOG") if entry.get("aircraft") else ui_message("MESH LOG") if entry.get("mesh") else "LOG")
        self.entry = entry
        self.counts = None
        self.worker = None
        self.gone = False
        self.count_note = ""

    def closed(self, app):
        self.gone = True

    def load_counts(self, app):
        """Keep disk reads off the screen thread and give active collection priority."""
        if self.counts is not None or self.worker is not None or self.gone:
            return
        entry, path = self.entry, self.entry["path"]
        files = [part["path"] for part in drives.parts(entry)]
        summary = adsb.summary_path(path) if entry.get("aircraft") else mesh.summary_path(path) \
            if entry.get("mesh") else unlocated.summary_path(path)
        key = tuple(map(count_stamp, files)), count_stamp(summary)
        if key in _counts:
            self.counts = _counts[key]
            return
        if app.wardriving or app.recon_running:
            self.count_note = ui_message("Counts are read after the scan stops.")
            return
        if not _counting.acquire(blocking=False):
            self.count_note = ui_message("Waiting to count this log…")
            return
        self.count_note = ui_message("Counting saved records…")

        def cancelled():
            return self.gone or app.wardriving or app.recon_running

        def read():
            found = None
            try:
                try:
                    os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
                except (AttributeError, OSError):
                    pass
                rows = [wigle.data_rows(file, cancelled=cancelled) for file in files] if self.wardrive else [None]
                rows = None if None in rows else sum(rows)
                devices = line_count(summary, 1, cancelled=cancelled)
                if not cancelled() and key == (tuple(map(count_stamp, files)), count_stamp(summary)):
                    found = rows, devices
            except Exception:
                faults.note("Counting saved records")
            finally:
                _counting.release()
            if not self.gone:
                app.call_soon(lambda: self.counted(key, found))

        self.worker = threading.Thread(target=read, daemon=True, name="log-counts")
        try:
            self.worker.start()
        except RuntimeError:
            self.worker = None
            _counting.release()
            self.count_note = ui_message("Counts are temporarily unavailable.")

    def counted(self, key, found):
        self.worker = None
        if self.gone or found is None:
            return
        self.counts = found
        # A transient read failure must be retried when the log is reopened, even if its metadata is unchanged.
        if (self.wardrive and found[0] is None) or (key[1][1] is not None and found[1] is None):
            return
        while len(_counts) >= COUNT_CACHE_SIZE:
            del _counts[next(iter(_counts))]
        _counts[key] = found

    @property
    def wardrive(self):
        """Whether this is the log of a wardrive, which has a report, and not what was heard of aircraft or LoRa."""
        return not (self.entry.get("aircraft") or self.entry.get("mesh") or self.entry.get("local"))

    def hints(self, app):
        report = [("R", ui_message("Report")), ("P", ui_message("Performance"))] if self.wardrive else []
        send = []
        if not self.entry.get("local"):
            marks = drive_marks(app, self.entry, app.accounts())
            label = ((ui_message("Retry this log") if app.square else ui_message("Retry")) if "rejected" in marks.values()
                     else (ui_message("Upload this log") if app.square else ui_message("Upload")))
            send = [("U", label), ("T", (ui_message("Upload to…") if app.square else ui_message("To…")))]
        return report + send + [("D", ui_message("Delete")), ("Esc", ui_message("Back"))]

    def rows(self, app):
        entry, files = self.entry, drives.parts(self.entry)
        aircraft, heard = entry.get("aircraft"), entry.get("mesh")
        self.load_counts(app)
        rows = [(ui_message("Recorded"), when(entry["epoch"])), (ui_message("File"), entry["name"] if len(files) == 1 else "%d × .wigle.csv" % len(files)), (ui_message("Size"), size_text(entry["size"]))]
        if self.counts is None:
            rows.append(("", self.count_note, MUTED))
        elif self.counts[0] is not None:
            rows.append((ui_message("Rows"), "{:,}".format(self.counts[0])))
        if self.counts is not None and self.counts[1] is not None:
            rows.append((ui_message("Aircraft") if aircraft else ui_message("Mesh nodes") if heard else ui_message("Devices"),
                         "{:,}".format(self.counts[1])))
        if entry_active(app, entry):
            rows.append(("", ui_message("Local recording is still running") if entry.get("local") else
                         ui_message("Still recording. It is sent after the wardrive stops."), AMBER))
            return rows
        if not (aircraft or heard):
            for local in (local for part in files for local in unlocated.companions(part["path"])):
                if ".nofix" in local.name:
                    rows.append((ui_message("Local rows"), local.name))
        if entry.get("local"):
            rows += [("", ui_message("Local records without GPS are never uploaded"), AMBER),
                     ("", ui_message("Download it from Settings > Keys > Phone setup."), FAINT)]
            return rows
        marks = drive_marks(app, entry, app.accounts())
        if len(files) > 1:
            self.drive_sites(app, rows, marks, files)
        for service in uploads.SERVICES if len(files) == 1 else ():
            record = app.uploader.ledger.entry(entry["name"], service)
            name = accounts.SERVICE_NAMES[service]
            if marks[service] == "done":
                rows.append((name, record.get("detail") or ui_message("Sent"), GREEN))
            elif marks[service] == "rejected":
                rows.append((name, record.get("detail") or ui_message("Refused"), RED))
            elif marks[service] == "waiting":
                rows.append((name, record.get("detail") or ui_message("Waiting to be sent"), AMBER))
            elif marks[service] == "none":
                rows.append((name, record.get("detail") or ui_message("Not for %s") % name, FAINT))
            else:
                rows.append((name, ui_message("No key saved"), FAINT))
        if aircraft:
            rows.append(("", ui_message("Aircraft go to WDGWars and Wardrift only."), FAINT))
        elif heard:
            rows.append(("", ui_message("Mesh nodes go to WDGWars and Wardrift only."), FAINT))
            rows.append(("", ui_message("WDGWars needs each node's own advertised position."), FAINT))
        else:
            rows.append(("", ui_message("Download it from Settings > Keys > Phone setup."), FAINT))
        if len(files) > 1:
            rows += [("%d / %d" % (number, len(files)), part["name"], MUTED) for number, part in enumerate(files, 1)]
        return rows

    @staticmethod
    def drive_sites(app, rows, marks, files):
        """How many parts of a drive each site has, and the first reason it gave for one that needs attention."""
        words = {"done": (ui_message("Sent"), GREEN), "rejected": (ui_message("Refused"), RED),
                 "waiting": (ui_message("Waiting to be sent"), AMBER)}
        each = [(part["name"], app.uploader.marks(part["name"], app.accounts())) for part in files]
        for service in uploads.SERVICES:
            name, state = accounts.SERVICE_NAMES[service], marks[service]
            if state not in words:
                rows.append((name, ui_message("No key saved") if state == "" else ui_message("Not for %s") % name, FAINT))
                continue
            text, color = words[state]
            same = [file for file, found in each if found[service] == state]
            rows.append((name, "%s · %s" % (ui_message("%d of %d") % (len(same), len(files)), text), color))
            if state != "done":
                detail = next(filter(None, (app.uploader.ledger.entry(file, service).get("detail") for file in same)), "")
                if detail:
                    rows.append(("", detail, color))

    def handle(self, key, app):
        if key == "P" and self.wardrive:
            if entry_active(app, self.entry):
                app.toast(ui_message("Performance is saved when the wardrive stops"), AMBER)
            else:
                from quartermaster.ui.screens.performance import DrivePerformance
                app.push(DrivePerformance(self.entry["path"]))
        elif key == "R" and self.wardrive:
            if entry_active(app, self.entry):
                app.toast(ui_message("Still recording. The report is ready after the wardrive stops."), AMBER)
            else:
                app.push(LogReport(self.entry))
        elif key == "U":
            upload_entry(app, self.entry)
        elif key == "T":
            choose_upload_site(app, self.entry)
        elif key == "D":
            if entry_active(app, self.entry):
                app.toast(ui_message("Stop the wardrive before deleting its log"), AMBER)
            else:
                files = drives.parts(self.entry)
                which = "%s · %d × .wigle.csv. " % (when(self.entry["epoch"]), len(files)) if len(files) > 1 else ""
                app.confirm(ui_message("Delete this log?"), which + ui_message("The file is removed from this device. Sites that already have "
                            "it keep their copy."), ui_message("Delete"), lambda: app.delete_log(self.entry), danger=True)
        else:
            return super().handle(key, app)
        return True
