"""Popular visits inside one owned share: 2.4 and 5 GHz every sweep, 6 GHz spread out, then the channels paying off now.

A full sweep of the share still comes due on a timer, so every channel keeps its turn and the coordinator keeps
its coverage receipts. Between full sweeps, a quick sweep visits all the 2.4 and 5 GHz channels and a third of the
preferred 6 GHz channels, and a short bonus visit returns to the channels that gave the most new networks lately.
Until this drive has found any, the channels learned from saved drives take the bonus visits.

The smaller the share, the sooner the full sweep returns. With several adapters a full sweep is short, so skipping
6 GHz would save little and lose networks there, and a small share gets no bonus visits: the gap between two
requests would cost as much as the visit, and each one is another result to read.

The idea of bonus visits by recent yield comes from ESP32DualBandWardriver by justcallmekoko (MIT); no code was
taken. Only counts per frequency are kept, in memory, and nothing here names a network or a place.
"""

import math
import threading
import time

from quartermaster.radio.channel_priority import frequencies
from quartermaster.system import faults
from quartermaster.system.radio_choices import frequency_band

FULL_SECONDS = 20.0
FULL_SHARE = 98
BONUS_LEAST_SHARE = 28
PSC_PARTS = 3
BONUS_MOST = 8
BONUS_SHARE = 4
BONUS_LEAST = 0.1
HALF_LIFE = 30.0
COUNT_MOST = 1e6


def preferred_6ghz(frequency):
    """A preferred scanning channel: 6 GHz access points are mostly found on these 15 of 59."""
    return 5975 <= frequency <= 7095 and (frequency - 5975) % 80 == 0


def useful(permitted):
    """How many channels of a share the quick sweeps visit every time. A share with only 6 GHz has none."""
    return sum(frequency_band(frequency) != "6" for frequency in permitted or ())


def tell(priority, source, found):
    """Pass on what one USB radio's batch held that was new. A failure here never costs a network."""
    if found and priority is not None and source.get("external"):
        try:
            priority.discovered(source.get("interface"), found)
        except Exception:
            faults.note("Counting new networks by channel")


class Yield:
    """New networks per visit of each frequency, each halved every 30 seconds so that the recent ones count most."""

    def __init__(self, *, clock=time.monotonic):
        self.clock, self.lock, self.rows = clock, threading.Lock(), {}

    def _row(self, frequency, now):
        new, visits, at = self.rows.get(frequency, (0.0, 0.0, now))
        kept = 0.5 ** (max(0.0, now - at) / HALF_LIFE)
        return new * kept, visits * kept

    def visited(self, values):
        now = self.clock()
        with self.lock:
            for frequency in frequencies(values):
                new, visits = self._row(frequency, now)
                self.rows[frequency] = new, min(COUNT_MOST, visits + 1.0), now

    def found(self, counts):
        """Counts of networks new to this drive, by the frequency they were heard on."""
        now = self.clock()
        with self.lock:
            for frequency in frequencies(counts):
                new, visits = self._row(frequency, now)
                self.rows[frequency] = min(COUNT_MOST, new + counts[frequency]), visits, now

    def started(self):
        with self.lock:
            return any(new for new, _, _ in self.rows.values())

    def best(self, permitted):
        """The few permitted frequencies worth another visit now, or none."""
        now, scores = self.clock(), {}
        with self.lock:
            for frequency in permitted:
                if frequency in self.rows:
                    new, visits = self._row(frequency, now)
                    scores[frequency] = new / max(1.0, visits)
        most = min(BONUS_MOST, math.ceil(len(permitted) / BONUS_SHARE))
        ranked = sorted((f for f, score in scores.items() if score >= BONUS_LEAST), key=lambda f: (-scores[f], f))
        return tuple(sorted(ranked[:most]))


class Scheduler:
    """Advance only after a matching successful sweep. A full sweep that failed stays due."""

    def __init__(self, permitted, live, *, enabled=False, learned=(), clock=time.monotonic):
        self.clock, self.live, self.enabled = clock, live, enabled
        self.permitted = frequencies(permitted)
        self.last_full = self.pending = None
        self.priority_sweeps = 0
        self.part, self.bonus_due, self._bonus, self.learned = 0, False, False, learned
        self._split()

    def _split(self):
        self.base = tuple(f for f in self.permitted if frequency_band(f) != "6")
        self.preferred = tuple(f for f in self.permitted if preferred_6ghz(f))
        self.full_seconds = FULL_SECONDS * min(1.0, len(self.permitted) / FULL_SHARE) ** 2

    def _seeded(self):
        seeded = tuple(f for f in self.learned if f in self.base)
        return () if self.live.started() or seeded == self.permitted else seeded

    def update(self, permitted, enabled, learned=()):
        allowed = frequencies(permitted)
        if allowed != self.permitted:
            self.permitted, self.last_full, self.pending, self.bonus_due = allowed, None, None, False
            self._split()
        self.enabled, self.learned = enabled, learned

    def next(self):
        now = self.clock()
        retry = self.pending is not None and self.pending[1] == "full"
        if not self.enabled or not self.base or retry or self.last_full is None or \
                not 0 <= now - self.last_full < self.full_seconds:
            self.pending = self.permitted, "full"
            return self.pending
        bonus = (self.live.best(self.permitted) or self._seeded()) if self.bonus_due and \
            len(self.permitted) >= BONUS_LEAST_SHARE else ()
        quick = bonus or tuple(sorted(self.base + self.preferred[self.part::PSC_PARTS]))
        self.pending = quick, "full" if quick == self.permitted else "priority"
        self._bonus = bool(bonus)
        return self.pending

    def succeeded(self, kind, values):
        completed = tuple(values), kind
        if not completed[0] or self.pending != completed:
            return False
        if kind == "full":
            self.last_full, self.bonus_due = self.clock(), True
        elif self._bonus:
            self.bonus_due = False
        else:
            self.part, self.bonus_due = (self.part + 1) % PSC_PARTS, True
        self.priority_sweeps += kind == "priority"
        self.live.visited(completed[0])
        self.pending = None
        return True
