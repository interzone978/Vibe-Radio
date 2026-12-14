"""Nightly backups of the database and settings (zip files)."""
import datetime
import glob
import logging
import os
import sqlite3
import tempfile
import threading
import time
import zipfile

from config import DB_PATH, SETTINGS_PATH

log = logging.getLogger("backup")
PREFIX = "viberadio-backup-"


class Backups:
    def __init__(self, settings):
        self.settings = settings
        self.state = {"last": None, "last_file": None, "last_error": "", "running": False}
        self.lock = threading.Lock()
        try:
            newest = self.list()
            if newest:
                self.state.update(last=newest[0]["time"], last_file=newest[0]["file"])
        except OSError:
            pass
        self.wake = threading.Event()
        threading.Thread(target=self._loop, name="backup", daemon=True).start()

    def folder(self):
        return self.settings.path_setting("backup_folder")

    def list(self):
        files = sorted(glob.glob(os.path.join(self.folder(), PREFIX + "*.zip")), reverse=True)
        return [{"file": os.path.basename(f), "size_mb": round(os.path.getsize(f) / 1e6, 1),
                 "time": os.path.getmtime(f)} for f in files]

    def run_now(self):
        threading.Thread(target=self.backup, name="backup-now", daemon=True).start()

    def backup(self):
        with self.lock:
            self.state["running"] = True
            try:
                folder = self.folder()
                os.makedirs(folder, exist_ok=True)
                stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M")
                out = os.path.join(folder, PREFIX + stamp + ".zip")
                fd, tmpdb = tempfile.mkstemp(suffix=".db")
                os.close(fd)
                try:
                    src = sqlite3.connect(DB_PATH, timeout=60)
                    dst = sqlite3.connect(tmpdb)
                    src.backup(dst)      # consistent copy even while the station is running
                    dst.close()
                    src.close()
                    tmpzip = out + ".partial"
                    with zipfile.ZipFile(tmpzip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
                        z.write(tmpdb, "station.db")
                        if os.path.exists(SETTINGS_PATH):
                            z.write(SETTINGS_PATH, "settings.json")
                        z.writestr("HOW-TO-RESTORE.txt",
                                   "1. Start menu > Vibe Radio > Stop station\r\n"
                                   "2. Copy station.db and settings.json from this zip into the station's 'data' folder,\r\n"
                                   "   replacing the files there (delete station.db-wal and station.db-shm if present).\r\n"
                                   "3. Start menu > Vibe Radio > Start station\r\n")
                    os.replace(tmpzip, out)
                finally:
                    try:
                        os.remove(tmpdb)
                    except OSError:
                        pass
                self._prune()
                self.state.update(last=time.time(), last_file=os.path.basename(out), last_error="")
                log.info("Backup written: %s", out)
            except Exception as e:
                self.state["last_error"] = str(e)[:200]
                log.exception("Backup failed")
            finally:
                self.state["running"] = False

    def _prune(self):
        keep = self.settings["backup_keep"]
        files = sorted(glob.glob(os.path.join(self.folder(), PREFIX + "*.zip")), reverse=True)
        for f in files[keep:]:
            try:
                os.remove(f)
            except OSError:
                pass

    def _loop(self):
        time.sleep(60)
        while True:
            s = self.settings
            if s["backups_enabled"]:
                now = datetime.datetime.now()
                newest = self.list()
                last = newest[0]["time"] if newest else 0
                due_today = now.hour >= s["backup_hour"]
                last_dt = datetime.datetime.fromtimestamp(last) if last else None
                already = last_dt and (last_dt.date() == now.date() and last_dt.hour >= s["backup_hour"])
                if due_today and not already and (time.time() - last) > 3 * 3600:
                    self.backup()
            self.wake.wait(600)
            self.wake.clear()
