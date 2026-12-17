"""Chooses the next song.

Hard rules (never broken unless the library runs dry):
  * artist cooldown, song cooldown (duplicates count as the same song), optional album cooldown
  * banned tracks/artists, length limits, non-songs, holiday music out of season
Soft preferences:
  * sampling weights: boost list, new releases, likes, holiday in season
  * scores: smooth segue, keep moving through genres/eras, popularity, time-of-day mood,
    original version over compilation copies
Special cases: connected tracks always play together, admin queue, listener requests,
scheduled shows.
"""
import datetime
import json
import logging
import os
import pickle
import sqlite3
import random
import re
import threading
import time
import warnings

import numpy as np

import db
import pairs
import plexsonic
from config import DATA_DIR
from textutil import FAMILY_NAMES, GENRE_NAMES, PARENT, UMBRELLA_GENRES, album_is_live, genre_distance, refine_genre, artist_key, genre_family, tag_items, tag_tokens

# how far apart two genres are: 0 same, 1 same family / linked sub-genres, 2 neighbouring families, 3 far
NEAR = np.array([[genre_distance(a, b) for b in GENRE_NAMES] for a in GENRE_NAMES], dtype=np.int64)
FAMILY_OF = np.array([FAMILY_NAMES.index(PARENT.get(g, "other")) for g in GENRE_NAMES], dtype=np.int64)

log = logging.getLogger("picker")

# Camelot wheel number for each pitch class (C=0) in major / minor
_CAMELOT_MAJOR = [8, 3, 10, 5, 12, 7, 2, 9, 4, 11, 6, 1]
_CAMELOT_MINOR = [5, 12, 7, 2, 9, 4, 11, 6, 1, 8, 3, 10]
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def camelot(pc, mode):
    if pc is None or pc < 0:
        return None
    return (_CAMELOT_MAJOR if mode == 1 else _CAMELOT_MINOR)[int(pc)], mode


def key_distance(a, b):
    """0 = same key, ~0.33 = compatible neighbour, 1 = clash."""
    if a is None or b is None:
        return 0.5
    (na, ma), (nb, mb) = a, b
    d = min((na - nb) % 12, (nb - na) % 12)
    if ma == mb:
        return {0: 0.0, 1: 0.33}.get(d, min(1.0, 0.33 + 0.22 * d))
    return 0.33 if d == 0 else min(1.0, 0.5 + 0.2 * d)


def _hm(s, default):
    try:
        h, m = str(s).strip().split(":")
        return int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return default


def in_window(now, start, end):
    """now/start/end in minutes since midnight; handles windows that cross midnight."""
    if start == end:
        return False
    if start < end:
        return start <= now < end
    return now >= start or now < end


def _md(s, default):
    try:
        m, d = str(s).strip().split("-")
        return int(m) * 100 + int(d)
    except (ValueError, AttributeError):
        return default


def holiday_in_season(settings, today=None):
    today = today or datetime.date.today()
    md = today.month * 100 + today.day
    a, b = _md(settings["holiday_start"], 1125), _md(settings["holiday_end"], 1231)
    return a <= md <= b if a <= b else (md >= a or md <= b)


def _word_regex(words):
    words = [w.strip().lower() for w in words if w.strip()]
    if not words:
        return None
    return re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(w) for w in words) + r")(?![a-z0-9])", re.I)


def _z(v):
    v = np.asarray(v, dtype=np.float64)
    ok = ~np.isnan(v)
    if ok.sum() < 2:
        return np.zeros(len(v))
    m, s = v[ok].mean(), v[ok].std() or 1.0
    return np.where(ok, (v - m) / s, 0.0)


class Library:
    """In-memory arrays of every playable track, for fast scoring."""

    def __init__(self, settings, conn=None):
        s = settings
        conn = conn or db.connect()
        t_start = time.time()
        sql = """
            SELECT t.id, t.path, t.title, t.album, t.artist, COALESCE(a.mb_tags, '') AS mb_tags,
                   COALESCE(a.plex_styles, '') AS plex_styles, COALESCE(a.plex_similar, '') AS plex_similar,
                   COALESCE(ap.styles, '') AS album_styles, COALESCE(ap.types, '') AS album_types,
                   (alo.album_key IS NOT NULL) AS live_ok, t.genre, t.artist_key, t.album_key, t.song_key, t.is_compilation,
                   COALESCE(NULLIF(ag.family,''), NULLIF(a.genre_override,''), NULLIF(t.genre_family,''), a.genre_family, '') AS genre_family,
                   t.year, t.popularity, t.analyzed, t.loudness, t.key_pc, t.key_mode, t.key_conf, t.bpm,
                   t.in_db, t.in_bpm, t.in_bright, t.in_flux, t.out_db, t.out_bpm, t.out_bright, t.out_flux,
                   COALESCE(a.pop_has_data, 0) AS pop_has_data, COALESCE(a.boost, 1) AS artist_boost,
                   COALESCE(ab.boost, 1) AS album_boost, COALESCE(lk.n, 0) AS likes,
                   t.duration, t.cue_in, t.cue_out
            FROM tracks AS t NOT INDEXED
                          LEFT JOIN artists a ON a.artist_key = t.artist_key
                          LEFT JOIN album_genres ag ON ag.album_key = t.album_key
                          LEFT JOIN album_plex ap ON ap.album_key = t.album_key
                          LEFT JOIN album_live_ok alo ON alo.album_key = t.album_key
                          LEFT JOIN album_boosts ab ON ab.album_key = t.album_key
                          LEFT JOIN album_bans abn ON abn.album_key = t.album_key
                          LEFT JOIN (SELECT track_id, COUNT(*) n FROM likes GROUP BY track_id) lk ON lk.track_id = t.id
            WHERE t.missing=0 AND t.banned=0 AND COALESCE(a.banned,0)=0 AND abn.album_key IS NULL AND t.analyzed >= 0
              AND (t.duration IS NULL OR t.duration = 0 OR (t.duration >= ? AND t.duration <= ?))
        """
        cur = conn.cursor()
        cur.row_factory = None          # plain tuples: much faster than named rows for 100k+ tracks
        cur.execute(sql, (s["min_track_seconds"], s["max_track_seconds"]))
        names = [d[0] for d in cur.description]
        rows = cur.fetchall()     # read straight through the table (one sequential pass over the file)
        t_read = time.time()
        n = len(rows)
        cols = dict(zip(names, zip(*rows))) if n else {k: () for k in names}
        self.n = n
        self.from_snapshot = False
        self.loaded_day = datetime.date.today()
        self.ids = np.array(cols["id"], dtype=np.int64)
        self.index = {int(t): i for i, t in enumerate(self.ids)}
        self.paths = list(cols["path"])

        def intern(values):
            names = sorted(set(values))
            m = {a: i for i, a in enumerate(names)}
            return names, np.array([m[a] for a in values], dtype=np.int64)

        self.artist_names, self.artist = intern([v or "" for v in cols["artist_key"]])
        self.album_names, self.album = intern([v or "" for v in cols["album_key"]])
        if s["treat_duplicates_as_same"]:
            keys = [k or ("#%d" % i) for k, i in zip(cols["song_key"], cols["id"])]
        else:
            keys = ["#%d" % i for i in cols["id"]]
        self.song_names, self.song = intern(keys)
        fam_idx = {f: i for i, f in enumerate(GENRE_NAMES)}
        use_plex = s["plex_info_enabled"]
        # a general genre ("punk") made specific from the album's or artist's Plex styles and MusicBrainz tags
        refined = {}

        def genre_of(g, al_st, pl_st, mb):
            if g not in PARENT or g == "other":
                return g
            k = (g, al_st, pl_st, mb)
            if k not in refined:
                refined[k] = refine_genre(g, al_st if use_plex else "", pl_st if use_plex else "", mb)
            return refined[k]
        self.family = np.array([fam_idx.get(genre_of(g, al, pl, mb), -1) for g, al, pl, mb in
                                zip(cols["genre_family"], cols["album_styles"], cols["plex_styles"], cols["mb_tags"])],
                               dtype=np.int64)
        if use_plex:
            # no genre yet: Plex's genre/style for the album
            cache = {}
            for i in np.where(self.family < 0)[0].tolist():
                st = cols["album_styles"][i]
                if st:
                    if st not in cache:
                        f = genre_family(st)
                        cache[st] = fam_idx.get(f, -1) if f != "other" else -1
                    self.family[i] = cache[st]
        # songs with no genre at all (often one-offs on compilations) take the album's most common genre
        unknown = np.where(self.family < 0)[0]
        if len(unknown):
            votes = {}
            for al, f in zip(self.album.tolist(), self.family.tolist()):
                if f >= 0:
                    d = votes.setdefault(al, {})
                    d[f] = d.get(f, 0) + 1
            for i in unknown.tolist():
                d = votes.get(int(self.album[i]))
                if d:
                    self.family[i] = max(d, key=d.get)
        # detailed genre tags per artist (post-punk, noise rock…), for "how close are these two artists"
        tags, labels = {}, {}
        for a, mt, g in zip(self.artist.tolist(), cols["mb_tags"], cols["genre"]):
            t = tags.get(a)
            if t is None:
                t = tags[a] = set()
                for k, lab in tag_items(mt)[:12]:
                    t.add(k)
                    labels.setdefault(k, lab)
            if g and len(t) < 16:
                for k, lab in tag_items(g):
                    t.add(k)
                    labels.setdefault(k, lab)
        similar = {}
        if use_plex:
            # Plex's genres and styles (artist + its albums) count as detailed tags too
            done = set()
            for a, ps, sim in zip(self.artist.tolist(), cols["plex_styles"], cols["plex_similar"]):
                if a in done:
                    continue
                done.add(a)
                if ps:
                    t = tags.setdefault(a, set())
                    for k, lab in tag_items(ps, keep_slash=True)[:16]:
                        if lab in UMBRELLA_GENRES:
                            continue          # "Pop/Rock" etc.: used for the broad group only
                        t.add(k)
                        labels.setdefault(k, lab)
                if sim:
                    similar[a] = sim.split("|")
        self.tag_labels = labels
        df = {}
        for t in tags.values():
            for x in t:
                df[x] = df.get(x, 0) + 1
        n_art = max(1, len(tags))
        self.tag_idf = {x: float(np.log(1 + n_art / c)) for x, c in df.items()}
        self.artist_tags = [frozenset(tags.get(a, ())) for a in range(len(self.artist_names))]
        # Plex's similar artists, as artist numbers (both directions count)
        name_idx = {k: i for i, k in enumerate(self.artist_names)}
        sims = [set() for _ in self.artist_names]
        for a, keys in similar.items():
            for k in keys:
                b = name_idx.get(k)
                if b is not None and b != a:
                    sims[a].add(b)
                    sims[b].add(a)
        self.artist_similar = [frozenset(x) for x in sims]
        self.year = np.array([y or -1 for y in cols["year"]], dtype=np.int64)
        self.decade = np.where(self.year > 0, self.year // 10 * 10, -1)
        # how long each song plays on air (after trimming silence), for fitting songs to show start and end times
        self.length = np.array([((co - (ci or 0)) if co else (du or 0)) or 0.0
                                for du, ci, co in zip(cols["duration"], cols["cue_in"], cols["cue_out"])], dtype=np.float32)

        def col(name, default=np.nan):
            a = np.array(cols[name], dtype=np.float64)      # None becomes NaN
            if not (isinstance(default, float) and np.isnan(default)):
                a = np.where(np.isnan(a), default, a)
            return a

        self.analyzed = np.array([v == 1 for v in cols["analyzed"]], dtype=bool)
        pop = col("popularity")
        has = np.array([bool(v) for v in cols["pop_has_data"]], dtype=bool)
        self.pop_known = has & ~np.isnan(pop)
        self.pop = np.where(np.isnan(pop), 0.5, pop)
        self.loudness = col("loudness")
        self.key_pc = col("key_pc", -1)
        self.key_mode = col("key_mode", -1)
        self.key_conf = col("key_conf", 0)
        for f in ("in_db", "in_bpm", "in_bright", "in_flux", "out_db", "out_bpm", "out_bright", "out_flux", "bpm"):
            setattr(self, f, col(f))
        self.n_analyzed = int(self.analyzed.sum())

        # Energy (for time-of-day moods): busy + bright + fast = high energy
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=RuntimeWarning)
            flux = np.nanmean(np.vstack([self.in_flux, self.out_flux]), axis=0) if n else np.zeros(0)
            bright = np.log(np.nanmean(np.vstack([self.in_bright, self.out_bright]), axis=0) + 1) if n else np.zeros(0)
        self.energy = np.clip(_z(flux) + _z(bright) + 0.5 * _z(self.bpm), -3, 3) if n else np.zeros(0)

        # Non-songs and holiday music
        rx = _word_regex(s["nonsong_words"]) if s["skip_nonsongs"] else None
        titles, albums, genres = cols["title"], cols["album"], cols["genre"]
        self.nonsong = np.array([bool(rx.search(t or "")) for t in titles] if rx else [False] * n, dtype=bool)
        hx = _word_regex(s["holiday_words"])
        hfolders = [os.path.normcase(os.path.abspath(f)) for f in s["holiday_folders"] if f]
        hprefix = tuple(h.rstrip("\\/") + os.sep for h in hfolders)
        self.holiday = np.array([
            bool(hx and hx.search(" | ".join((t or "", al or "", g or "", os.path.dirname(p)))))
            or bool(hprefix and os.path.normcase(p).startswith(hprefix))
            for t, al, g, p in zip(titles, albums, genres, self.paths)], dtype=bool)

        # Compilation copies of songs that also exist on an original album
        # live albums: Plex says so, or the album's name does; "Always allow" in the browser makes them count as studio
        live_cache = {}

        def is_live(name, types):
            k = (name, types)
            if k not in live_cache:
                live_cache[k] = album_is_live(name, types, use_plex)
            return live_cache[k]
        self.live_raw = np.array([is_live(al, ty) for al, ty in zip(cols["album"], cols["album_types"])], dtype=bool)
        self.live = self.live_raw & ~np.array([bool(v) for v in cols["live_ok"]], dtype=bool)
        comp = np.array([bool(v) or (use_plex and "compilation" in (ty or "").lower())
                         for v, ty in zip(cols["is_compilation"], cols["album_types"])], dtype=bool)
        has_original = np.zeros(len(self.song_names), dtype=bool)
        if n:
            has_original[self.song[~comp]] = True
        self.dup_copy = comp & has_original[self.song] if n else np.zeros(0, bool)

        # Sampling weights that don't change minute to minute
        boost = np.ones(n)
        if s["boosts_enabled"]:
            boost *= col("artist_boost", 1.0) * col("album_boost", 1.0)
        if s["likes_enabled"] and s["like_boost"] > 0:
            boost *= 1 + s["like_boost"] * np.minimum(col("likes", 0.0), 10)
        nb, ny = s["new_boost"], max(1, s["new_years"])
        age = datetime.date.today().year - self.year
        self.is_new = (self.year > 0) & (age >= 0) & (age < ny)
        if nb > 0:
            boost *= np.where(self.is_new, 1 + 2 * nb * (1 - age / ny), 1.0)
        self.base_weight = boost
        self.next_of, self.prev_of = pairs.load_maps(conn)
        log.info("Library loaded: %d playable tracks (%d analyzed, %d holiday, %d non-songs skipped, %d new releases)",
                 n, self.n_analyzed, int(self.holiday.sum()), int(self.nonsong.sum()), int(self.is_new.sum()))
        # for the admin search: one lower-case line per song, searched in memory (no disk access)
        self.search_text = ["%s\t%s\t%s" % ((ar or "").lower(), (ti or "").lower(), (al or "").lower())
                            for ar, ti, al in zip(cols["artist"], cols["title"], cols["album"])]
        self.blocked = np.zeros(n, dtype=bool)
        sv, has = plexsonic.load_for_library(self.ids)
        self.sonic = sv.astype(np.float16) if sv is not None else None
        self.has_sonic = has if has is not None else np.zeros(n, dtype=bool)
        self.timing = {"read": t_read - t_start, "process": time.time() - t_read}


def _block(lib, kind, key, on):
    if not hasattr(lib, "blocked"):
        lib.blocked = np.zeros(lib.n, dtype=bool)
    if kind == "track":
        i = lib.index.get(int(key))
        if i is not None:
            lib.blocked[i] = on
    elif kind == "artist":
        try:
            lib.blocked[lib.artist == lib.artist_names.index(key)] = on
        except ValueError:
            pass
    elif kind == "album":
        try:
            lib.blocked[lib.album == lib.album_names.index(key)] = on
        except ValueError:
            pass


def parse_years(text):
    """'1979' -> (1979, 1979); '1977-1982' (also with spaces, en dash or 'to') -> (1977, 1982). None if it isn't years."""
    nums = [int(x) for x in re.findall(r"\d{4}", text or "")]
    if not nums or len(nums) > 2 or not all(1000 <= n <= 2999 for n in nums):
        return None
    return (min(nums), max(nums))




# ---------- startup snapshot
# The song list is saved to a file now and then; on startup it's read back in a second or two,
# so the station is on air right away. The full list is then rebuilt in the background.
SNAPSHOT_PATH = os.path.join(DATA_DIR, "songlist.cache")
SNAPSHOT_EVERY = 1800
BACKGROUND_EVERY = 900        # new analysis / popularity results: a fresh song list at most every 15 minutes
SNAPSHOT_VERSION = 10
_SNAPSHOT_KEYS = ("min_track_seconds", "max_track_seconds", "treat_duplicates_as_same", "skip_nonsongs", "nonsong_words",
                  "holiday_words", "holiday_folders", "boosts_enabled", "likes_enabled", "like_boost", "new_boost", "new_years",
                  "plex_info_enabled")


def _snapshot_key(settings):
    return json.dumps([SNAPSHOT_VERSION] + [settings[k] for k in _SNAPSHOT_KEYS], sort_keys=True, default=str)


def save_snapshot(lib, settings):
    try:
        tmp = SNAPSHOT_PATH + ".tmp"
        with open(tmp, "wb") as f:
            pickle.dump({"key": _snapshot_key(settings), "lib": lib}, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, SNAPSHOT_PATH)
    except Exception as e:
        log.warning("Couldn't save the song list snapshot: %s", e)


def load_snapshot(settings):
    try:
        with open(SNAPSHOT_PATH, "rb") as f:
            d = pickle.load(f)
        if d.get("key") != _snapshot_key(settings):
            return None
        lib = d["lib"]
        lib.from_snapshot = True
        return lib if lib.n else None
    except FileNotFoundError:
        return None
    except Exception as e:
        log.warning("Couldn't read the song list snapshot (it will be rebuilt): %s", e)
        return None


class Picker:
    def __init__(self, settings):
        self.settings = settings
        self.lock = threading.Lock()          # guards the library and pick history
        self.plock = threading.Lock()         # guards `pending` only (the audio engine touches it; never held long)
        self.reload_lock = threading.Lock()
        self.lib = None
        self.reload_requested = True
        self.queue = []          # track ids requested from the admin page
        self._shows_cache = (0.0, [])
        self.last_show = None    # the show on air when the last song picked will play
        self.history = []        # recent picks: dicts with family, decade, idx
        self.pending = []        # picked but not yet started: (track_id, artist_key, album_key, song_idx, time)
        self.rng = random.Random()
        self.last_reason = ""
        self.last_detail = None
        self.last_request_id = None
        self.skipped = {}        # track id -> time until which it won't be picked again (skipped from the line-up)
        self.state = {"loading": False, "loaded": None, "source": None}
        self._snap_saved = 0
        self._async_running = False
        self.save_soon = False        # an admin change (ban, boost…): save the snapshot at the next rebuild
        self.bg_reload = False
        self.blocks = set()           # bans applied in memory since the last rebuild
        self._bconn = None
        self.on_fresh_list = None

    def request_reload(self, background=False):
        """Ask for a fresh song list. background=True (new analysis or popularity results) waits until
        at least BACKGROUND_EVERY seconds after the last rebuild; admin changes rebuild right away.
        Either way the rebuild runs in the background: nothing ever waits for it."""
        if background:
            self.bg_reload = True
        else:
            self.reload_requested = True

    def _needs_reload(self):
        if self.lib is None or self.reload_requested or self.lib.loaded_day != datetime.date.today() or self.lib.from_snapshot:
            return True
        return self.bg_reload and time.time() - self.state.get("loaded", 0) > BACKGROUND_EVERY

    def _build(self, why):
        t0 = time.time()
        self.state.update(loading=True, loading_since=t0, loading_why=why)
        try:
            new = Library(self.settings, conn=self._build_conn())
        finally:
            self.state["loading"] = False
        took = time.time() - t0
        tm = new.timing
        log.info("Song list built in %.1f s (reading the database %.1f s, processing %.1f s)",
                 took, tm.get("read", 0), tm.get("process", 0))
        self.state.update(loaded=time.time(), build_seconds=round(took, 1), read_seconds=round(tm.get("read", 0), 1),
                          source="library")
        if self.save_soon or self._snap_saved == 0 or time.time() - self._snap_saved > SNAPSHOT_EVERY:
            if time.time() - self._snap_saved > 300 or self._snap_saved == 0:
                self.save_soon = False
                self._snap_saved = time.time()
                threading.Thread(target=save_snapshot, args=(new, self.settings), name="snapshot", daemon=True).start()
        return new

    def _build_conn(self):
        """A connection only for song-list builds (one build at a time, guarded by reload_lock)."""
        if self._bconn is None:
            c = sqlite3.connect(db.DB_PATH, timeout=30, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA busy_timeout=30000")
            try:
                c.execute("PRAGMA mmap_size=536870912")     # read the file through memory mapping where possible
            except sqlite3.Error:
                pass
            self._bconn = c
        return self._bconn

    def _swap(self, new):
        with self.lock:
            # bans made while the new list was being built still count
            for kind, key in self.blocks:
                _block(new, kind, key, True)
            self.lib = new
            self.history = [h for h in self.history if h.get("id") in new.index]
            for h in self.history:
                h["idx"] = new.index[h["id"]]

    def block(self, kind, key, on=True):
        """Ban/unban right now, without waiting for a rebuild. kind: 'track' (id), 'artist' or 'album' (key).
        An unban adds songs back at the next rebuild (they aren't in the current list)."""
        with self.lock:
            if on:
                self.blocks.add((kind, key))
            else:
                self.blocks.discard((kind, key))
            if self.lib is not None:
                _block(self.lib, kind, key, on)
        self.request_reload()

    def allow_live(self, album_key, on=True):
        """'Always allow' a live album (plays like a studio album), right away."""
        with self.lock:
            lib = self.lib
            if lib is not None and getattr(lib, "live", None) is not None:
                try:
                    ai = lib.album_names.index(album_key)
                except ValueError:
                    ai = -1
                if ai >= 0:
                    sel = lib.album == ai
                    lib.live[sel] = False if on else lib.live_raw[sel]
        self.request_reload()

    def refresh(self):
        """Start a background rebuild of the song list if one is due. Never waits for it, except the
        very first time (nothing to play yet)."""
        if not self._needs_reload():
            return
        if self.lib is None:
            with self.reload_lock:
                if self.lib is None:
                    self.reload_requested = self.bg_reload = False
                    self._swap(self._build("startup"))
            return
        self._refresh_async()

    def _refresh_async(self):
        if self._async_running:
            return
        self._async_running = True

        def run():
            try:
                with self.reload_lock:
                    if not self._needs_reload():
                        return
                    was_snapshot = self.lib is not None and self.lib.from_snapshot
                    self.reload_requested = self.bg_reload = False
                    before = set(self.blocks)
                    self._swap(self._build("startup" if was_snapshot else "changes"))
                    self.blocks -= before            # those bans are in the database the new list was read from
                    if was_snapshot and self.on_fresh_list:
                        # the songs lined up from the saved copy are chosen again from the fresh list
                        self.on_fresh_list()
            except Exception:
                log.exception("Rebuilding the song list failed")
            finally:
                self._async_running = False
        threading.Thread(target=run, name="library-refresh", daemon=True).start()

    def warm_up(self):
        """Called once at startup: get a song list as fast as possible."""
        with self.reload_lock:
            if self.lib is not None:
                return
            snap = load_snapshot(self.settings)
            if snap is not None:
                self.reload_requested = False
                self.state.update(loaded=time.time(), source="snapshot")
                self._swap(snap)
                log.info("Song list restored from the last run (%d tracks); refreshing it in the background", snap.n)
                self._refresh_async()
                return
            log.info("Loading the song list (%s)…", "first time" if not os.path.exists(SNAPSHOT_PATH) else "it changed since the last run")
            self.reload_requested = False
            self._swap(self._build("startup"))

    def save_on_stop(self):
        """Keep the song list for a fast next start (only if it's up to date)."""
        lib = self.lib
        if lib is not None and not lib.from_snapshot and not self.reload_requested:
            save_snapshot(lib, self.settings)

    def _ensure_loaded(self):
        # called with self.lock held; warm_up() normally ran first, this is only a fallback
        if self.lib is None:
            self.reload_requested = False
            self.lib = Library(self.settings)

    # ---------- shows
    def shows_changed(self):
        self._shows_cache = (0.0, [])

    def _shows(self):
        ts, rows = self._shows_cache
        if time.time() - ts > 30:
            try:
                rows = [dict(r) for r in db.connect().execute("SELECT * FROM shows WHERE enabled=1")]
            except Exception:
                rows = []
            self._shows_cache = (time.time(), rows)
        return rows

    def show_by_id(self, sid):
        for r in self._shows():
            if r["id"] == sid:
                return r
        return None

    def show_changes(self, t0, t1):
        """Minute marks in (t0, t1] where the show on air changes: [(time, show before, show after)]."""
        out = []
        if not self.settings["shows_enabled"] or not self._shows():
            return out
        prev = self.active_show(t0)
        t = (int(t0) // 60 + 1) * 60
        while t <= t1:
            cur = self.active_show(t)
            if (cur or {}).get("id") != (prev or {}).get("id"):
                out.append((t, prev, cur))
            prev = cur
            t += 60
        return out

    def active_show(self, when=None):
        if not self.settings["shows_enabled"]:
            return None
        if isinstance(when, (int, float)):
            when = datetime.datetime.fromtimestamp(when)
        now = when or datetime.datetime.now()
        minute = now.hour * 60 + now.minute
        rows = self._shows()
        for r in rows:
            days = {int(d) for d in (r["days"] or "").split(",") if d.strip().isdigit()}
            st, en = _hm(r["start"], 0), _hm(r["end"], 0)
            if st < en:
                if now.weekday() in days and st <= minute < en:
                    return dict(r)
            elif st > en:  # crosses midnight
                if (now.weekday() in days and minute >= st) or ((now.weekday() - 1) % 7 in days and minute < en):
                    return dict(r)
        return None

    def _show_mask(self, show):
        lib = self.lib
        kind, val = show["kind"], (show["value"] or "").strip()
        if kind == "genre":
            if val in FAMILY_NAMES and val != "other":          # a whole family: "punk" = all punk sub-genres
                ok = lib.family >= 0
                return ok & (FAMILY_OF[np.where(ok, lib.family, 0)] == FAMILY_NAMES.index(val))
            g = GENRE_NAMES.index(val) if val in GENRE_NAMES else -2
            return lib.family == g
        if kind == "style":
            return np.isin(lib.artist, self._style_artists(lib, val))
        if kind == "decade":
            try:
                return lib.decade == int(val.rstrip("s"))
            except ValueError:
                return np.zeros(lib.n, bool)
        if kind == "year":
            yr = parse_years(val)
            if not yr:
                return np.zeros(lib.n, bool)
            return (lib.year >= yr[0]) & (lib.year <= yr[1])
        if kind == "artist":
            key = artist_key(val)
            return np.array([lib.artist_names[a] == key for a in lib.artist], dtype=bool)
        if kind == "folder":
            root = os.path.normcase(os.path.abspath(val)).rstrip("\\/") + os.sep
            return np.array([os.path.normcase(p).startswith(root) for p in lib.paths], dtype=bool)
        return np.zeros(lib.n, bool)

    # ---------- cooldown sets
    def _recent(self):
        s = self.settings
        conn = db.connect()
        now = time.time()
        a_cut = now - s["artist_cooldown_hours"] * 3600
        t_cut = now - s["song_cooldown_days"] * 86400
        al_cut = now - s["album_cooldown_hours"] * 3600
        artists, songs, albums = set(), set(), set()
        lib = self.lib
        for r in conn.execute("SELECT track_id, artist_key, album_key, started FROM plays WHERE started >= ?",
                              (min(a_cut, t_cut, al_cut),)):
            if r["started"] >= a_cut:
                artists.add(r["artist_key"])
            if r["started"] >= t_cut:
                i = lib.index.get(r["track_id"])
                if i is not None:
                    songs.add(int(lib.song[i]))
            if s["album_cooldown_hours"] > 0 and r["started"] >= al_cut:
                albums.add(r["album_key"])
        with self.plock:
            pending = list(self.pending)
        for tid, ak, alk, sg, _ in pending:
            artists.add(ak)
            if sg is not None:
                songs.add(sg)
            if s["album_cooldown_hours"] > 0:
                albums.add(alk)
        return artists, songs, albums

    def _mask(self, artists, songs, albums, relax=0):
        """relax 0: all rules. 1: drop album cooldown. 2: also drop artist cooldown
        (except the artist on air now). 3: also drop song cooldown."""
        lib, s = self.lib, self.settings
        m = ~lib.nonsong
        if getattr(lib, "blocked", None) is not None:
            m &= ~lib.blocked                      # banned since the last rebuild
        if s["holiday_enabled"] and not holiday_in_season(s):
            m &= ~lib.holiday
        if relax < 2 and artists:
            aidx = [i for i, a in enumerate(lib.artist_names) if a in artists]
            m &= ~np.isin(lib.artist, aidx)
        if relax < 3 and songs:
            m &= ~np.isin(lib.song, list(songs))
        if relax < 1 and albums:
            alidx = [i for i, a in enumerate(lib.album_names) if a in albums]
            m &= ~np.isin(lib.album, alidx)
        if relax >= 2 and self.history:
            m &= lib.artist != lib.artist[self.history[-1]["idx"]]
        now = time.time()
        self.skipped = {t: until for t, until in self.skipped.items() if until > now}
        if self.skipped:
            m &= ~np.isin(lib.ids, list(self.skipped))
        return m

    # ---------- scoring
    def _smoothness(self, cur, cand, parts=None):
        lib, s = self.lib, self.settings
        if cur is None or not lib.analyzed[cur]:
            return np.full(len(cand), 0.5)
        w = {"energy": s["weight_energy"], "tempo": s["weight_tempo"], "bright": s["weight_brightness"],
             "rhythm": s["weight_rhythm"], "key": s["weight_key"]}
        tot = sum(w.values()) or 1.0
        target = s["target_loudness_db"]

        def lvl(which, idx):
            raw = getattr(lib, which)[idx]
            gain = np.clip(target - lib.loudness[idx], -s["max_gain_db"] - 6, s["max_gain_db"])
            return raw + gain

        d_energy = np.abs(lvl("out_db", cur) - lvl("in_db", cand)) / 6.0
        a_bpm, b_bpm = lib.out_bpm[cur], lib.in_bpm[cand]
        if np.isnan(a_bpm):
            d_tempo = np.full(len(cand), 0.5)
        else:
            r = np.abs(np.log2(a_bpm / b_bpm))
            r = np.minimum(r, np.abs(r - 1.0))          # half / double time counts as close
            d_tempo = np.where(np.isnan(b_bpm), 0.5, r / np.log2(1.08))
        d_bright = np.abs(np.log2((lib.out_bright[cur] + 1) / (lib.in_bright[cand] + 1))) / 0.5
        d_rhythm = np.abs(np.log((lib.out_flux[cur] + 1e-3) / (lib.in_flux[cand] + 1e-3))) / 0.7
        ck = camelot(int(lib.key_pc[cur]), int(lib.key_mode[cur])) if lib.key_pc[cur] >= 0 else None
        d_key = np.empty(len(cand))
        for j, i in enumerate(cand):
            kb = camelot(int(lib.key_pc[i]), int(lib.key_mode[i])) if lib.key_pc[i] >= 0 else None
            conf = min(lib.key_conf[cur], lib.key_conf[i]) if kb and ck else 0
            d_key[j] = 0.5 + (key_distance(ck, kb) - 0.5) * conf

        def cap(v):
            return np.minimum(np.nan_to_num(v, nan=0.5), 3.0)

        dist = (w["energy"] * cap(d_energy) + w["tempo"] * cap(d_tempo) + w["bright"] * cap(d_bright)
                + w["rhythm"] * cap(d_rhythm) + w["key"] * cap(d_key)) / tot
        if parts is not None:       # for "Why this song?": how far apart each feature is (0 = same, 1 = noticeable, 3 = far)
            parts.update(energy=cap(d_energy), tempo=cap(d_tempo), brightness=cap(d_bright), rhythm=cap(d_rhythm), key=cap(d_key),
                         weights=w)
        # songs not analyzed yet still play, but a good analyzed segue is preferred
        return np.where(lib.analyzed[cand], np.exp(-dist), 0.4)

    def _drift(self, cand, show, parts=None):
        lib, s = self.lib, self.settings
        out = np.zeros(len(cand))
        if parts is None:
            parts = {}
        if not self.history:
            return out
        n = len(cand)
        p_run, p_tags, p_jump, p_era = np.zeros(n), np.zeros(n), np.zeros(n), np.zeros(n)
        parts.update(run=p_run, tags=p_tags, jump=p_jump, era=p_era)
        fams = [h["family"] for h in self.history if h["family"] >= 0]
        if fams and not (show and show["kind"] in ("genre", "artist", "style")):
            last = fams[-1]
            run = 0
            for f in reversed(fams):
                if f != last:
                    break
                run += 1
            limit = max(1, s["genre_run_limit"])
            strength = s["genre_drift_strength"]
            same = lib.family[cand] == last
            parts["run_len"], parts["last_family"] = run, last
            if run >= limit:
                p_run -= np.where(same, strength * 1.5, 0)
            else:
                p_run -= np.where(same, strength * 0.25 * run / limit, 0)
            recent = set(fams[-6:-1]) - {last}
            if recent:
                p_run -= np.where(np.isin(lib.family[cand], list(recent)), strength * 0.1, 0)
            # genre neighbours: a far jump costs more the higher "Genre jump size" is
            jump = s["genre_jump"]
            sim = self._tag_sim(lib, cand)
            tagged = None
            if sim is not None:
                p_tags += 0.12 * sim       # artists sharing detailed tags (post-punk, noise rock…) follow each other more
                parts["sim"] = sim
                tagged = np.array([bool(lib.artist_tags[a]) for a in lib.artist[cand].tolist()])
            if jump > 0:
                fc = lib.family[cand]
                known = fc >= 0
                dist = np.where(known, NEAR[last, np.where(known, fc, 0)], -1)
                parts["dist"] = dist
                # tuned on a test library: 0.3 ≈ a third of steps jump far, 0.6 ≈ one in ten, 0.75+ ≈ almost never
                far_cost = 0.17 * jump * jump + (4.0 if jump >= 0.99 else 0.0)
                if sim is not None:
                    far_cost = far_cost * (1 - sim)      # shared detailed tags make a "far" group step a close one
                    # neighbouring families, but both artists have detailed tags and share none: that's a far step too
                    p_jump -= np.where((dist == 2) & tagged & (sim < 0.05), 0.17 * jump * jump, 0)
                p_jump -= np.where(dist == 3, far_cost, 0)
                p_jump -= np.where(dist == -1, jump * 0.2, 0)     # no genre at all: a small doubt
        decs = [h["decade"] for h in self.history[-4:] if h["decade"] >= 0]
        if len(decs) >= 3 and len(set(decs)) == 1 and not (show and show["kind"] in ("decade", "year")):
            p_era -= np.where(lib.decade[cand] == decs[-1], s["era_drift_strength"] * 0.6, 0)
        return out + p_run + p_tags + p_jump + p_era

    def current_mood(self, when=None):
        s = self.settings
        if not s["moods_enabled"]:
            return None, 0.0
        now = when or datetime.datetime.now()
        minute = now.hour * 60 + now.minute
        if in_window(minute, _hm(s["night_start"], 1320), _hm(s["night_end"], 360)):
            return "calmer", -s["night_strength"]
        if in_window(minute, _hm(s["morning_start"], 360), _hm(s["morning_end"], 600)):
            return "livelier", s["morning_strength"]
        return None, 0.0

    # ---------- requests
    def check_request(self, track_id):
        """Can this track be requested right now? -> (ok, message)"""
        self.refresh()
        with self.lock:
            self._ensure_loaded()
            lib = self.lib
            i = lib.index.get(int(track_id))
            if i is None or lib.nonsong[i]:
                return False, "That song isn't available on the station."
            artists, songs, albums = self._recent()
            if int(lib.song[i]) in songs:
                return False, "That song played recently. Try again in a few days."
            if lib.artist_names[lib.artist[i]] in artists:
                return True, "Got it! This artist played recently, so it'll play once the %g-hour artist break is over." % self.settings["artist_cooldown_hours"]
            return True, "Got it! Your request is in the line-up."

    def _next_request(self, mask):
        conn = db.connect()
        for r in conn.execute("SELECT id, track_id FROM requests WHERE status='approved' ORDER BY ts").fetchall():
            i = self.lib.index.get(r["track_id"])
            if i is None:
                conn.execute("UPDATE requests SET status='skipped', note='no longer available' WHERE id=?", (r["id"],))
                conn.commit()
                continue
            if mask[i]:
                # in the line-up now; it becomes 'played' only when it actually goes on air
                conn.execute("UPDATE requests SET status='lined_up' WHERE id=?", (r["id"],))
                conn.commit()
                return i, r["id"]
        return None, None

    # ---------- public
    def _sound_alike(self, cur, cand):
        """Plex's sound fingerprints: + for candidates that sound like the current song overall, - for ones that
        sound nothing like it. 0 when either has no fingerprint."""
        lib, w = self.lib, self.settings["sonic_weight"]
        vecs = getattr(lib, "sonic", None)
        if vecs is None or cur is None or w <= 0 or not lib.has_sonic[cur]:
            return 0
        sims = vecs[cand].astype(np.float32) @ vecs[cur].astype(np.float32)
        # in a typical library two random songs score about 0.55 and songs from one album about 0.9
        s = np.clip((sims - 0.55) / 0.35, -1.5, 1.0)
        return 0.3 * w * np.where(lib.has_sonic[cand], s, 0.0)

    def _tag_sim(self, lib, cand):
        """0..1 per candidate: how much its artist's detailed tags overlap the last song's artist's (rare tags count more)."""
        tags = getattr(lib, "artist_tags", None)
        if not tags or not self.history:
            return None
        last_artist = int(lib.artist[self.history[-1]["idx"]])
        a_tags = tags[last_artist]
        sim_set = lib.artist_similar[last_artist] if getattr(lib, "artist_similar", None) else frozenset()
        if not a_tags and not sim_set:
            return None
        idf = lib.tag_idf
        cache, out = {}, np.zeros(len(cand))
        for j, a in enumerate(lib.artist[cand].tolist()):
            v = cache.get(a)
            if v is None:
                b = tags[a]
                if b and a_tags:
                    inter = sum(idf.get(x, 0) for x in a_tags & b)
                    union = sum(idf.get(x, 0) for x in a_tags | b)
                    v = inter / union if union else 0.0
                else:
                    v = 0.0
                if a in sim_set:
                    v = max(v, 0.6)        # Plex lists them as similar artists
                cache[a] = v
            out[j] = v
        return out

    def _style_artists(self, lib, val):
        """Artist numbers whose detailed tags include any of the comma-separated styles in `val`."""
        want = set()
        for part in val.split(","):
            want |= {k for k, _ in tag_items(part, keep_slash=True)} if "/" in part else tag_tokens(part)
        tags = getattr(lib, "artist_tags", None) or []
        return np.array([a for a, t in enumerate(tags) if t & want], dtype=np.int64)

    def styles(self, limit=3000):
        """Detailed tags in the library: [{tag, artists, songs}], most artists first."""
        lib = self.lib
        if lib is None or not getattr(lib, "artist_tags", None):
            return []
        songs = np.bincount(lib.artist[~lib.nonsong], minlength=len(lib.artist_names))
        count = {}
        for a, t in enumerate(lib.artist_tags):
            for x in t:
                c = count.setdefault(x, [0, 0])
                c[0] += 1
                c[1] += int(songs[a])
        out = [{"tag": lib.tag_labels.get(k, k), "artists": v[0], "songs": v[1]} for k, v in count.items()]
        out.sort(key=lambda d: -d["artists"])
        return out[:limit]

    def show_size(self, kind, value):
        """How much music a show would have to play from: (artists, songs)."""
        lib = self.lib
        if lib is None:
            return None
        m = self._show_mask({"kind": kind, "value": value}) & ~lib.nonsong
        if getattr(lib, "blocked", None) is not None:
            m &= ~lib.blocked
        return int(len(np.unique(lib.artist[m]))), int(m.sum())

    def search_ids(self, text, limit=1000):
        """Track ids whose artist, title or album contains `text` (searched in memory). None = no list yet."""
        lib = self.lib
        if lib is None or not hasattr(lib, "search_text"):
            return None
        t = text.strip().lower()
        out = []
        for i, line in enumerate(lib.search_text):
            if t in line:
                out.append(int(lib.ids[i]))
                if len(out) >= limit:
                    break
        return out

    def pick(self, current_id=None, allow_pair=True, at=None, fit=None):
        """Return track id of the next song, or None if the library is empty.
        at = when the song will start (epoch seconds; default now): the show and time-of-day mood then apply.
        fit = seconds left until a show starts or ends: songs whose length lands it on time are preferred."""
        self.refresh()
        with self.lock:
            self.last_request_id = None
            self.last_show = self.active_show(at)
            self._ensure_loaded()
            lib, s = self.lib, self.settings
            if lib.n == 0:
                return None
            # 1. connected track: always follows its partner
            if allow_pair and s["keep_connected"] and current_id in lib.next_of:
                nxt = lib.next_of[current_id]
                if nxt in lib.index and self.skipped.get(nxt, 0) < time.time():
                    self.last_reason = "connected track"
                    self.last_detail = {"kind": "connected"}
                    return self._commit(lib.index[nxt])
            # 2. admin queue
            while self.queue:
                tid = self.queue.pop(0)
                if tid in lib.index:
                    self.last_reason = "queued by admin"
                    self.last_detail = {"kind": "queued"}
                    return self._commit(lib.index[tid])
            artists, songs, albums = self._recent()
            # 3. listener requests (still obey cooldowns)
            if s["requests_enabled"]:
                i, rid = self._next_request(self._mask(artists, songs, albums, 0))
                if i is not None:
                    self.last_reason = "listener request"
                    self.last_detail = {"kind": "request"}
                    self.last_request_id = rid
                    return self._commit(i)
            # 4. normal pick
            cur = lib.index.get(current_id) if current_id is not None else None
            m = None
            for relax in (0, 1, 2, 3):
                m = self._mask(artists, songs, albums, relax)
                if m.any():
                    break
                log.warning("Not enough eligible songs; relaxing rules (level %d)", relax + 1)
            if not m.any():
                m = ~lib.nonsong if (~lib.nonsong).any() else np.ones(lib.n, dtype=bool)
            reason = []
            show = self.last_show
            if show:
                sm = m & self._show_mask(show)
                if sm.any() and self.rng.random() < (show["share"] if show["share"] is not None else 0.8):
                    m = sm
                    reason.append("show: %s" % show["name"])
            in_season = s["holiday_enabled"] and holiday_in_season(s)
            hits = m & ((lib.pop >= s["hit_threshold"]) | ~lib.pop_known | lib.is_new)
            deep = m & ~hits
            want_hits = self.rng.random() < s["hits_ratio"]
            pool = hits if (want_hits and hits.any()) or not deep.any() else deep
            live = getattr(lib, "live", None)
            if live is not None and s["live_share"] <= 0 and not (show and show["kind"] in ("folder", "artist")):
                pool2 = pool & ~live                    # "never": live songs are left out (unless nothing else fits)
                if pool2.any():
                    pool = pool2
            idx = np.nonzero(pool)[0]
            w = lib.base_weight[idx].copy()
            if live is not None and 0 < s["live_share"] < 1:
                w *= np.where(live[idx], s["live_share"], 1.0)
            if in_season and s["holiday_boost"] > 1:
                w *= np.where(lib.holiday[idx], s["holiday_boost"], 1.0)
            k = min(len(idx), s["candidates_considered"])
            if k < len(idx):
                np_rng = np.random.default_rng(self.rng.getrandbits(32))
                cand = np_rng.choice(idx, size=k, replace=False, p=w / w.sum())
            else:
                cand = idx
            # make sure songs by Plex's similar artists are among the candidates (they're often a natural next step)
            sims = getattr(lib, "artist_similar", None)
            if sims and cur is not None and k < len(idx) and sims[int(lib.artist[cur])]:
                extra = idx[np.isin(lib.artist[idx], list(sims[int(lib.artist[cur])]))]
                if len(extra):
                    np_rng = np.random.default_rng(self.rng.getrandbits(32))
                    extra = np_rng.choice(extra, size=min(40, len(extra)), replace=False)
                    cand = np.unique(np.concatenate([cand, extra]))
            mood, mstrength = self.current_mood(datetime.datetime.fromtimestamp(at) if at else None)
            sparts, dparts = {}, {}
            nc = len(cand)
            comp = {
                "join": s["smoothness_importance"] * self._smoothness(cur, cand, sparts),
                "drift": self._drift(cand, show, dparts),
                "pop": 0.15 * lib.pop[cand],
                "mood": (0.25 * mstrength * lib.energy[cand]) if mood else np.zeros(nc),
                "dup": -(0.4 * lib.dup_copy[cand]) if s["prefer_original_versions"] else np.zeros(nc),
                "sound": np.broadcast_to(np.asarray(self._sound_alike(cur, cand), dtype=float), (nc,)),
                "chance": np.array([self.rng.random() for _ in range(nc)]) * s["randomness"],
                "fit": self._fit_score(cand, fit),
            }
            score = sum(comp.values())
            ranked = np.argsort(-score)
            order = ranked[: max(1, s["pick_from_top"])]
            weights = [1.0 / (r + 1) for r in range(len(order))]
            pick_pos = int(order[self.rng.choices(range(len(order)), weights=weights)[0]])
            chosen = int(cand[pick_pos])
            # never start in the middle of connected tracks
            if s["keep_connected"]:
                start = pairs.chain_start(int(lib.ids[chosen]), lib.prev_of)
                if start in lib.index and start != int(lib.ids[chosen]):
                    chosen = lib.index[start]
                    reason.append("start of connected tracks")
            if pool is deep:
                reason.insert(0, "deep cut")
            elif lib.pop_known[chosen] and lib.pop[chosen] >= s["hit_threshold"]:
                reason.insert(0, "hit")
            else:
                reason.insert(0, "popularity unknown")
            if lib.is_new[chosen]:
                reason.append("new release")
            if mood:
                reason.append(mood + " hours")
            self.last_reason = ", ".join(reason)
            try:
                self.last_detail = self._explain(cur, cand, pick_pos, chosen, comp, sparts, dparts, ranked,
                                                 show=reason and any(r.startswith("show:") for r in reason) and show,
                                                 pool="deep" if pool is deep else "hits", mood=mood,
                                                 in_season=in_season, connected_start="start of connected tracks" in reason)
            except Exception:
                log.exception("Couldn't explain this pick")
                self.last_detail = None
            return self._commit(chosen)

    def _fit_score(self, cand, fit):
        """Backtiming: with a show starting or ending soon, prefer a song that ends right on that minute
        (or leaves room for at least one more song). Songs are never cut, so landing late beats a bad gap."""
        n = len(cand)
        if fit is None or fit <= 0 or fit > 15 * 60:
            return np.zeros(n)
        d = self.lib.length[cand].astype(float)
        d = np.where(d > 0, d, 210.0)
        out = np.zeros(n)
        lands = (d >= fit) & (d <= fit + 55)                 # ends within the minute the show starts
        room = d <= fit - 150                                # leaves room for another song
        awkward = (d < fit) & ~room                          # leaves a gap too short for a song
        over = d > fit + 55
        out += np.where(lands, 0.6, 0)
        out -= np.where(awkward, 0.5, 0)
        out -= np.where(over, 0.6 * np.minimum(1.0, (d - fit - 55) / 120), 0)
        if fit <= 150:            # only one more song fits: landing on time matters most
            out *= 1.5
        return out

    def _explain(self, cur, cand, pos, chosen, comp, sparts, dparts, ranked, show, pool, mood, in_season, connected_start):
        """What got this song picked, in plain words: each part of the score compared with the other candidates."""
        lib, s = self.lib, self.settings
        med = lambda a: float(np.median(a)) if len(a) else 0.0
        factors = []

        def add(key, label, arr, note):
            arr = np.asarray(arr, dtype=float)
            if not len(arr) or (np.ptp(arr) < 1e-9 and key != "join"):
                return                      # the same for every candidate: it made no difference
            factors.append({"key": key, "label": label, "value": round(float(arr[pos]) - med(arr), 4), "note": note})

        # join with the previous song
        if cur is None:
            jnote = "no previous song to join to (the first song after a restart)"
        elif not lib.analyzed[cur]:
            jnote = "the previous song hasn't been analysed yet, so the join couldn't be judged"
        elif not lib.analyzed[chosen]:
            jnote = "this song hasn't been analysed yet, so the join couldn't be judged"
        else:
            word = lambda d: "close" if d < 0.5 else ("a little apart" if d < 1.2 else "far apart")
            names = {"energy": "loudness at the join", "tempo": "tempo", "brightness": "brightness", "rhythm": "rhythm", "key": "key"}
            bits = []
            for k in ("energy", "tempo", "key", "brightness", "rhythm"):
                if k in sparts and sparts["weights"].get("bright" if k == "brightness" else k, 1) > 0:
                    bits.append("%s: %s" % (names[k], word(float(sparts[k][pos]))))
            jnote = ", ".join(bits)
        add("join", "Join with the previous song", comp["join"], jnote)

        # genre and style
        dist = dparts.get("dist")
        fam_now = int(lib.family[chosen])
        fname = GENRE_NAMES[fam_now] if 0 <= fam_now < len(GENRE_NAMES) else "no genre"
        last = dparts.get("last_family")
        lname = GENRE_NAMES[last] if last is not None and 0 <= last < len(GENRE_NAMES) else None
        if dist is not None:
            d = int(dist[pos])
            same_fam = lname and PARENT.get(lname) == PARENT.get(fname)
            jn = {0: "same genre (%s)" % fname,
                  1: ("%s → %s (same family)" if same_fam else "%s → %s (closely related)") % (lname, fname),
                  2: "neighbouring genre families: %s → %s" % (lname, fname),
                  3: "a far genre jump: %s → %s" % (lname, fname), -1: "this song has no genre"}.get(d, fname)
            add("jump", "Genre step", dparts["jump"], jn)
        sim = dparts.get("sim")
        if sim is not None and self.history:
            a_prev = int(lib.artist[self.history[-1]["idx"]]) if self.history else -1
            a_now = int(lib.artist[chosen])
            shared = sorted(lib.artist_tags[a_prev] & lib.artist_tags[a_now], key=lambda t: -lib.tag_idf.get(t, 0))[:4]
            similar = a_now in (lib.artist_similar[a_prev] if getattr(lib, "artist_similar", None) else ())
            if a_now == a_prev:
                tn = "same artist"
            elif shared:
                tn = "shared styles: " + ", ".join(lib.tag_labels.get(t, str(t)) for t in shared)
            else:
                tn = "no styles in common"
            if similar:
                tn = "Plex lists them as similar artists" + ("; " + tn if shared else "")
            add("tags", "Style match", dparts["tags"], tn)
        if "run" in dparts:
            rl = dparts.get("run_len", 0)
            same = last is not None and fam_now == last
            rn = ("another %s song after %d in a row" % (fname, rl)) if same else ("a change of genre after %d %s song%s" % (rl, lname, "" if rl == 1 else "s") if lname else "a change of genre")
            add("run", "Keeping genres moving", dparts["run"], rn)
        if "era" in dparts and np.any(dparts["era"]):
            add("era", "Keeping decades moving", dparts["era"],
                "the last few songs were all from the same decade; this one is %s" % (
                    "from that decade too" if dparts["era"][pos] < 0 else "from another"))
        # sound
        snd = comp["sound"]
        if np.any(snd):
            if not lib.has_sonic[chosen]:
                sn = "this song has no Plex fingerprint"
            else:
                v = float(snd[pos]) / (0.3 * max(s["sonic_weight"], 1e-6))
                sn = ("sounds very alike" if v > 0.6 else "sounds fairly alike" if v > 0.2 else
                      "sounds a bit different" if v > -0.3 else "sounds quite different")
            add("sound", "Sound match (Plex fingerprints)", snd, sn)
        pv = float(lib.pop[chosen])
        add("pop", "Popularity", comp["pop"], ("popularity %d/100" % round(pv * 100)) if lib.pop_known[chosen] else "popularity unknown")
        if mood:
            add("mood", "%s hours" % mood.capitalize(), comp["mood"], "energy %s" % ("high" if lib.energy[chosen] > 0.6 else "low" if lib.energy[chosen] < 0.4 else "medium"))
        if np.any(comp["dup"]):
            add("dup", "Original versions first", comp["dup"], "a copy on a compilation" if comp["dup"][pos] < 0 else "the original release")
        if np.any(comp["fit"]):
            ln = float(lib.length[chosen]) or 210.0
            add("fit", "Fitting the schedule", comp["fit"],
                "%d:%02d long; a show starts or ends soon and the station plans songs to land on that minute" % (ln // 60, ln % 60))
        add("chance", "Chance", comp["chance"], "a bit of randomness so the station doesn't always do the same thing")

        # things that changed how often it came up at all (before scoring)
        extras = []
        if show:
            extras.append("Picked for the show \u201c%s\u201d" % show["name"])
        extras.append("Drawn from the deep cuts this time" if pool == "deep" else "Drawn from the hits this time")
        bw = float(lib.base_weight[chosen])
        if abs(bw - 1) > 0.01:
            src = [x for x, on in (("new release", bool(lib.is_new[chosen]) and s["new_boost"] > 0),) if on]
            extras.append("Comes up %s× as often as usual (%s)" % (("%.1f" % bw).rstrip("0").rstrip("."),
                          ", ".join(src + ["boosts or likes"]) if bw < 1 or not src or bw > 1 + 2 * s["new_boost"] + 0.01 else src[0]))
        if getattr(lib, "live", None) is not None and lib.live[chosen]:
            extras.append("From a live album: comes up %d%% as often as studio songs" % round(s["live_share"] * 100))
        if in_season and lib.holiday[chosen]:
            extras.append("Holiday song, in season")
        if connected_start:
            extras.append("Moved to the first of its connected tracks")

        # one plain sentence
        pos_f = sorted([f for f in factors if f["value"] > 0.005 and f["key"] != "chance"], key=lambda f: -f["value"])
        neg_f = sorted([f for f in factors if f["value"] < -0.02 and f["key"] != "chance"], key=lambda f: f["value"])
        lab = {"join": "a smooth join", "jump": "a good genre step", "tags": "a close style match", "run": "a change of genre",
               "era": "a change of decade", "sound": "a similar sound", "pop": "popularity", "mood": "the time-of-day mood",
               "dup": "being the original version", "fit": "fitting the show schedule"}
        hurt = {"join": "a rough join", "jump": "the genre step", "tags": "few shared styles", "run": "too many of the same genre",
                "era": "the same decade again", "sound": "a different sound", "pop": "low popularity", "mood": "the mood",
                "dup": "being a compilation copy", "fit": "its length (a show starts or ends soon)"}
        if pos_f:
            summary = "Picked mainly for " + " and ".join(lab[f["key"]] for f in pos_f[:2])
        else:
            summary = "No single strong reason: it was the best balance of everything"
        if neg_f:
            summary += "; held back a little by " + hurt[neg_f[0]["key"]]
        summary += "."
        rank = int(np.nonzero(ranked == pos)[0][0]) + 1
        runners = [int(lib.ids[int(cand[int(j)])]) for j in ranked[:4] if int(j) != pos][:3]
        return {"kind": "pick", "summary": summary, "factors": factors, "extras": extras,
                "considered": int(len(cand)), "rank": rank, "runners": runners}

    def _commit(self, idx):
        lib = self.lib
        tid = int(lib.ids[idx])
        self.history.append({"id": tid, "idx": idx, "family": int(lib.family[idx]), "decade": int(lib.decade[idx])})
        self.history = self.history[-30:]
        with self.plock:
            self.pending.append((tid, lib.artist_names[lib.artist[idx]], lib.album_names[lib.album[idx]],
                                 int(lib.song[idx]), time.time()))
        return tid

    def release(self, rows):
        """Give back picks that were planned but won't play (line-up re-planned)."""
        rows = [r for r in rows if r and r.get("id") is not None]
        if not rows:
            return
        ids = {r["id"] for r in rows}
        with self.plock:
            self.pending = [p for p in self.pending if p[0] not in ids]
        with self.lock:
            self.history = [h for h in self.history if h["id"] not in ids]
            for r in reversed(rows):
                if r.get("queued"):
                    self.queue.insert(0, r["id"])
        reqs = [r["request_id"] for r in rows if r.get("request_id")]
        if reqs:
            conn = db.connect()
            conn.executemany("UPDATE requests SET status='approved' WHERE id=? AND status='lined_up'", [(q,) for q in reqs])
            conn.commit()

    def avoid(self, track_id, minutes=120):
        """Don't pick this track again for a while (it was skipped from the line-up)."""
        with self.lock:
            self.skipped[int(track_id)] = time.time() + minutes * 60

    def mark_started(self, track_id):
        with self.plock:
            self.pending = [p for p in self.pending if p[0] != track_id and time.time() - p[4] < 3600]

    def enqueue(self, track_id):
        with self.lock:
            self.queue.append(int(track_id))

    def is_new(self, track_id):
        lib = self.lib
        i = lib.index.get(track_id) if lib else None
        return bool(lib.is_new[i]) if i is not None else False
