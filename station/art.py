"""Cover art: embedded art -> cover.jpg in the folder -> (optional) Cover Art Archive download, cached."""
import collections
import hashlib
import json
import logging
import os
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import db
import scanner
from config import DATA_DIR
from textutil import artist_key, title_key

log = logging.getLogger("art")
CACHE_DIR = os.path.join(DATA_DIR, "art")
RETRY_MISSING_DAYS = 30


class ArtStore:
    def __init__(self, settings):
        self.settings = settings
        self.mem = collections.OrderedDict()
        self.lock = threading.Lock()
        self.q = queue.Queue()
        self._last_mb = 0.0
        threading.Thread(target=self._worker, name="art", daemon=True).start()

    # ---------- lookup
    def _row(self, track_id):
        return db.connect().execute("SELECT path, artist, albumartist, album, album_key, album_mbid FROM tracks WHERE id=?",
                                    (track_id,)).fetchone()

    @staticmethod
    def _cache_path(album_key):
        h = hashlib.sha1((album_key or "").encode("utf-8")).hexdigest()
        return os.path.join(CACHE_DIR, h + ".jpg"), os.path.join(CACHE_DIR, h + ".none")

    def get(self, track_id):
        """(bytes, mime) or (None, None). Never touches the network."""
        with self.lock:
            if track_id in self.mem:
                self.mem.move_to_end(track_id)
                return self.mem[track_id]
        row = self._row(track_id)
        data = (None, None)
        if row:
            data = scanner.find_art(row["path"])
            if not data[0]:
                jpg, _ = self._cache_path(row["album_key"])
                if os.path.exists(jpg):
                    with open(jpg, "rb") as f:
                        data = (f.read(), "image/jpeg")
        if data[0]:
            with self.lock:
                self.mem[track_id] = data
                while len(self.mem) > 64:
                    self.mem.popitem(last=False)
        return data

    def prefetch(self, track_id):
        """Called when a song is lined up, so its art is ready by the time it airs."""
        if self.settings["fetch_missing_art"]:
            self.q.put(track_id)

    # ---------- download
    def _http(self, url, as_json):
        contact = self.settings["contact_email"] or "personal use"
        req = urllib.request.Request(url, headers={"User-Agent": "VibeRadioStation/1.0 ( %s )" % contact})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read()
        return json.loads(data.decode("utf-8")) if as_json else data

    def _mb(self, url):
        wait = self._last_mb + 1.1 - time.time()
        if wait > 0:
            time.sleep(wait)
        self._last_mb = time.time()
        return self._http(url, True)

    def _find_release(self, row):
        if row["album_mbid"]:
            return row["album_mbid"]
        artist = row["albumartist"] or row["artist"] or ""
        q = 'release:"%s" AND artist:"%s"' % (row["album"].replace('"', ""), artist.replace('"', ""))
        d = self._mb("https://musicbrainz.org/ws/2/release/?query=%s&limit=10&fmt=json" % urllib.parse.quote(q))
        want_album, want_artist = title_key(row["album"], loose=True), artist_key(artist)
        best = None
        for rel in d.get("releases", []):
            if rel.get("score", 0) < 85 or title_key(rel.get("title", ""), loose=True) != want_album:
                continue
            credit = " ".join(c.get("name", "") + c.get("joinphrase", "") for c in rel.get("artist-credit", []))
            if want_artist and artist_key(credit) != want_artist and want_artist not in ("various artists", "various"):
                continue
            # prefer official releases with front art
            rank = (1 if rel.get("status") == "Official" else 0)
            if best is None or rank > best[0]:
                best = (rank, rel["id"])
        return best[1] if best else None

    def _worker(self):
        os.makedirs(CACHE_DIR, exist_ok=True)
        while True:
            tid = self.q.get()
            try:
                row = self._row(tid)
                if not row:
                    continue
                if scanner.find_art(row["path"])[0]:
                    continue
                jpg, none = self._cache_path(row["album_key"])
                if os.path.exists(jpg):
                    continue
                if os.path.exists(none) and time.time() - os.path.getmtime(none) < RETRY_MISSING_DAYS * 86400:
                    continue
                rid = self._find_release(row)
                data = None
                if rid:
                    try:
                        data = self._http("https://coverartarchive.org/release/%s/front-500" % rid, False)
                    except urllib.error.HTTPError as e:
                        if e.code != 404:
                            continue        # temporary problem: try again another time
                        data = None
                if data:
                    with open(jpg, "wb") as f:
                        f.write(data)
                    log.info("Downloaded cover art: %s - %s", row["artist"], row["album"])
                else:
                    open(none, "w").close()
            except Exception as e:
                log.debug("Cover art lookup failed for %s: %s", tid, e)
