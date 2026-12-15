"""Sound fingerprints from Plex's sonic analysis ("Sonically Similar").

Plex Media Server (with Plex Pass) can analyse every track and keep, per track, about 50 numbers
describing how it sounds overall (instruments, distortion, vocals, production). Vibe Radio reads them,
read-only, and uses them so the next song also *sounds* like a natural follow-on.

Plex keeps them in its data folder:
  Plug-in Support/Databases/Music Analysis <n>/Track.tree   the fingerprints (a nearest-neighbour index of
                                                           the "Annoy" kind: angular metric, f floats per item)
  Plug-in Support/Databases/Music Analysis <n>/Mapping.db   Plex item number -> row in Track.tree
  Plug-in Support/Databases/com.plexapp.plugins.library.db  Plex item number -> music file

Plex on this PC: those files are read where they are. Plex on another computer: the three files are
uploaded on the admin page and kept in data/plex/.
The result is saved as data/sonic_ids.npy + data/sonic_vecs.npy (track id -> unit vector) for the song list.
"""
import glob
import logging
import ntpath
import os
import shutil
import sqlite3
import threading
import time

import numpy as np

import db
from config import DATA_DIR

log = logging.getLogger("plex")

IDS_PATH = os.path.join(DATA_DIR, "sonic_ids.npy")
VECS_PATH = os.path.join(DATA_DIR, "sonic_vecs.npy")
UPLOAD_DIR = os.path.join(DATA_DIR, "plex")
LIB_DB = "com.plexapp.plugins.library.db"


# ------------------------------------------------------------------ finding Plex
def find_plex_folder(setting=""):
    """The Plex Media Server data folder on this PC, or None."""
    cands = []
    if setting:
        cands.append(setting)
    if os.environ.get("LOCALAPPDATA"):
        cands.append(os.path.join(os.environ["LOCALAPPDATA"], "Plex Media Server"))
    # the station runs as the SYSTEM account, so also look in every user's profile
    for home in glob.glob(os.path.join(os.environ.get("SystemDrive", "C:") + os.sep, "Users", "*")):
        cands.append(os.path.join(home, "AppData", "Local", "Plex Media Server"))
    for c in cands:
        if os.path.isfile(os.path.join(c, "Plug-in Support", "Databases", LIB_DB)):
            return c
    return None


def source_files(settings):
    """(library db, [(Track.tree, Mapping.db), ...], where) or None if nothing is available."""
    if settings["plex_use_uploaded"]:
        lib = os.path.join(UPLOAD_DIR, LIB_DB)
        tree, mapping = os.path.join(UPLOAD_DIR, "Track.tree"), os.path.join(UPLOAD_DIR, "Mapping.db")
        if not os.path.isfile(lib):
            return None
        pairs = [(tree, mapping)] if os.path.isfile(tree) and os.path.isfile(mapping) else []
        return lib, pairs, "uploaded files"
    folder = find_plex_folder(settings["plex_data_folder"].strip())
    if not folder:
        return None
    dbdir = os.path.join(folder, "Plug-in Support", "Databases")
    pairs = []
    for d in sorted(glob.glob(os.path.join(dbdir, "Music Analysis *"))):
        t, m = os.path.join(d, "Track.tree"), os.path.join(d, "Mapping.db")
        if os.path.isfile(t) and os.path.isfile(m):
            pairs.append((t, m))
    return os.path.join(dbdir, LIB_DB), pairs, folder


# ------------------------------------------------------------------ reading Plex's files
def read_tree(path, n_items):
    """The first n_items vectors of an Annoy angular index, as unit vectors (n, f)."""
    size = os.path.getsize(path)
    head = np.fromfile(path, dtype=np.int32, count=4)
    if head[0] != 1:
        raise ValueError("Track.tree isn't in the expected format")
    for f in range(8, 1025):
        node = 12 + 4 * f
        if size % node or size // node < n_items:
            continue
        raw = np.memmap(path, dtype=np.uint8, mode="r", shape=(size // node, node))
        hdr = np.asarray(raw[:min(n_items + 1, size // node), :12]).copy().view(np.int32)
        if not (hdr[:n_items, 0] == 1).all():
            continue
        vecs = np.asarray(raw[:n_items, 12:]).copy().view(np.float32)
        norm2 = np.asarray(raw[:n_items, 4:8]).copy().view(np.float32)[:, 0]
        if not np.allclose(norm2[:200], (vecs[:200] * vecs[:200]).sum(1), rtol=1e-2, atol=1e-6):
            continue
        n = np.linalg.norm(vecs, axis=1, keepdims=True)
        n[n == 0] = 1
        return (vecs / n).astype(np.float32)
    raise ValueError("Couldn't work out the layout of Track.tree")


def read_mapping(path):
    """Plex track item number -> row number."""
    c = sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True)
    try:
        return {int(i): int(e) for i, e in c.execute("SELECT id, external_id FROM mappings WHERE metadata_type=10")}
    finally:
        c.close()


def _open_plex_db(path):
    """Plex's library database, read-only. If it can't be opened in place (locked), read a copy."""
    def connect(p, extra=""):
        c = sqlite3.connect("file:%s?mode=ro%s" % (p.replace("\\", "/"), extra), uri=True, timeout=30)
        for name in ("icu_root", "naturalsort", "NOCASE_PLEX"):
            try:
                c.create_collation(name, lambda a, b: (a > b) - (a < b))
            except sqlite3.Error:
                pass
        return c
    try:
        c = connect(path)
        c.execute("SELECT 1 FROM media_parts LIMIT 1").fetchall()
        return c, None
    except sqlite3.Error as e:
        log.info("Reading a copy of Plex's library database (%s)", e)
    tmp = os.path.join(DATA_DIR, "plex-copy")
    os.makedirs(tmp, exist_ok=True)
    dst = os.path.join(tmp, LIB_DB)
    for suffix in ("", "-wal"):
        if os.path.exists(path + suffix):
            shutil.copyfile(path + suffix, dst + suffix)
        elif os.path.exists(dst + suffix):
            os.remove(dst + suffix)
    return connect(dst), tmp


# Plex tag kinds used here
T_GENRE, T_STYLE, T_FORMAT, T_SUBFORMAT, T_SIMILAR, T_GUID = 1, 301, 302, 303, 305, 314


def read_plex(lib_path, info=True):
    """Everything needed from Plex's library database, read-only:
    tracks: {item: (file, album item, play count)}; and with info: albums {item: artist item},
    artists {item: name}, tags {item: {kind: [names]}} for artists and albums."""
    c, tmp = _open_plex_db(lib_path)
    try:
        tracks = {int(r[0]): (r[1], r[2], r[3]) for r in c.execute(
            """SELECT md.id, mp.file, md.parent_id, md.rating_count FROM media_parts mp
               JOIN media_items mi ON mi.id = mp.media_item_id
               JOIN metadata_items md ON md.id = mi.metadata_item_id
               WHERE md.metadata_type = 10 AND mp.file IS NOT NULL""")}
        if not info:
            return tracks, {}, {}, {}
        albums = {int(r[0]): r[1] for r in c.execute("SELECT id, parent_id FROM metadata_items WHERE metadata_type = 9")}
        artists = {int(r[0]): r[1] for r in c.execute("SELECT id, title FROM metadata_items WHERE metadata_type = 8")}
        tags = {}
        for item, kind, tag in c.execute(
                """SELECT tg.metadata_item_id, t.tag_type, t.tag FROM taggings tg
                   JOIN tags t ON t.id = tg.tag_id JOIN metadata_items md ON md.id = tg.metadata_item_id
                   WHERE md.metadata_type IN (8, 9) AND t.tag_type IN (?, ?, ?, ?, ?, ?)
                   ORDER BY tg.id""", (T_GENRE, T_STYLE, T_FORMAT, T_SUBFORMAT, T_SIMILAR, T_GUID)):
            if tag:
                tags.setdefault(int(item), {}).setdefault(kind, []).append(tag)
        return tracks, albums, artists, tags
    finally:
        c.close()
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def apply_info(tracks, albums, artists, tags, matched, log_progress=True):
    """Write Plex's information into the station's database (small bursts). Returns a summary.
    matched: plex track item -> our track id."""
    from textutil import artist_key, clean_mbid, genre_family
    conn = db.connect()
    ours = {r["id"]: (r["artist_key"], r["album_key"]) for r in conn.execute(
        "SELECT id, artist_key, album_key FROM tracks WHERE missing=0")}
    # 1. play counts per song
    counts = [(tracks[item][2], tid) for item, tid in matched.items() if tracks[item][2]]
    db.write(lambda c: c.execute("UPDATE tracks SET plex_count=NULL WHERE plex_count IS NOT NULL"))
    for i in range(0, len(counts), 5000):
        part = counts[i:i + 5000]
        db.write(lambda c, part=part: c.executemany("UPDATE tracks SET plex_count=? WHERE id=?", part))
    # 2. albums: our album <- Plex album (by the songs in it)
    votes = {}
    for item, tid in matched.items():
        alb = tracks[item][1]
        if alb is not None and tid in ours:
            votes.setdefault(ours[tid][1], {}).setdefault(alb, 0)
            votes[ours[tid][1]][alb] += 1
    album_of = {k: max(v, key=v.get) for k, v in votes.items()}
    rows, styles_by_artist = [], {}
    for akey, alb in album_of.items():
        t = tags.get(alb, {})
        st = t.get(T_STYLE, []) + t.get(T_GENRE, [])       # styles first: "Hardcore Punk" says more than "Pop/Rock"
        types = t.get(T_FORMAT, []) + t.get(T_SUBFORMAT, [])
        rows.append((akey, "; ".join(dict.fromkeys(st)), "; ".join(types)))
        pa = albums.get(alb)
        if pa is not None:
            styles_by_artist.setdefault(pa, []).extend(t.get(T_STYLE, []))

    def w_albums(c):
        c.execute("DELETE FROM album_plex")
        c.executemany("INSERT OR REPLACE INTO album_plex (album_key, styles, types) VALUES (?,?,?)", rows)
    db.write(w_albums)
    # 3. artists, matched by name
    have = {r["artist_key"]: r for r in conn.execute("SELECT artist_key, mbid, id_source, genre_family FROM artists")}
    upd, ids_set, fam_fill = [], 0, []
    for item, name in artists.items():
        k = artist_key(name or "")
        if not k or k not in have:
            continue
        t = tags.get(item, {})
        st = list(dict.fromkeys(t.get(T_STYLE, []) + styles_by_artist.get(item, []) + t.get(T_GENRE, [])))
        sim = "|".join(dict.fromkeys(x for x in (artist_key(n) for n in t.get(T_SIMILAR, [])) if x))
        mbid = None
        for g in t.get(T_GUID, []):
            if g.startswith("mbid://"):
                mbid = clean_mbid(g[7:])
                break
        cur = have[k]
        new_id = mbid if mbid and cur["id_source"] != "import" and clean_mbid(cur["mbid"]) != mbid else None
        ids_set += bool(new_id)
        fam = genre_family("; ".join(st)) if st else ""
        fam = "" if fam == "other" else fam
        upd.append(("; ".join(st), sim, new_id, new_id, fam, fam, k))
        if fam:
            fam_fill.append((fam, k))
    # artists Plex no longer knows (or that no longer match) lose their old Plex data
    seen = {u[6] for u in upd}
    stale = [(r[0],) for r in conn.execute("SELECT artist_key FROM artists WHERE plex_styles IS NOT NULL OR plex_similar IS NOT NULL")
             if r[0] not in seen]
    for i in range(0, len(stale), 1000):
        part = stale[i:i + 1000]
        db.write(lambda c, part=part: c.executemany("UPDATE artists SET plex_styles=NULL, plex_similar=NULL WHERE artist_key=?", part))
    for i in range(0, len(upd), 1000):
        part = upd[i:i + 1000]
        db.write(lambda c, part=part: c.executemany(
            """UPDATE artists SET plex_styles=?, plex_similar=?,
                      mbid=COALESCE(?, mbid), id_source=CASE WHEN ? IS NOT NULL THEN 'plex' ELSE id_source END,
                      genre_family=CASE WHEN COALESCE(genre_family,'') IN ('', 'other') AND ? != '' THEN ? ELSE genre_family END
               WHERE artist_key=?""", part))
    # a new or corrected MusicBrainz ID: fetch the ListenBrainz genres and ranking again with it
    changed = [(u[6],) for u in upd if u[2]]
    for i in range(0, len(changed), 1000):
        part = changed[i:i + 1000]
        db.write(lambda c, part=part: c.executemany(
            "UPDATE artists SET lb_tags_checked=NULL, lb_top=NULL, pop_checked=NULL WHERE artist_key=?", part))
    for i in range(0, len(fam_fill), 500):
        part = fam_fill[i:i + 500]
        db.write(lambda c, part=part: c.executemany(
            "UPDATE tracks SET genre_family=? WHERE artist_key=? AND COALESCE(genre_family,'') IN ('', 'other')", part))
    summary = {"tracks_with_counts": len(counts), "albums": len(rows), "artists": len(upd),
               "artists_with_styles": sum(1 for u in upd if u[0]), "artists_with_similar": sum(1 for u in upd if u[1]),
               "new_ids": ids_set, "cleared": len(stale)}
    log.info("Plex information: %(tracks_with_counts)d songs with play counts, %(albums)d albums, %(artists)d artists "
             "(%(artists_with_styles)d with genres/styles, %(artists_with_similar)d with similar artists, "
             "%(new_ids)d MusicBrainz IDs taken from Plex)", summary)
    return summary


# ------------------------------------------------------------------ matching to our songs
def _parts(path):
    p = path.replace("/", "\\").lower().rstrip("\\")
    return [x for x in p.split("\\") if x]


def match(plex_files, ours):
    """plex item -> our track id. Exact path first, then the last three parts (artist folder\\album\\file),
    then the last two, so a different drive letter or network path still matches."""
    exact = {ntpath.normcase(p.replace("/", "\\")): tid for tid, p in ours}
    by3, by2 = {}, {}
    for tid, p in ours:
        parts = _parts(p)
        by3.setdefault(tuple(parts[-3:]), []).append(tid)
        by2.setdefault(tuple(parts[-2:]), []).append(tid)
    out = {}
    for item, f in plex_files.items():
        tid = exact.get(ntpath.normcase(f.replace("/", "\\")))
        if tid is None:
            parts = _parts(f)
            for table, key in ((by3, tuple(parts[-3:])), (by2, tuple(parts[-2:]))):
                hit = table.get(key)
                if hit and len(hit) == 1:      # only a match that points at exactly one song
                    tid = hit[0]
                    break
        if tid is not None:
            out[item] = tid
    return out


# ------------------------------------------------------------------ the whole import
class PlexSonic:
    def __init__(self, settings, on_update=None):
        self.settings = settings
        self.on_update = on_update
        self.state = {"enabled": True, "matched": 0, "plex_tracks": 0, "our_tracks": 0, "source": None,
                      "read_at": None, "error": None, "running": False}
        self._sig = None
        self.wake = threading.Event()
        self.info_ready = threading.Event()     # popularity lookups wait for this (Plex fills most gaps first)
        self._info_due, self._info_at = True, 0.0
        self.on_info = None
        self.busy = None                         # callable: True while a full library scan is running

    def _signature(self, src):
        lib, pairs, _ = src
        return tuple((p, os.path.getmtime(p), os.path.getsize(p)) for pair in pairs for p in pair)


    def run_once(self, force=False, info_only=False):
        s = self.settings
        want_sonic, want_info = s["plex_enabled"] and not info_only, s["plex_info_enabled"]
        if not (s["plex_enabled"] or want_info):
            self.state.update(enabled=False, error=None)
            self.info_ready.set()
            return
        self.state["enabled"] = True
        src = source_files(s)
        if src is None:
            self.state.update(error="Plex wasn't found" + (
                " (upload Plex's files on the Library tab)" if s["plex_use_uploaded"] else
                " on this PC: set the Plex data folder in Settings → Plex"), source=None)
            self.info_ready.set()
            return
        lib_path, pairs, where = src
        sig = self._signature(src)
        info_due = want_info and (force or self._info_due or time.time() - self._info_at > 86400)
        if info_due and not force and self.busy and self.busy():
            info_due = False        # the library is still being scanned: read Plex's information once that's done
            hold = True
        else:
            hold = False
        sonic_due = want_sonic and pairs and (force or sig != self._sig or not os.path.exists(IDS_PATH))
        if not (info_due or sonic_due):
            if not hold:
                self.info_ready.set()
            return
        self.state.update(running=True, error=None, source=where)
        t0 = time.time()
        try:
            tracks, albums, artists, tags = read_plex(lib_path, info=info_due)
            ours = [(r["id"], r["path"]) for r in db.connect().execute("SELECT id, path FROM tracks WHERE missing=0")]
            if not ours and not force:
                info_due, hold = False, True     # nothing scanned yet: Plex's information is read after the first scan
            matched = match({item: v[0] for item, v in tracks.items()}, ours)
            self.state.update(our_tracks=len(ours), plex_songs=len(tracks), plex_matched=len(matched))
            if sonic_due:
                ids, vecs, plex_total = [], [], 0
                for tree, mapping in pairs:
                    m = read_mapping(mapping)
                    if not m:
                        continue
                    V = read_tree(tree, max(m.values()) + 1)
                    plex_total += len(m)
                    for item, row in m.items():
                        tid = matched.get(item)
                        if tid is not None:
                            ids.append(tid)
                            vecs.append(V[row])
                if ids:
                    ids = np.array(ids, dtype=np.int64)
                    order = np.argsort(ids)
                    ids, vecs = ids[order], np.array(vecs, dtype=np.float32)[order]
                    ids, first = np.unique(ids, return_index=True)       # a file in two Plex libraries: keep one
                    vecs = vecs[first].astype(np.float16)
                    for path, arr in ((IDS_PATH, ids), (VECS_PATH, vecs)):
                        tmp = path + ".tmp.npy"
                        np.save(tmp, arr)
                        os.replace(tmp, path)
                self._sig = sig
                self.state.update(matched=len(ids), plex_tracks=plex_total, read_at=time.time())
                log.info("Plex sound fingerprints: %d of your %d songs matched (%d analysed by Plex)",
                         len(ids), len(ours), plex_total)
            if info_due:
                summary = apply_info(tracks, albums, artists, tags, matched)
                self._info_due, self._info_at = False, time.time()
                self.state.update(info=summary, info_at=time.time())
                if self.on_info:
                    self.on_info()
            log.info("Read Plex in %.0f s", time.time() - t0)
            if self.on_update:
                self.on_update()
        except Exception as e:
            self.state["error"] = "Couldn't read Plex's files: %s" % str(e)[:200]
            log.exception("Reading Plex failed")
        finally:
            self.state["running"] = False
            if not hold:
                self.info_ready.set()

    def library_changed(self):
        """After a scan added or changed songs: read Plex's information again soon."""
        self._info_due = True
        self.wake.set()

    def loop(self, stop_event):
        while not stop_event.is_set():
            try:
                self.run_once()
            except Exception:
                log.exception("Plex fingerprints")
            self.wake.wait(3600)        # Plex re-analyses new music on its own schedule: check hourly
            self.wake.clear()


def load_for_library(track_ids):
    """(unit vectors aligned to track_ids as float32 (n, f), has-vector mask) or (None, None)."""
    try:
        ids = np.load(IDS_PATH)
        vecs = np.load(VECS_PATH)
    except (OSError, ValueError):
        return None, None
    if not len(ids):
        return None, None
    pos = np.searchsorted(ids, track_ids)
    pos = np.clip(pos, 0, len(ids) - 1)
    has = ids[pos] == track_ids
    out = np.zeros((len(track_ids), vecs.shape[1]), dtype=np.float32)
    out[has] = vecs[pos[has]].astype(np.float32)
    return out, has
