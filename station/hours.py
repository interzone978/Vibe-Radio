"""Station hours: times the station goes off the air by itself (e.g. 1:00-7:00 AM), plus manual overrides.

While off the air the music and the stream stop, but the program keeps running: the admin page works,
background jobs carry on, and the station comes back on by itself at the on time."""
import datetime
import logging
import threading
import time

import db

log = logging.getLogger("hours")


def _hm(s, default=0):
    try:
        h, m = str(s).strip().split(":")
        return int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return default


class StationHours:
    def __init__(self, settings):
        self.settings = settings
        self.lock = threading.Lock()
        self._cache = (0.0, [])
        self.override = None          # ("on" | "off", until epoch or None)

    # ---- the schedule
    def changed(self):
        self._cache = (0.0, [])

    def windows(self):
        ts, rows = self._cache
        if time.time() - ts > 30:
            try:
                rows = [dict(r) for r in db.connect().execute("SELECT * FROM off_hours WHERE enabled=1")]
            except Exception:
                rows = []
            self._cache = (time.time(), rows)
        return rows

    def scheduled_off(self, t):
        if not self.settings["station_hours_enabled"]:
            return False
        now = datetime.datetime.fromtimestamp(t)
        minute = now.hour * 60 + now.minute
        for r in self.windows():
            days = {int(d) for d in (r["days"] or "").split(",") if d.strip().isdigit()}
            st, en = _hm(r["start"]), _hm(r["end"])
            if st < en:
                if now.weekday() in days and st <= minute < en:
                    return True
            elif st > en:  # crosses midnight: the day is the day it starts
                if (now.weekday() in days and minute >= st) or ((now.weekday() - 1) % 7 in days and minute < en):
                    return True
        return False

    def is_off(self, t=None):
        t = t or time.time()
        ov = self.override
        if ov:
            kind, until = ov
            if until is None or t < until:
                return kind == "off"
        return self.scheduled_off(t)

    def next_change(self, t0, horizon=36 * 3600):
        """The next minute mark after t0 where on/off changes (epoch), or None within the horizon."""
        state = self.is_off(t0)
        t = (int(t0) // 60 + 1) * 60
        end = t0 + horizon
        while t <= end:
            if self.is_off(t) != state:
                return t
            t += 60
        return None

    def next_off_start(self, t0, t1):
        """When the station goes off between t0 and t1 (it's on at t0), or None."""
        if self.is_off(t0):
            return t0
        t = (int(t0) // 60 + 1) * 60
        while t <= t1:
            if self.is_off(t):
                return t
            t += 60
        return None

    # ---- manual buttons
    def go_on_now(self):
        """On until the next scheduled off time (after the current off period)."""
        now = time.time()
        t, until = now, None
        # skip past the scheduled off period we're in, then find where the next one starts
        while self.scheduled_off(t) and t < now + 36 * 3600:
            t += 60
        t2 = t
        while t2 < now + 8 * 86400:
            if self.scheduled_off(t2):
                until = (int(t2) // 60) * 60
                break
            t2 += 60
        self.override = ("on", until)
        log.info("Station put on the air from the admin page%s",
                 " until %s" % datetime.datetime.fromtimestamp(until).strftime("%a %H:%M") if until else "")

    def go_off_now(self):
        """Off until the next scheduled on time (the end of the next off period), or until put on again."""
        now = time.time()
        until = None
        t = now
        while t < now + 8 * 86400 and not self.scheduled_off(t):
            t += 60
        if self.scheduled_off(t):
            while self.scheduled_off(t) and t < now + 9 * 86400:
                t += 60
            until = (int(t) // 60) * 60
        self.override = ("off", until)
        log.info("Station taken off the air from the admin page%s",
                 " until %s" % datetime.datetime.fromtimestamp(until).strftime("%a %H:%M") if until else "")

    def back_on_at(self):
        """While off: when it comes back on (epoch), or None if only a button will bring it back."""
        now = time.time()
        if not self.is_off(now):
            soon = self.next_off_start(now, now + 5 * 60)    # signed off just before the off time
            return self.next_change(soon, 9 * 86400) if soon else None
        return self.next_change(now, 9 * 86400)

    def status(self):
        now = time.time()
        off = self.is_off(now)
        nxt = self.next_change(now, 2 * 86400)
        ov = self.override
        if ov and ov[1] is not None and now >= ov[1]:
            self.override = ov = None
        return {"enabled": bool(self.settings["station_hours_enabled"]), "off": off,
                "next_change": nxt, "back_on": self.back_on_at(), "override": ov[0] if ov else None}
