"""The fox hunt screen: one device's signal as a heat level, a gauge, a heat scale and the last 30 seconds.

Every level has its own look, from falling snow when it is very cold to a flashing frame when it is right there, so
the heat can be read at a glance while walking.
"""

import math

from quartermaster.modes import foxhunt
from quartermaster.radio.wifi import band_of
from quartermaster.system import config
from quartermaster.ui.gfx import (ALARM_FILL, AMBER, BG, CONTENT_BOTTOM, CYAN, FAINT, GOLD, HEAT, HEAT_DIM, LINE,
                                  MUTED, SURFACE, SURFACE_2, TEXT, W, bearing, compass, distance_m, font,
                                  human_distance)
from quartermaster.ui.recon_screens import category_pill, device_title
from quartermaster.ui.screens import TOP, Details, Screen, fmt_rssi

PANEL = (4, 34, W - 4, 106)
GAUGE = (256, 90, 50)
SCALE_Y, SCALE_H = 111, 14
TRACE = (4, 129, W - 4, CONTENT_BOTTOM - 1)
TRACE_SECONDS = 30.0
SOUND = dict(next(choices for key, _, choices, _ in config.SETTINGS if key == "fox_volume"))
SUBTITLE = ("Far off. Walk and watch the heat.", "Still far. Try another direction.", "Getting there.",
            "Closer. Keep going this way.", "Close. Slow down and sweep.", "Very close. Look around you.",
            "Right on top of it.")


def scale_boxes(c, x0=6, x1=W - 6, gap=2):
    """The heat scale's segments as (left, right), each as wide as its name plus an equal share of the rest."""
    f = font("bold", 7)
    widths = [c.text_width(name, f) for name in foxhunt.LEVELS]
    spare = (x1 - x0 - gap * (len(widths) - 1) - sum(widths)) / len(widths)
    boxes, x = [], x0
    for width in widths:
        boxes.append((round(x), round(x + width + spare)))
        x += width + spare + gap
    return boxes


def snowflake(c, x, y, size, color):
    for i in range(3):
        angle = math.pi / 3 * i + math.pi / 6
        dx, dy = size * math.cos(angle), size * math.sin(angle)
        c.line((x - dx, y - dy, x + dx, y + dy), fill=color)


def sun(c, x, y, radius, rays, color, phase):
    c.draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)
    for i in range(rays):
        angle = 2 * math.pi * i / rays + phase * 0.6
        reach = radius + 3 + 2 * (0.5 + 0.5 * math.sin(phase * 4 + i))
        c.line((x + (radius + 2) * math.cos(angle), y + (radius + 2) * math.sin(angle),
                x + reach * math.cos(angle), y + reach * math.sin(angle)), fill=color, width=2)


def flame(c, x, base, height, width, outer, inner):
    c.draw.polygon([(x - width, base), (x - width * 0.6, base - height * 0.55), (x, base - height),
                    (x + width * 0.6, base - height * 0.55), (x + width, base)], fill=outer)
    c.draw.polygon([(x - width * 0.45, base), (x, base - height * 0.55), (x + width * 0.45, base)], fill=inner)


class FoxHunt(Screen):
    title = "FOX HUNT"
    refresh = 0.12

    def __init__(self, target):
        self.target = target
        self.resume = False
        self.here = None

    def hints(self, app):
        volume = app.cfg.get("fox_volume", "medium")
        return [("V", "Sound " + SOUND.get(volume, "Medium")), ("R", "Reset peak"), ("D", "Radios"), ("Esc", "Back")]

    def render(self, c, app):
        hunt = app.fox
        if hunt is None:
            return
        reading = hunt.snapshot()
        fix = app.gps.snapshot()
        self.here = (fix["latitude"], fix["longitude"]) if fix.get("valid") else None
        phase = reading["now"]
        state, level = reading["state"], reading["level"]
        hot = level if state in (foxhunt.LIVE, foxhunt.COASTING) and level is not None else None
        if hot == foxhunt.HOLY and state == foxhunt.LIVE and int(phase * 4) % 2 == 0:
            c.rect((0, TOP - 3, W, CONTENT_BOTTOM), fill=ALARM_FILL)
        self.header(c)
        self.panel(c, reading, hot, phase)
        self.gauge(c, reading, hot)
        self.scale(c, reading, hot)
        self.trace(c, reading, hunt)
        if hot == foxhunt.HOLY and state == foxhunt.LIVE:
            edge = HEAT[6] if int(phase * 4) % 2 == 0 else HEAT[5]
            c.rect((0, TOP - 3, W - 1, CONTENT_BOTTOM), outline=edge, width=2)

    def header(self, c):
        target, x, y = self.target, 6, TOP - 1
        if target.get("category"):
            x += category_pill(c, x, y + 1, target["category"]) + 4
        wifi = target["transport"] == "wifi"
        c.text((x, y + 1), "W" if wifi else "B", font("monob", 9), GOLD if wifi else CYAN)
        x += 10
        if wifi and target.get("channel"):
            band = band_of(target.get("frequency"))
            where = "ch %s%s" % (target["channel"], "  ·  %s GHz" % band if band else "")
        elif wifi:
            where = "Wi-Fi"
        else:
            where = "Bluetooth"
        right = font("mono", 8)
        c.text_right(W - 6, y + 2, where, right, MUTED)
        room = W - 12 - x - int(c.text_width(where, right))
        c.text((x, y), device_title({"transport": target["transport"], "name": target.get("name"),
                                     "vendor": target.get("vendor"), "category": target.get("category"),
                                     "label": target.get("label"), "address": target["address"]}),
               font("bold", 10), TEXT, width=room)

    def panel(self, c, reading, hot, phase):
        x0, y0, x1, y1 = PANEL
        state = reading["state"]
        c.rect(PANEL, fill=SURFACE, radius=6)
        if hot is not None:
            self.weather(c, hot, phase, state == foxhunt.LIVE)
        word, color, lines = self.words(reading, hot)
        size = 24 if c.text_width(word, font("display", 24)) <= 180 else 20
        shake = (1 if int(phase * 12) % 2 else -1) if hot == foxhunt.HOLY and state == foxhunt.LIVE else 0
        c.text((x0 + 8 + shake, y0 + 3), word, font("display", size), color)
        y = y0 + 31
        rssi = reading["smoothed"] if hot is not None else None
        if rssi is not None:
            big = font("monob", 15)
            c.text((x0 + 8, y - 2), fmt_rssi(rssi), big, TEXT)
            x = x0 + 12 + c.text_width(fmt_rssi(rssi), big)
            c.text((x, y + 4), "dBm", font("bold", 9), MUTED)
            self.trend(c, x + 26, y, reading["trend"])
        else:
            y -= 12
        for i, (line, tint) in enumerate(lines[:2 if rssi is not None else 3]):
            c.text((x0 + 8, y + 19 + i * 12), line, font("ui", 9), tint, width=186)

    def words(self, reading, hot):
        """The big word, its color and the lines under it."""
        state = reading["state"]
        notes = [(note, FAINT) for note in reading.get("notes", ())]
        if state == foxhunt.STARTING:
            return "TUNING IN", MUTED, [("Setting up the radios for this device.", MUTED)] + notes
        if state == foxhunt.LISTENING:
            return "LISTENING", MUTED, [("Waiting to hear it. Hold still a moment.", MUTED)] + notes
        if state == foxhunt.LOST:
            lines = [("Not heard for %d s. Keep moving." % reading["age"], AMBER)]
            if self.target["transport"] == "ble" and self.target.get("address_type") in (1, 3):
                lines.append(("Its address may have changed. Pick it again in Recon.", MUTED))
            return "SIGNAL LOST", AMBER, lines + notes
        peak = "Peak %s dBm" % fmt_rssi(reading["peak"])
        fix = self.here
        if reading.get("peak_fix") and fix:
            meters = distance_m(fix, reading["peak_fix"])
            if meters >= 5:
                peak += "  ·  %s %s of you" % (human_distance(meters), compass(bearing(fix, reading["peak_fix"])))
        if state == foxhunt.COASTING:
            return foxhunt.LEVELS[hot], HEAT[hot], [("Last heard %d s ago" % reading["age"], AMBER), (peak, MUTED)]
        return foxhunt.LEVELS[hot], HEAT[hot], [(SUBTITLE[hot], TEXT), (peak, MUTED)]

    @staticmethod
    def trend(c, x, y, trend):
        f = font("bold", 9)
        if trend > 0:
            c.draw.polygon([(x, y + 11), (x + 8, y + 11), (x + 4, y + 3)], fill=HEAT[4])
            c.text((x + 11, y + 3), "WARMER", f, HEAT[4])
        elif trend < 0:
            c.draw.polygon([(x, y + 3), (x + 8, y + 3), (x + 4, y + 11)], fill=HEAT[1])
            c.text((x + 11, y + 3), "COLDER", f, HEAT[1])
        else:
            c.rect((x, y + 6, x + 8, y + 8), fill=MUTED)
            c.text((x + 11, y + 3), "STEADY", f, MUTED)

    @staticmethod
    def weather(c, hot, phase, live):
        """The look of each level, drawn behind the words: snow when cold, sun when warm, heat haze, then flames."""
        x0, y0, x1, y1 = PANEL
        if hot <= 1:
            flakes = ((150, 0.0, 6), (176, 0.45, 5), (128, 0.7, 4), (192, 0.2, 4), (104, 0.9, 5), (60, 0.3, 4),
                      (24, 0.6, 5)) if hot == 0 else ((164, 0.1, 5), (186, 0.6, 4), (96, 0.35, 4))
            for i, (x, start, size) in enumerate(flakes):
                fall = (start + phase * (0.12 if hot == 0 else 0.07)) % 1.0
                y = y0 + 6 + fall * (y1 - y0 - 12)
                snowflake(c, x + 3 * math.sin(phase + i), y, size, HEAT_DIM[hot])
        elif hot <= 3:
            sun(c, 176, y0 + 15, 5 if hot == 2 else 7, 8 if hot == 2 else 12, HEAT[hot], phase)
        elif hot == 4:
            for i, x in enumerate((206, 222, 296, 310)):
                points = [(x + 3 * math.sin(phase * 5 + v / 6.0 + i), y1 - 4 - v) for v in range(0, 44, 4)]
                c.line(points, fill=HEAT_DIM[4], width=2)
        else:
            flicker = [0.75 + 0.25 * math.sin(phase * 9 + i * 1.7) for i in range(6)]
            for i, x in enumerate((206, 224, 288, 306)):
                flame(c, x, y1 - 1, 16 * flicker[i], 6, HEAT[5] if hot == 5 else HEAT[6], HEAT[4])
            if hot == foxhunt.HOLY:
                cx, cy = x0 + 76, y0 + 15
                for i in range(12):
                    angle = 2 * math.pi * i / 12 + phase
                    c.line((cx + 34 * math.cos(angle), cy + 9 * math.sin(angle),
                            cx + 80 * math.cos(angle), cy + 14 * math.sin(angle)), fill=HEAT_DIM[6], width=2)
            elif live and int(phase * 3) % 2 == 0:
                c.rect(PANEL, outline=HEAT[5], radius=6)

    @staticmethod
    def gauge(c, reading, hot):
        cx, cy, r = GAUGE
        box = (cx - r, cy - r, cx + r, cy + r)
        count = len(foxhunt.LEVELS)
        span = 180.0 / count
        for i in range(count):
            lit = hot is not None and i <= hot
            c.draw.arc(box, 180 + i * span + 1.5, 180 + (i + 1) * span - 1.5, fill=HEAT[i] if lit else HEAT_DIM[i],
                       width=9)
        for i in range(count + 1):
            angle = math.radians(180 + i * span)
            c.line((cx + (r + 2) * math.cos(angle), cy + (r + 2) * math.sin(angle),
                    cx + (r + 5) * math.cos(angle), cy + (r + 5) * math.sin(angle)), fill=LINE)
        where = 0.0 if hot is None else (hot + reading["within"]) / count
        angle = math.radians(180 + 180 * max(0.0, min(1.0, where)))
        tip = (cx + (r - 13) * math.cos(angle), cy + (r - 13) * math.sin(angle))
        color = HEAT[hot] if hot is not None else FAINT
        c.line((cx, cy, tip[0], tip[1]), fill=color, width=3)
        c.draw.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=SURFACE_2, outline=color, width=2)
        if hot is not None:
            c.text_center(cx, cy + 6, "%d%%" % round(100 * where), font("monob", 9), TEXT)

    @staticmethod
    def scale(c, reading, hot):
        f = font("bold", 7)
        boxes = scale_boxes(c)
        for i, (left, right) in enumerate(boxes):
            lit = hot is not None and i <= hot
            c.rect((left, SCALE_Y, right, SCALE_Y + SCALE_H), fill=HEAT[i] if lit else HEAT_DIM[i], radius=3)
            if i == hot:
                c.rect((left, SCALE_Y, right, SCALE_Y + SCALE_H), outline=TEXT, radius=3)
            c.text_center((left + right) / 2, SCALE_Y + 4, foxhunt.LEVELS[i], f, BG if lit else HEAT[i])
        if hot is not None:
            left, right = boxes[hot]
            x = left + (right - left) * reading["within"]
            c.draw.polygon([(x - 3, SCALE_Y - 4), (x + 3, SCALE_Y - 4), (x, SCALE_Y - 1)], fill=TEXT)

    @staticmethod
    def trace(c, reading, hunt):
        x0, y0, x1, y1 = TRACE
        c.rect(TRACE, fill=SURFACE, radius=4)
        steps = reading["steps"]
        low, high = steps[0] - 12.0, steps[-1] + 8.0

        def y_of(value):
            return y1 - 2 - (y1 - y0 - 4) * max(0.0, min(1.0, (value - low) / (high - low)))
        for step in steps:
            y = y_of(step)
            if y < y0 + 11:
                continue
            for x in range(x0 + 4, x1 - 2, 6):
                c.line((x, y, x + 2, y), fill=LINE)
        now = reading["now"]
        points = [(t, v) for t, v in reading["history"] if now - t <= TRACE_SECONDS]
        for (t0, v0), (t1, v1) in zip(points, points[1:]):
            xa = x0 + 2 + (x1 - x0 - 4) * (1 - (now - t0) / TRACE_SECONDS)
            xb = x0 + 2 + (x1 - x0 - 4) * (1 - (now - t1) / TRACE_SECONDS)
            c.line((xa, y_of(v0), xb, y_of(v1)), fill=HEAT[foxhunt.level_for(v1, steps)], width=2)
        c.text((x0 + 5, y0 + 2), "LAST 30 s", font("bold", 6), FAINT)
        sources = reading["sources"]
        lead = next((s for s in sources if s["lead"]), None)
        if lead is not None:
            said = "%s  %.1f/s" % (lead["name"], lead["rate"])
            others = len(sources) - 1
            if others > 0:
                said += "  +%d" % others
        else:
            said = "%d radio%s listening" % (len(hunt.radios()), "" if len(hunt.radios()) == 1 else "s")
        c.text_right(x1 - 5, y0 + 2, c.fit(said, 220, font("mono", 7)), font("mono", 7), MUTED)

    def handle(self, key, app):
        if key in ("ESC", "BACKSPACE"):
            self.resume = True
            app.pop()
        elif key == "V":
            order = list(SOUND)
            current = app.cfg.get("fox_volume", "medium")
            chosen = order[(order.index(current) + 1) % len(order)] if current in order else order[0]
            app.change("fox_volume", chosen)
            if app.fox is not None:
                app.fox.set_volume(chosen)
            app.toast("Fox hunt sound: %s" % SOUND[chosen])
        elif key == "R":
            if app.fox is not None:
                app.fox.tracker.reset_peak()
            app.toast("Peak reset")
        elif key == "D":
            app.push(FoxRadios())
        else:
            return super().handle(key, app)
        return True

    def closed(self, app):
        app.end_fox(resume=self.resume)


class FoxRadios(Details):
    """Which radios listen in the hunt, how, and how often they hear the device."""

    def __init__(self):
        super().__init__("FOX HUNT RADIOS")

    def rows(self, app):
        hunt = app.fox
        if hunt is None:
            return [("", "The hunt has ended.", MUTED)]
        rows = []
        for name, way, rate, error in hunt.radios():
            heard = "%.1f readings/s" % rate if rate else "not heard yet"
            rows.append(("", name, AMBER if error else TEXT))
            rows.append(("", "%s, %s" % (way, heard), MUTED))
            if error:
                rows.append(("", error, AMBER))
        if not rows:
            rows.append(("", "No radio is listening yet.", MUTED))
        for note in hunt.snapshot().get("notes", ()):
            rows.append(("", note, FAINT))
        rows.append(("", "The radio that hears it most often steers the meter. The others take over if it goes "
                         "quiet.", FAINT))
        return rows
