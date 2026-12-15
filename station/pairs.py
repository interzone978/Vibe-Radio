"""Connected tracks: songs that run straight into the next track on the album.

Pairs in the `pairs` table:
  source 'manual'    made (or turned off) by you; enabled 1 = connected, 0 = not
  source 'suggested' found by the finder, waiting for you (never used until approved)
  source 'rejected'  you said no (or an old automatic pair you had turned off): never suggested again
Only enabled=1 pairs are ever played together.

The finder works in two steps:
  1. a quick filter on the stored analysis: consecutive tracks on the same disc, no silence at
     the join, the first track still at full volume at its very end, the second at full volume
     from its first moment;
  2. it then listens to the join itself (the last 2 s of one file, the first 2 s of the next) and
     only suggests the pair if the sound carries straight across: no dip, no jump in level, and
     no bigger change in sound than happens inside either track around the join.
"""
import logging
import re
import subprocess
import time

import numpy as np

import db
from config import ffmpeg_path

log = logging.getLogger("pairs")

SR = 22050
CREATE_NO_WINDOW = 0x08000000 if __import__("os").name == "nt" else 0
_LIVE = re.compile(r"\b(live|concert|unplugged|in concert|bootleg)\b", re.I)

CANDIDATE_SQL = """
SELECT a.id AS first_id, b.id AS second_id, a.path AS a_path, b.path AS b_path, a.album AS album,
       COALESCE((SELECT types FROM album_plex ap WHERE ap.album_key = a.album_key), '') AS album_types,
       a.loudness AS a_loud, b.loudness AS b_loud
FROM tracks a JOIN tracks b
  ON a.album_key = b.album_key AND COALESCE(a.disc_no, 1) = COALESCE(b.disc_no, 1) AND b.track_no = a.track_no + 1
LEFT JOIN pairs p ON p.first_id = a.id AND p.second_id = b.id
LEFT JOIN pair_checks pc ON pc.first_id = a.id AND pc.second_id = b.id
WHERE a.analyzed = 1 AND b.analyzed = 1 AND a.missing = 0 AND b.missing = 0
  AND COALESCE(a.is_compilation, 0) = 0
  AND a.trail_silence <= 0.05 AND b.lead_silence <= 0.05
  AND a.tail_db > a.loudness - 8 AND b.head_db > b.loudness - 10
  AND ABS(a.tail_db - b.head_db) <= 8
  AND a.end_type = 'cold'
  AND p.first_id IS NULL AND pc.first_id IS NULL
ORDER BY a.album_key, a.track_no
"""


# ------------------------------------------------------------------ listening to the join
def _decode(path, seconds, from_end):
    pos = ["-sseof", "-%g" % seconds] if from_end else []
    cmd = [ffmpeg_path(), "-nostdin", "-hide_banner", "-loglevel", "error"] + pos + [
        "-i", path, "-map", "0:a:0", "-t", "%g" % seconds, "-ac", "1", "-ar", str(SR), "-f", "f32le", "pipe:1"]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, creationflags=CREATE_NO_WINDOW)
    return np.frombuffer(p.stdout, dtype=np.float32).astype(np.float64)


_FR = 1024                                                   # ~46 ms frames
_EDGES = np.geomspace(60, 10000, 25)


def _frames(x):
    n = len(x) // _FR
    f = x[: n * _FR].reshape(n, _FR)
    db = 10 * np.log10(np.mean(f ** 2, axis=1) + 1e-12)
    spec = np.abs(np.fft.rfft(f * np.hanning(_FR), axis=1)) ** 2
    freqs = np.fft.rfftfreq(_FR, 1.0 / SR)
    bands = np.stack([spec[:, (freqs >= lo) & (freqs < hi)].sum(axis=1) for lo, hi in zip(_EDGES[:-1], _EDGES[1:])], axis=1)
    return db, np.log10(bands + 1e-10)


def _shape(logspec):
    """Spectral shape of a stretch of audio (level removed)."""
    m = logspec.mean(axis=0)
    return m - m.mean()


def join_score(a, b):
    """a = end of the first track, b = start of the second (mono, 22 kHz).
    Returns (ok, score 0..1, reason)."""
    if len(a) < SR or len(b) < SR:
        return False, 0.0, "too short"
    # ignore the last/first ~25 ms (decoder padding)
    a, b = a[: len(a) - SR // 40], b[SR // 40:]
    da, sa = _frames(a)
    dbb, sb = _frames(b)
    w = 7                                                    # ~0.3 s windows
    if len(da) < 3 * w or len(dbb) < 3 * w:
        return False, 0.0, "too short"
    a_end, b_start = da[-w:].mean(), dbb[:w].mean()
    a_body, b_body = np.median(da), np.median(dbb)
    # 1. no dip anywhere around the join
    floor = min(a_body, b_body) - 15
    if da[-2 * w:].min() < floor or dbb[: 2 * w].min() < floor:
        return False, 0.0, "dip at the join"
    # 2. still at full volume at the very end / from the very start
    if a_end < a_body - 6:
        return False, 0.0, "first track is fading or ringing out"
    if b_start < b_body - 8:
        return False, 0.0, "second track starts quietly"
    # 3. no jump in level across the join
    jump = abs(a_end - b_start)
    if jump > 6:
        return False, 0.0, "level jumps at the join"
    # 4. the sound across the join changes no more than it does inside each track
    A1, A2 = _shape(sa[-2 * w:-w]), _shape(sa[-w:])
    B1, B2 = _shape(sb[:w]), _shape(sb[w:2 * w])
    across = np.linalg.norm(A2 - B1)
    inside = max(0.15, (np.linalg.norm(A1 - A2) + np.linalg.norm(B1 - B2)) / 2)
    ratio = across / inside
    if ratio > 1.6:
        return False, 0.0, "the sound changes at the join"
    score = float(np.clip(1.0 - 0.35 * max(0.0, ratio - 0.6) - 0.05 * jump, 0.0, 1.0))
    return True, round(score, 3), "continuous"


def check_pair(a_path, b_path):
    a = _decode(a_path, 2.0, True)
    b = _decode(b_path, 2.0, False)
    return join_score(a, b)


# ------------------------------------------------------------------ the finder
def find_suggestions(state, stop_event=None, skip_live=True, limit_seconds=None):
    """Look for new connected-track suggestions. Updates `state` with progress."""
    conn = db.connect()
    cands = conn.execute(CANDIDATE_SQL).fetchall()
    if skip_live:
        def is_live(r):     # by the album's name, or Plex's album type
            return bool(_LIVE.search(r["album"] or "")) or "live" in (r["album_types"] or "").lower().split("; ")
        live = [r for r in cands if is_live(r)]
        cands = [r for r in cands if not is_live(r)]
        if live:
            now = time.time()
            db.write(lambda c: c.executemany("INSERT OR IGNORE INTO pair_checks VALUES (?,?,0,NULL,?)",
                                             [(r["first_id"], r["second_id"], now) for r in live]))
    state.update(running=True, total=len(cands), done=0, found=0, started=time.time(), message=None)
    log.info("Connected tracks: checking %d possible joins", len(cands))
    t0, found, batch, sugg = time.time(), 0, [], []

    def flush():
        if batch or sugg:
            b, s = list(batch), list(sugg)
            batch.clear()
            sugg.clear()

            def w(c):
                c.executemany("INSERT OR REPLACE INTO pair_checks VALUES (?,?,?,?,?)", b)
                c.executemany("""INSERT OR IGNORE INTO pairs (first_id, second_id, source, enabled, score, ts)
                                 VALUES (?,?, 'suggested', 0, ?, ?)""", s)
            db.write(w)

    try:
        for i, r in enumerate(cands):
            if stop_event is not None and stop_event.is_set():
                break
            if limit_seconds and time.time() - t0 > limit_seconds:
                break
            try:
                ok, score, why = check_pair(r["a_path"], r["b_path"])
            except Exception as e:
                ok, score, why = False, 0.0, str(e)[:80]
            now = time.time()
            batch.append((r["first_id"], r["second_id"], 1 if ok else 0, score, now))
            if ok:
                found += 1
                sugg.append((r["first_id"], r["second_id"], score, now))
            state.update(done=i + 1, found=found)
            if len(batch) >= 25:
                flush()
        flush()
    finally:
        state.update(running=False, finished=time.time())
    log.info("Connected tracks: %d suggestion(s) from %d checked", found, state.get("done", 0))
    return found


# ------------------------------------------------------------------ decisions
def decide(conn, first_id, second_id, approve):
    """Approve (connect) or reject a suggestion."""
    def w(c):
        c.execute("""INSERT INTO pairs (first_id, second_id, source, enabled, ts) VALUES (?,?,?,?,?)
                     ON CONFLICT(first_id, second_id) DO UPDATE SET source=excluded.source, enabled=excluded.enabled""",
                  (first_id, second_id, "manual" if approve else "rejected", 1 if approve else 0, time.time()))
    db.write(w)


def decide_all(approve, album_key=None):
    """Approve or reject every waiting suggestion (optionally only on one album). Returns how many."""
    def w(c):
        where, args = "p.source='suggested'", []
        if album_key:
            where += " AND p.first_id IN (SELECT id FROM tracks WHERE album_key=?)"
            args.append(album_key)
        ids = c.execute("SELECT p.first_id, p.second_id FROM pairs p WHERE " + where, args).fetchall()
        c.executemany("UPDATE pairs SET source=?, enabled=? WHERE first_id=? AND second_id=?",
                      [("manual" if approve else "rejected", 1 if approve else 0, r[0], r[1]) for r in ids])
        return len(ids)
    return db.write(w)


def clear_connected():
    """Turn off every connected pair. They become 'rejected' so they're never suggested again."""
    def w(c):
        n = c.execute("SELECT COUNT(*) FROM pairs WHERE enabled=1").fetchone()[0]
        c.execute("UPDATE pairs SET enabled=0, source='rejected' WHERE enabled=1")
        return n
    return db.write(w)


def next_track_on_album(conn, track_id):
    r = conn.execute("""SELECT b.id FROM tracks a JOIN tracks b ON a.album_key=b.album_key
                        AND COALESCE(a.disc_no,1)=COALESCE(b.disc_no,1) AND b.track_no=a.track_no+1
                        WHERE a.id=? AND b.missing=0 LIMIT 1""", (track_id,)).fetchone()
    return r["id"] if r else None


def set_manual(conn, first_id, second_id, enabled):
    db.write(lambda c: c.execute("""INSERT INTO pairs (first_id, second_id, source, enabled, ts) VALUES (?,?, 'manual', ?, ?)
                                    ON CONFLICT(first_id, second_id) DO UPDATE SET enabled=excluded.enabled, source='manual'""",
                                 (first_id, second_id, 1 if enabled else 0, time.time())))


def load_maps(conn=None):
    """Return (next_of, prev_of) dicts for enabled pairs."""
    conn = conn or db.connect()
    nxt, prv = {}, {}
    for r in conn.execute("SELECT first_id, second_id FROM pairs WHERE enabled=1"):
        nxt[r["first_id"]] = r["second_id"]
        prv[r["second_id"]] = r["first_id"]
    return nxt, prv


def chain_start(track_id, prv, limit=12):
    t = track_id
    seen = {t}
    for _ in range(limit):
        p = prv.get(t)
        if p is None or p in seen:
            break
        seen.add(p)
        t = p
    return t
