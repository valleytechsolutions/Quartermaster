"""Read-only status for the explicitly wired Pi 5 AIO build."""

from quartermaster.lora import mesh
from quartermaster.ui.gfx import AMBER, MUTED
from quartermaster.ui.screens.base import ListMixin, Screen


class AioStatus(Screen, ListMixin):
    title = "PI AIO HAT"

    def rows(self, app):
        if not getattr(app, "waveshare", False) or getattr(app, "pi_aio", None) is None:
            return ["AIO profile inactive"], "Requires Pi 5 DIY and isolated Waveshare wiring."
        fix = app.gps.snapshot()
        cap = app.cap
        state = mesh.WORDS.get(cap.state, cap.state)
        rows = ["HG Raspberry Pi AIO", "Display: isolated wiring",
                "GPS: " + ("Locked" if fix.get("valid") else "Waiting for fix"),
                "SDR: %d USB receiver(s)" % len(app.hw.sdr),
                "LoRa: " + state, "LoRa: receive only"]
        if app.wardriving:
            status = app.drive.status().get("lora")
            if status:
                rows.append("LoRa packets: %d" % status.get("packets", 0))
        note = getattr(cap, "setup_reason", "") or "HAT GPS needs gpsd. SDR needs its own USB data cable."
        return rows, note

    def square(self, ui, c, app):
        rows, note = self.rows(app)
        self.index = min(self.index, len(rows) - 1)
        ui.listing(c, rows, self.index, note, AMBER if getattr(app.cap, "setup_reason", "") else MUTED)
        return "Up/down scroll · K2 back"

    def handle(self, key, app):
        if self.move(key, len(self.rows(app)[0]), 3):
            return True
        return super().handle(key, app)
