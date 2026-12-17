"""SQLite database: one file in data/station.db."""
import logging
import os
import queue
import sqlite3
import threading
import time

from config import DB_PATH

ANALYSIS_COLUMNS = [
    # name, sql type
    ("cue_in", "REAL"), ("cue_out", "REAL"), ("loudness", "REAL"), ("gain_db", "REAL"),
    ("key_pc", "INTEGER"), ("key_mode", "INTEGER"), ("key_conf", "REAL"), ("bpm", "REAL"),
    ("in_db", "REAL"), ("in_bpm", "REAL"), ("in_bright", "REAL"), ("in_flux", "REAL"),
    ("out_db", "REAL"), ("out_bpm", "REAL"), ("out_bright", "REAL"), ("out_flux", "REAL"),
    ("start_type", "TEXT"), ("end_type", "TEXT"), ("fade_len", "REAL"),
    ("head_db", "REAL"), ("tail_db", "REAL"), ("lead_silence", "REAL"), ("trail_silence", "REAL"),
]

# Columns added after the first release: (table, column, type, tags must be re-read to fill it).
# Added automatically to older databases.
EXTRA_COLUMNS = [
    ("tracks", "track_no", "INTEGER", True), ("tracks", "disc_no", "INTEGER", True), ("tracks", "song_key", "TEXT", True),
    ("tracks", "is_compilation", "INTEGER DEFAULT 0", True), ("tracks", "album_mbid", "TEXT", True),
    ("artists", "boost", "REAL DEFAULT 1", False),
    ("tracks", "credit_key", "TEXT", False),       # filled by the scanner's collaboration pass, no re-read needed
    ("pairs", "score", "REAL", False),
    ("requests", "played_ts", "REAL", False),
    ("artists", "genre_override", "TEXT", False),     # a genre group you chose for this artist
    ("shows", "open_clip", "TEXT", False),            # file in the show clip folder played as the show begins
    ("shows", "close_clip", "TEXT", False),           # ... and as it ends
    ("artists", "dz_top", "TEXT", False),             # Deezer top songs (JSON list, most popular first)
    ("artists", "lb_top", "TEXT", False),             # ListenBrainz top songs
    ("artists", "dz_checked", "REAL", False),         # when the Deezer lane last looked this artist up
    ("artists", "id_source", "TEXT", False),          # 'import' = MusicBrainz ID imported from another app's database
    ("artists", "lb_tags_checked", "REAL", False),    # when genre tags were last fetched (in batches) from ListenBrainz
    ("artists", "plex_styles", "TEXT", False),        # Plex genres + styles for the artist and its albums ('; '-separated)
    ("artists", "plex_similar", "TEXT", False),       # Plex's similar artists (artist keys, '|'-separated)
    ("tracks", "plex_count", "INTEGER", False),       # Plex's play/listener count for the track (popularity)
    ("pairs", "ts", "REAL", False),
]

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    mtime REAL, size INTEGER,
    artist TEXT, artist_key TEXT, albumartist TEXT, album TEXT, album_key TEXT,
    title TEXT, title_key TEXT, year INTEGER, genre TEXT, genre_family TEXT,
    artist_mbid TEXT, duration REAL,
    missing INTEGER DEFAULT 0,
    analyzed INTEGER DEFAULT 0,
    popularity REAL,
    banned INTEGER DEFAULT 0,
    %s
);
CREATE INDEX IF NOT EXISTS ix_tracks_artist ON tracks(artist_key);
CREATE INDEX IF NOT EXISTS ix_tracks_analyzed ON tracks(analyzed);
CREATE TABLE IF NOT EXISTS artists (
    artist_key TEXT PRIMARY KEY,
    name TEXT,
    mbid TEXT,
    deezer_id INTEGER,
    mb_tags TEXT,
    genre_family TEXT,
    pop_checked REAL,
    pop_has_data INTEGER DEFAULT 0,
    banned INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS plays (
    id INTEGER PRIMARY KEY,
    track_id INTEGER,
    artist_key TEXT,
    album_key TEXT,
    started REAL
);
CREATE INDEX IF NOT EXISTS ix_plays_started ON plays(started);
CREATE TABLE IF NOT EXISTS album_boosts (album_key TEXT PRIMARY KEY, label TEXT, boost REAL);
CREATE TABLE IF NOT EXISTS pairs (
    first_id INTEGER, second_id INTEGER, source TEXT, enabled INTEGER DEFAULT 1,
    PRIMARY KEY (first_id, second_id)
);
CREATE TABLE IF NOT EXISTS likes (track_id INTEGER, client TEXT, ts REAL, PRIMARY KEY (track_id, client));
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY, track_id INTEGER, client TEXT, name TEXT, ts REAL, status TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS off_hours (
    id INTEGER PRIMARY KEY, days TEXT, start TEXT, end TEXT, enabled INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS shows (
    id INTEGER PRIMARY KEY, name TEXT, days TEXT, start TEXT, end TEXT, kind TEXT, value TEXT,
    share REAL DEFAULT 0.8, enabled INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS listener_log (ts REAL, listeners INTEGER);
-- listener counts (a fresh table from 1.0.3 on: older versions over-counted dead connections)
CREATE TABLE IF NOT EXISTS listener_counts (ts REAL, listeners INTEGER);
CREATE TABLE IF NOT EXISTS album_bans (album_key TEXT PRIMARY KEY, label TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS album_genres (album_key TEXT PRIMARY KEY, family TEXT, label TEXT);
CREATE TABLE IF NOT EXISTS album_plex (album_key TEXT PRIMARY KEY, styles TEXT, types TEXT);
CREATE TABLE IF NOT EXISTS album_live_ok (album_key TEXT PRIMARY KEY, label TEXT);
-- every candidate the connected-track finder has listened to (so it isn't checked again)
CREATE TABLE IF NOT EXISTS pair_checks (first_id INTEGER, second_id INTEGER, ok INTEGER, score REAL, ts REAL,
                                        PRIMARY KEY (first_id, second_id));
""" % ",\n    ".join("%s %s" % c for c in ANALYSIS_COLUMNS)

_local = threading.local()
log = logging.getLogger("db")


def connect():
    """One connection per thread."""
    conn = getattr(_local, "conn", None)
    if conn is None:
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        _local.conn = conn
    return conn


def _columns(conn, table):
    return {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}


def init():
    """Create or upgrade the database. Only quick changes happen here (the station goes on air
    right after); slower one-time work is done by the scanner in the background."""
    log.info("Opening the database")
    conn = connect()
    conn.executescript(SCHEMA_SQL)
    have = _columns(conn, "tracks")
    reanalyze = False
    for name, typ in ANALYSIS_COLUMNS:
        if name not in have:
            conn.execute("ALTER TABLE tracks ADD COLUMN %s %s" % (name, typ))
            reanalyze = True
    reread = False
    for table, name, typ, needs_tags in EXTRA_COLUMNS:
        if name not in _columns(conn, table):
            conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, typ))
            reread = reread or needs_tags
    if reread:
        # tags are read again on the next scan (analysis is kept: the audio hasn't changed)
        conn.execute("UPDATE tracks SET size=-1")
    if reanalyze:
        conn.execute("UPDATE tracks SET analyzed=0 WHERE analyzed=1")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_tracks_song ON tracks(song_key)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_tracks_album ON tracks(album_key)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_tracks_credit ON tracks(credit_key)")
    if reread:
        log.info("Database upgraded: tags will be re-read in the background (analysis is kept)")
    if reanalyze:
        log.info("Database upgraded: songs will be analyzed again in the background")
    # 1.0.8: popularity runs in two lanes. Artists already looked up count as done for the Deezer lane too.
    if not get_meta(conn, "pop_lanes"):
        conn.execute("UPDATE artists SET dz_checked = pop_checked WHERE pop_checked IS NOT NULL AND dz_checked IS NULL")
        set_meta(conn, "pop_lanes", "1")
    if not get_meta(conn, "first_scan_done") and conn.execute("SELECT 1 FROM tracks LIMIT 1").fetchone():
        set_meta(conn, "first_scan_done", "1")      # an existing library: its first scan happened long ago
    # a request that was in the line-up when the station stopped goes back to waiting for its turn
    conn.execute("UPDATE requests SET status='approved' WHERE status='lined_up'")
    # 1.0.5: automatically detected connected tracks were far too eager. Clear them out; pairs you
    # turned off stay off (so they're never suggested again), pairs you made yourself are kept.
    if not get_meta(conn, "pairs_v2"):
        n = conn.execute("SELECT COUNT(*) FROM pairs WHERE source='auto' AND enabled=1").fetchone()[0]
        conn.execute("DELETE FROM pairs WHERE source='auto' AND enabled=1")
        conn.execute("UPDATE pairs SET source='rejected' WHERE source='auto'")
        set_meta(conn, "pairs_v2", "1")
        if n:
            log.info("Connected tracks: cleared %d automatically detected pairs (pairs you made yourself are kept)", n)
    conn.commit()


def upgrade_genres_v2():
    """1.0.9: genre tags are now read one tag at a time (most-voted first), and more tags are known.
    1.0.22: sub-genres (hardcore, post-punk/goth, noise rock…).
    Re-sort every stored genre once. Runs in the background, in small steps."""
    conn = connect()
    if get_meta(conn, "genre_map_v3"):
        return
    from textutil import genre_family
    log.info("Updating genre groups for the new genre map (one-time, in the background)…")
    arts = conn.execute("SELECT artist_key, mb_tags, plex_styles FROM artists "
                        "WHERE COALESCE(mb_tags,'') != '' OR COALESCE(plex_styles,'') != ''").fetchall()
    fam = {r["artist_key"]: genre_family(r["mb_tags"] or r["plex_styles"]) for r in arts}
    fam = {k: ("" if v == "other" else v) for k, v in fam.items()}
    items = list(fam.items())
    for i in range(0, len(items), 2000):
        part = items[i:i + 2000]
        write(lambda c, part=part: c.executemany("UPDATE artists SET genre_family=? WHERE artist_key=?",
                                                  [(v, k) for k, v in part]))
    last = 0
    while True:
        rows = conn.execute("SELECT id, genre, artist_key FROM tracks WHERE id > ? ORDER BY id LIMIT 5000", (last,)).fetchall()
        if not rows:
            break
        last = rows[-1]["id"]
        upd = []
        for r in rows:
            g = genre_family(r["genre"] or "")
            if not g or g == "other":
                g = fam.get(r["artist_key"], "") or (g or "")
            upd.append((g, r["id"]))
        write(lambda c, upd=upd: c.executemany("UPDATE tracks SET genre_family=? WHERE id=?", upd))
    write(lambda c: set_meta(c, "genre_map_v3", "1"))
    log.info("Genre groups updated")


def get_meta(conn, k):
    r = conn.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r[0] if r else None


def set_meta(conn, k, v):
    conn.execute("INSERT INTO meta (k, v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


def _busy(e):
    m = str(e).lower()
    return "locked" in m or "busy" in m


_last_dump = 0.0


def write(fn, tries=8):
    """Run fn(conn) as ONE short transaction and commit, retrying if the database is busy.
    Every change goes through quick bursts like this, so nothing holds the database for long."""
    global _last_dump
    conn = connect()
    for i in range(tries):
        try:
            t0 = time.time()
            result = fn(conn)
            conn.commit()
            held = time.time() - t0
            if held > 10:
                # nothing should hold the database this long: say who did, so it can be fixed
                log.warning("SLOW DATABASE WRITE: %s held the database for %.0f s (%s)",
                            threading.current_thread().name, held, getattr(fn, "__qualname__", "?"))
            return result
        except sqlite3.OperationalError as e:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            if not _busy(e) or i == tries - 1:
                raise
            if i == 1 and time.time() - _last_dump > 600:
                _last_dump = time.time()
                # waited a minute already: show what every part of the station is doing (who holds the database)
                try:
                    import watchdog
                    watchdog.report("%s has waited over a minute for the database" % threading.current_thread().name)
                except Exception:
                    pass
            time.sleep(min(5.0, 0.5 * (i + 1)))


class BackgroundWriter:
    """Saves things for threads that must never wait on the database (the audio engine)."""

    def __init__(self):
        self.q = queue.Queue()
        threading.Thread(target=self._run, name="db-writer", daemon=True).start()

    def submit(self, fn, what="change"):
        self.q.put((fn, what))

    def _run(self):
        while True:
            fn, what = self.q.get()
            for attempt in range(20):
                try:
                    write(fn)
                    break
                except sqlite3.OperationalError as e:
                    if not _busy(e):
                        log.exception("Could not save %s", what)
                        break
                    time.sleep(3)
                except Exception:
                    log.exception("Could not save %s", what)
                    break


WRITER = None


def writer():
    global WRITER
    if WRITER is None:
        WRITER = BackgroundWriter()
    return WRITER
