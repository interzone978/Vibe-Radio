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
    ("artists", "dz_top", "TEXT", False),             # Deezer top songs (JSON list, most popular first)
    ("artists", "lb_top", "TEXT", False),             # ListenBrainz top songs
    ("artists", "dz_checked", "REAL", False),         # when the Deezer lane last looked this artist up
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


def get_meta(conn, k):
    r = conn.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r[0] if r else None


def set_meta(conn, k, v):
    conn.execute("INSERT INTO meta (k, v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


def _busy(e):
    m = str(e).lower()
    return "locked" in m or "busy" in m


def write(fn, tries=8):
    """Run fn(conn) as ONE short transaction and commit, retrying if the database is busy.
    Every change goes through quick bursts like this, so nothing holds the database for long."""
    conn = connect()
    for i in range(tries):
        try:
            result = fn(conn)
            conn.commit()
            return result
        except sqlite3.OperationalError as e:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            if not _busy(e) or i == tries - 1:
                raise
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
