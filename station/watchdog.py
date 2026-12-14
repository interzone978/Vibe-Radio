"""Hang check.

Every 10 seconds this asks the station's own admin page for a tiny reply and checks that
the audio engine is still producing sound. If either has been stuck for about 30 seconds,
it writes what every part of the program is doing at that moment into station.log
(a "hang report"), so a freeze can be pinned down from the log alone.

Hard crashes of Python itself are written to data/logs/crash.txt.
"""
import faulthandler
import logging
import os
import sys
import threading
import time
import traceback
import urllib.request

from config import LOG_DIR

log = logging.getLogger("watchdog")

STUCK_SECONDS = 30
REPORT_EVERY = 600          # at most one report per problem every 10 minutes

_crash_file = None


def _thread_dump():
    names = {t.ident: t.name for t in threading.enumerate()}
    out = []
    for ident, frame in sys._current_frames().items():
        if names.get(ident) == "watchdog":
            continue
        stack = "".join(traceback.format_stack(frame)[-12:])
        out.append("--- thread %s ---\n%s" % (names.get(ident, ident), stack.rstrip()))
    return "\n".join(out)


def report(problem):
    log.warning("HANG REPORT (%s). What each part of the station was doing:\n%s\n--- end of hang report ---",
                problem, _thread_dump())


def start(admin_port, audio_last=None, audio_expected=None):
    """audio_last(): time the audio engine last produced sound (or None);
    audio_expected(): True while music should be playing."""
    global _crash_file
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        _crash_file = open(os.path.join(LOG_DIR, "crash.txt"), "a")
        faulthandler.enable(file=_crash_file, all_threads=True)
    except Exception:
        pass

    last_report = {}

    def maybe_report(kind, problem):
        if time.time() - last_report.get(kind, 0) > REPORT_EVERY:
            last_report[kind] = time.time()
            report(problem)

    def ping_loop():
        url = "http://127.0.0.1:%d/api/ping" % admin_port
        time.sleep(20)
        quiet_until = 0.0
        while True:
            t0 = time.time()
            done = threading.Event()

            def ping():
                try:
                    with urllib.request.urlopen(url, timeout=120) as r:
                        r.read()
                except Exception:
                    pass
                done.set()
            threading.Thread(target=ping, name="watchdog-ping", daemon=True).start()
            w0 = time.time()
            answered = done.wait(STUCK_SECONDS)
            if time.time() - w0 > STUCK_SECONDS + 15:
                quiet_until = time.time() + 60          # the PC slept while we were waiting
            if not answered and time.time() > quiet_until:
                maybe_report("admin", "the admin page hasn't answered for %d seconds" % STUCK_SECONDS)
                done.wait(300)
            if audio_last and audio_expected and time.time() > quiet_until:
                try:
                    last = audio_last()
                    if audio_expected() and last and time.time() - last > STUCK_SECONDS:
                        maybe_report("audio", "no audio for %d seconds" % (time.time() - last))
                except Exception:
                    pass
            nap = max(1.0, 10 - (time.time() - t0))
            before = time.time()
            time.sleep(nap)
            if time.time() - before > nap + 15:
                # the clock jumped (the PC was asleep): give everything a minute to catch up
                quiet_until = time.time() + 60

    threading.Thread(target=ping_loop, name="watchdog", daemon=True).start()
