"""Vibe Radio station - entry point.

Usually started by run.py (which restarts it if it stops). Command-line use:
    python main.py                        run the station
    python main.py --add-folder "D:\\Music"   add a music folder to settings and exit
"""
import argparse
import logging
import logging.handlers
import os
import queue
import secrets
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import db  # noqa: E402
import netutil  # noqa: E402
import pairs  # noqa: E402
import scanner  # noqa: E402
import watchdog  # noqa: E402
from analyzer import AnalysisManager  # noqa: E402
from art import ArtStore  # noqa: E402
from backup import Backups  # noqa: E402
from config import BASE_DIR, DATA_DIR, LOG_DIR, Settings  # noqa: E402
from mixer import Broadcaster, Mixer  # noqa: E402
from picker import Picker  # noqa: E402
from popularity import PopularityManager  # noqa: E402
import plexsonic  # noqa: E402
from hours import StationHours  # noqa: E402
from server import AdminHandler, PublicHandler, make_server  # noqa: E402

RESTART_EXIT_CODE = 3
STOP_EXIT_CODE = 4
log = logging.getLogger("station")


def _pid_alive(pid):
    if os.name == "nt":
        import ctypes
        SYNCHRONIZE, WAIT_TIMEOUT = 0x00100000, 0x102
        h = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not h:
            return False
        try:
            return ctypes.windll.kernel32.WaitForSingleObject(h, 0) == WAIT_TIMEOUT
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def watch_parent(pid):
    """Exit if the supervisor (run.py) goes away, e.g. when the startup task is stopped."""
    def loop():
        while True:
            time.sleep(5)
            if not _pid_alive(pid):
                logging.getLogger("station").info("Supervisor gone; exiting")
                os._exit(0)
    threading.Thread(target=loop, name="parent-watch", daemon=True).start()


def setup_logging(console):
    os.makedirs(LOG_DIR, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(os.path.join(LOG_DIR, "station.log"), maxBytes=5_000_000,
                                              backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if console:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)


LIBRARY_KEYS = {"file_extensions", "music_folders", "exclude_folders"}


class App:
    def __init__(self):
        self.settings = Settings()
        self.stop_event = threading.Event()
        self.started = time.time()
        self.exit_code = 0
        self.scan_state = {"running": False, "last": None, "last_result": None}
        self.firewall_state = "not checked"
        self.running_ports = {}
        self.peak = {"date": None, "n": 0}
        self._rescan = threading.Event()
        self._scan_jobs = queue.Queue()
        self.counts = {}
        self.pairs_job = {"running": False}
        self._counts_wake = threading.Event()
        db.init()
        if not self.settings["private_key"]:
            self.settings.update({"private_key": secrets.token_urlsafe(9)})
        salt_file = os.path.join(DATA_DIR, ".salt")
        if not os.path.exists(salt_file):
            with open(salt_file, "w") as f:
                f.write(secrets.token_hex(16))
        with open(salt_file) as f:
            self.salt = f.read().strip()
        self.broadcaster = Broadcaster(self.settings["bitrate_kbps"])
        self.picker = Picker(self.settings)
        self.art = ArtStore(self.settings)
        self.mixer = Mixer(self.settings, self.picker, self.broadcaster, on_pick=lambda row: self.art.prefetch(row["id"]))
        self.hours = StationHours(self.settings)
        self.mixer.hours = self.hours
        self.picker.on_fresh_list = lambda: self.mixer.replan(0)
        self.analyzer = AnalysisManager(self.settings, should_pause=self._full_scan_running)
        self.popularity = PopularityManager(self.settings, on_update=lambda: self.picker.request_reload(background=True))
        self.plex = plexsonic.PlexSonic(self.settings, on_update=self.picker.request_reload)
        self.popularity.plex_ready = self.plex.info_ready
        # Plex's information waits only for a NEW install's first scan (nothing to match until then)
        self.plex.busy = lambda: self._full_scan_running() and not db.get_meta(db.connect(), "first_scan_done")
        self.plex.on_info = self._after_plex_info
        self.backups = Backups(self.settings)

    # called from admin page
    def on_settings_changed(self, keys=()):
        self.picker.request_reload()
        if any(str(k).startswith("plex_") for k in keys):
            self.plex._sig = None          # read Plex's files again with the new settings
            self.plex._info_due = True
            self.plex.wake.set()
        # settings change what gets picked: re-plan the line-up so it reflects them right away
        threading.Thread(target=self.mixer.replan, args=(0,), daemon=True).start()
        if LIBRARY_KEYS & set(keys):
            self.request_rescan()

    def request_rescan(self, folder=None, reread=False):
        """Queue a rescan of everything (folder=None) or one folder."""
        if folder:
            inc = [os.path.normcase(os.path.abspath(f)) for f in self.settings["music_folders"]]
            if not scanner._inside(folder, inc):
                return {"ok": False, "message": "That folder isn't inside one of your music folders."}
        self._scan_jobs.put((folder, reread))
        self._rescan.set()
        where = folder or "all music folders"
        return {"ok": True, "message": "Rescan of %s queued%s." % (where, " (re-reading all tags)" if reread else "")}

    def stop_station(self):
        log.info("Stop requested from admin page: the station stays off until it's started again")
        self.exit_code = STOP_EXIT_CODE
        self.stop_event.set()

    def restart(self):
        log.info("Restart requested from admin page")
        self.exit_code = RESTART_EXIT_CODE
        self.stop_event.set()

    def finish_setup(self):
        self.settings.update({"setup_complete": True})
        self.request_rescan()

    def find_pairs(self, auto=False):
        """Start the connected-track finder in the background (admin button, or daily if switched on)."""
        if self.pairs_job.get("running"):
            return {"ok": False, "message": "Already looking for connected tracks."}
        if auto and (self.scan_state.get("running") or not self.on_air()):
            return {"ok": False}

        def run():
            try:
                pairs.find_suggestions(self.pairs_job, self.stop_event, skip_live=self.settings["suggest_skip_live"])
            except Exception:
                log.exception("Connected-track finder failed")
                self.pairs_job.update(running=False, finished=time.time())
        self.pairs_job.update(running=True, done=0, total=None, found=0)
        threading.Thread(target=run, name="pair-finder", daemon=True).start()
        return {"ok": True, "message": "Looking for connected tracks in the background. Suggestions appear below as they're found."}

    def _full_scan_running(self):
        return bool(self.scan_state.get("running") and not self.scan_state.get("folder"))

    def _do_scan(self, folder, reread):
        self.scan_state.update(running=True, folder=folder or "", reread=reread)
        last_reload = {"t": time.time(), "n": 0}
        try:
            def progress(a, u, seen):
                self.scan_state["progress"] = {"added": a, "updated": u, "files_seen": seen}
                # Let the station use what's been found so far (music starts early and widens as the scan goes)
                if a + u - last_reload["n"] >= 200 and time.time() - last_reload["t"] > 90:
                    last_reload.update(t=time.time(), n=a + u)
                    self.picker.request_reload(background=True)
            res = scanner.scan(self.settings, progress=progress, stop_event=self.stop_event,
                               only_folder=folder, force_tags=reread)
            self.scan_state["last_result"] = res
            if not folder and not self.stop_event.is_set():
                try:
                    db.write(lambda c: db.set_meta(c, "first_scan_done", "1"))
                except Exception:
                    pass
            if res.get("added") or res.get("updated") or res.get("missing") or res.get("remapped"):
                self.picker.request_reload()
                self.analyzer.poke()
                self.popularity.poke()
                if res.get("added") or res.get("updated"):
                    self.plex.library_changed()
        except Exception:
            log.exception("Scan failed")
        self.scan_state.update(running=False, last=time.time(), progress=None, folder="")

    def _after_plex_info(self):
        """Plex's play counts are in: score those artists' songs again (in the background)."""
        def run():
            keys = [r[0] for r in db.connect().execute(
                "SELECT DISTINCT artist_key FROM tracks WHERE plex_count IS NOT NULL AND missing=0")]
            log.info("Updating popularity from Plex for %d artists…", len(keys))
            self.popularity.rescore_many(keys)
            self.picker.request_reload()
            log.info("Popularity from Plex updated")
        threading.Thread(target=run, name="plex-popularity", daemon=True).start()

    def on_air(self):
        return bool(self.mixer.timeline)

    def wait_until_on_air(self, grace=20, limit=600):
        """Background work (scanning, analysis, lookups) waits until music is playing, so the
        station starts as fast as possible and nothing competes with it for the disk."""
        t0 = time.time()
        while not self.on_air() and time.time() - t0 < limit and not self.stop_event.is_set():
            lib = self.picker.lib
            if not self.settings["setup_complete"] or (lib is not None and lib.n == 0):
                return      # nothing to play yet: the scan has to run first
            time.sleep(1)
        self.stop_event.wait(grace)

    def _scan_loop(self):
        self.wait_until_on_air()
        # Nothing is scanned until folders have been chosen on the first-run setup screen.
        while not self.settings["setup_complete"] and not self.stop_event.is_set():
            self.scan_state["waiting_for_setup"] = True
            self._rescan.wait(5)
            self._rescan.clear()
        self.scan_state["waiting_for_setup"] = False
        # drop jobs queued during setup: the first full scan covers them
        while not self._scan_jobs.empty():
            self._scan_jobs.get_nowait()
        self._do_scan(None, False)
        next_full = time.time() + self.settings["rescan_hours"] * 3600
        while not self.stop_event.is_set():
            timeout = max(1, next_full - time.time())
            self._rescan.wait(timeout)
            self._rescan.clear()
            jobs = []
            while not self._scan_jobs.empty():
                jobs.append(self._scan_jobs.get_nowait())
            if not jobs and time.time() >= next_full:
                jobs = [(None, False)]
            # a full scan makes queued folder scans unnecessary (unless they re-read tags)
            if any(f is None and not r for f, r in jobs):
                jobs = [(f, r) for f, r in jobs if r] or [(None, False)]
                if (None, False) not in jobs:
                    jobs.insert(0, (None, False))
            for folder, reread in dict.fromkeys(jobs):
                self._do_scan(folder, reread)
                if folder is None:
                    next_full = time.time() + self.settings["rescan_hours"] * 3600

    # quick counts from the small tables: refreshed after every admin change
    SMALL_COUNTS = {
        "with_popularity": "SELECT COUNT(*) FROM artists WHERE pop_has_data=1",
        "artists_checked": "SELECT COUNT(*) FROM artists WHERE pop_checked IS NOT NULL",
        "artists_deezer": "SELECT COUNT(*) FROM artists WHERE dz_checked IS NOT NULL",
        "artists_lb_genres": "SELECT COUNT(*) FROM artists WHERE lb_tags_checked IS NOT NULL AND COALESCE(mb_tags,'') != ''",
        "banned_artists": "SELECT COUNT(*) FROM artists WHERE banned=1",
        "banned_albums": "SELECT COUNT(*) FROM album_bans",
        "connected_pairs": "SELECT COUNT(*) FROM pairs WHERE enabled=1",
        "suggested_pairs": "SELECT COUNT(*) FROM pairs WHERE source='suggested'",
    }
    # the song table is read once, in one pass, every 5 minutes
    TRACK_COUNTS = """SELECT COUNT(*), COUNT(DISTINCT artist_key), SUM(analyzed=1), SUM(analyzed=-1), SUM(banned=1)
                      FROM tracks WHERE missing=0"""

    def _counts_loop(self):
        """Library totals for the admin page, worked out here so the page never waits on them."""
        self.counts = {}
        self.wait_until_on_air(grace=5, limit=300)     # don't compete with the song list for the disk
        last_full = 0
        while True:
            try:
                conn = db.connect()
                c = dict(self.counts)
                c.update({k: conn.execute(q).fetchone()[0] for k, q in self.SMALL_COUNTS.items()})
                if time.time() - last_full > 300:
                    last_full = time.time()
                    r = conn.execute(self.TRACK_COUNTS).fetchone()
                    c.update(tracks=r[0], artists=r[1], analyzed=r[2] or 0, failed=r[3] or 0, banned_tracks=r[4] or 0)
                c["as_of"] = time.time()
                self.counts = c
            except Exception:
                log.exception("library counts")
            self._counts_wake.wait(60)
            self._counts_wake.clear()
            if self.stop_event.is_set():
                return

    def poke_counts(self):
        self._counts_wake.set()

    def update_peak(self):
        """Today's highest listener count (checked every minute and whenever the admin page asks)."""
        import datetime
        today = datetime.date.today().isoformat()
        if self.peak["date"] != today:
            self.peak = {"date": today, "n": 0}
        self.peak["n"] = max(self.peak["n"], self.broadcaster.count())
        return self.peak["n"]

    def _housekeeping_loop(self):
        n = 0
        while not self.stop_event.wait(60):
            n += 1
            self.update_peak()
            # The line-up is planned by when each song will play, so shows are already in it. This is the backup:
            # if timing drifted (skips, requests) and a planned song now falls in a different show, re-plan from there.
            try:
                self.mixer.check_schedule()
            except Exception:
                log.exception("schedule check")
            if n % 5 == 0:   # listener counts for the Stats tab
                try:
                    now, cnt = time.time(), self.broadcaster.count()
                    db.write(lambda c: (c.execute("INSERT INTO listener_counts (ts, listeners) VALUES (?,?)", (now, cnt)),
                                        c.execute("DELETE FROM listener_counts WHERE ts < ?", (now - 400 * 86400,))))
                except Exception:
                    log.exception("listener log")
            if n % 10 == 0:  # pick up newly analyzed tracks; daily connected-track suggestions (if switched on)
                try:
                    if self.settings["suggest_connected"] and time.time() - self.pairs_job.get("finished", 0) > 86400:
                        self.find_pairs(auto=True)
                except Exception:
                    log.exception("pair suggestions")
                if self.analyzer.state.get("running"):
                    self.picker.request_reload(background=True)

    def run(self):
        s = self.settings
        try:
            with open(os.path.join(BASE_DIR, "VERSION")) as f:
                version = f.read().strip()
        except OSError:
            version = "?"
        log.info("Starting %s (Vibe Radio %s)", s["station_name"], version)
        if not s["setup_complete"]:
            log.warning("First-run setup not finished: open the admin page to choose your music folders.")
        self.firewall_state = netutil.sync_firewall(s["public_port"], s["admin_port"])
        self.running_ports = {"public": s["public_port"], "admin": s["admin_port"]}
        make_server(s["public_port"], PublicHandler, self)
        make_server(s["admin_port"], AdminHandler, self)
        log.info("Public page: http://<this-pc>:%d/   Admin: http://localhost:%d/", s["public_port"], s["admin_port"])
        os.makedirs(s.path_setting("station_id_folder"), exist_ok=True)
        os.makedirs(s.path_setting("show_clip_folder"), exist_ok=True)
        watchdog.start(s["admin_port"], audio_last=lambda: self.mixer.last_emit, audio_expected=self.on_air)
        threading.Thread(target=self._scan_loop, name="scanner", daemon=True).start()
        threading.Thread(target=self._housekeeping_loop, name="housekeeping", daemon=True).start()
        threading.Thread(target=self._counts_loop, name="counts", daemon=True).start()
        # 1. the song list (a second or two from the snapshot; the first time it's read from the database)
        try:
            self.picker.warm_up()
        except Exception:
            log.exception("Loading the song list failed")
        # 2. music
        self.mixer.start()

        # 3. everything else, once music is playing
        def later():
            self.wait_until_on_air()
            try:
                db.upgrade_genres_v2()          # one-time re-sort of stored genres (1.0.9)
            except Exception:
                log.exception("Updating genre groups")
            self.picker.request_reload()
            threading.Thread(target=self.plex.loop, args=(self.stop_event,), name="plex", daemon=True).start()
            self.analyzer.start()
            self.popularity.start()
        threading.Thread(target=later, name="start-later", daemon=True).start()
        try:
            while not self.stop_event.wait(1):
                pass
        except KeyboardInterrupt:
            pass
        log.info("Stopping")
        try:
            self.picker.save_on_stop()
        except Exception:
            log.exception("Saving the song list")
        self.mixer.stop_event.set()
        self.analyzer.stop_event.set()
        self.popularity.stop_event.set()
        return self.exit_code


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--add-folder", action="append", default=[])
    ap.add_argument("--console", action="store_true", help="also log to the console")
    ap.add_argument("--parent-pid", type=int, default=0, help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.add_folder:
        s = Settings()
        folders = list(s["music_folders"])
        for f in args.add_folder:
            f = os.path.abspath(f)
            if f not in folders:
                folders.append(f)
        s.update({"music_folders": folders})
        print("Music folders:", folders)
        return 0
    setup_logging(args.console)
    if args.parent_pid:
        watch_parent(args.parent_pid)
    code = App().run()
    os._exit(code)  # make sure worker processes and threads don't keep us alive


if __name__ == "__main__":
    sys.exit(main())
