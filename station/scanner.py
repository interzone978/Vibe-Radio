"""Library scanner: finds audio files and reads their tags."""
import logging
import os
import re
import time

import db
from textutil import artist_key, clean_mbid, first_credited, genre_family, parse_year, title_key

log = logging.getLogger("scanner")

try:
    import mutagen
except ImportError:  # pragma: no cover
    mutagen = None


def _first(tags, *names):
    if not tags:
        return ""
    for n in names:
        try:
            v = tags.get(n)
        except Exception:
            v = None
        if v:
            if isinstance(v, (list, tuple)):
                v = v[0]
            v = str(v).strip()
            if v:
                return v
    return ""


def _num(s):
    try:
        return int(str(s).split("/")[0].strip())
    except (ValueError, TypeError):
        return None


def read_tags(path):
    """Return a dict of tag info for one file, or None if unreadable."""
    info = {}
    try:
        f = mutagen.File(path, easy=True)
    except Exception as e:
        log.debug("Tag read failed %s: %s", path, e)
        f = None
    tags = getattr(f, "tags", None) if f is not None else None
    info["artist"] = _first(tags, "artist", "albumartist")
    info["albumartist"] = _first(tags, "albumartist", "artist")
    info["album"] = _first(tags, "album")
    info["title"] = _first(tags, "title")
    # Original release year first, so remasters/reissues keep their real year.
    info["year"] = parse_year(_first(tags, "originaldate", "originalyear", "date", "year"))
    info["track_no"] = _num(_first(tags, "tracknumber"))
    info["disc_no"] = _num(_first(tags, "discnumber")) or 1
    info["album_mbid"] = _first(tags, "musicbrainz_albumid")
    comp = _first(tags, "compilation").lower()
    info["is_compilation"] = 1 if comp in ("1", "true", "yes") or _first(tags, "albumartist").lower() in (
        "various artists", "various", "va", "v.a.", "verschiedene interpreten", "artistes divers") else 0
    info["genre"] = _first(tags, "genre")
    info["artist_mbid"] = _first(tags, "musicbrainz_artistid")
    info["artist_mbid"] = clean_mbid(info["artist_mbid"])
    info["duration"] = float(getattr(getattr(f, "info", None), "length", 0) or 0) if f is not None else 0.0

    # Fall back to folder/file names when tags are missing.
    if not info["title"]:
        base = os.path.splitext(os.path.basename(path))[0]
        parts = base.split(" - ")
        info["title"] = parts[-1].lstrip("0123456789. -_") or base
        if not info["artist"] and len(parts) >= 2:
            info["artist"] = parts[0].strip()
    if not info["artist"]:
        parent = os.path.basename(os.path.dirname(os.path.dirname(path)))
        info["artist"] = parent or "Unknown Artist"
        info["albumartist"] = info["albumartist"] or info["artist"]
    if not info["album"]:
        info["album"] = os.path.basename(os.path.dirname(path))
    if info["track_no"] is None:
        m = re.match(r"\s*(\d{1,3})[\s.\-_]", os.path.basename(path))
        info["track_no"] = int(m.group(1)) if m else None
    if not info["is_compilation"] and re.search(r"greatest hits|best of|the very best|anthology|collection|essential|gold\b|hits\b",
                                                 info["album"], re.I):
        info["is_compilation"] = 1   # best-ofs count as "not the original album" for picking versions
    return info


def _excluded(path, excludes):
    p = os.path.normcase(os.path.abspath(path))
    return any(p.startswith(e) for e in excludes)


def _inside(path, roots):
    p = os.path.normcase(os.path.abspath(path))
    return any(p == r or p.startswith(r.rstrip("\\/") + os.sep) for r in roots)


def scan(settings, progress=None, stop_event=None, only_folder=None, force_tags=False):
    """Incremental scan. Returns dict with counts.
    only_folder: scan just this folder (must be inside an included folder).
    force_tags: read tags of every file again even if it looks unchanged."""
    if mutagen is None:
        raise RuntimeError("mutagen is not installed")
    conn = db.connect()
    included = [f for f in settings["music_folders"] if f]
    if only_folder:
        inc_norm = [os.path.normcase(os.path.abspath(f)) for f in included]
        if not _inside(only_folder, inc_norm):
            return {"error": "That folder isn't inside one of your music folders."}
        folders = [only_folder]
    else:
        folders = included
    excludes = [os.path.normcase(os.path.abspath(e)) for e in settings["exclude_folders"] if e]
    exts = settings.extensions()

    known = {}
    for row in conn.execute("SELECT id, path, mtime, size, missing FROM tracks"):
        if only_folder and not _inside(row["path"], [os.path.normcase(os.path.abspath(only_folder))]):
            continue
        known[row["path"]] = (row["id"], row["mtime"], row["size"], row["missing"])

    seen = set()
    added = updated = 0
    reachable_roots = []
    t0 = time.time()
    cols = ("mtime, size, artist, artist_key, albumartist, album, album_key, title, title_key, year, genre, "
            "genre_family, artist_mbid, duration, track_no, disc_no, song_key, is_compilation, album_mbid")
    sets = ", ".join("%s=?" % c.strip() for c in cols.split(","))
    # Changes are collected in memory while the (slow) tag reading happens, then saved in one
    # quick burst, so the database is never held while the disk is busy.
    pend = {"insert": [], "update": [], "changed": [], "found": [], "artists": {}}
    last_flush = [time.time()]

    def flush():
        if not any(pend[k] for k in ("insert", "update", "changed", "found", "artists")):
            return

        def apply(c):
            if pend["insert"]:
                c.executemany("INSERT INTO tracks (%s, path) VALUES (%s)" % (cols, ",".join("?" * 20)), pend["insert"])
            if pend["update"]:
                c.executemany("UPDATE tracks SET %s, missing=0, credit_key=NULL WHERE id=?" % sets, pend["update"])
            if pend["changed"]:
                c.executemany("UPDATE tracks SET analyzed=0, popularity=NULL WHERE id=?", [(t,) for t in pend["changed"]])
            if pend["found"]:
                c.executemany("UPDATE tracks SET missing=0 WHERE id=?", [(t,) for t in pend["found"]])
            if pend["artists"]:
                # artists are known as soon as they're scanned, so artist bans/boosts work mid-scan
                c.executemany("INSERT OR IGNORE INTO artists (artist_key, name) VALUES (?, ?)",
                              list(pend["artists"].items()))
        db.write(apply)
        for k in ("insert", "update", "changed", "found"):
            pend[k] = []
        pend["artists"] = {}
        last_flush[0] = time.time()
        if progress:
            progress(added, updated, len(seen))

    for root in folders:
        if not os.path.isdir(root):
            log.warning("Music folder not found (skipping, nothing marked missing): %s", root)
            continue
        reachable_roots.append(os.path.normcase(os.path.abspath(root)))
        for dirpath, dirnames, filenames in os.walk(root):
            if stop_event is not None and stop_event.is_set():
                flush()
                return {"stopped": True}
            if _excluded(dirpath, excludes):
                dirnames[:] = []
                continue
            dirnames.sort()
            for fn in sorted(filenames):
                if not fn.lower().endswith(exts):
                    continue
                path = os.path.join(dirpath, fn)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                seen.add(path)
                k = known.get(path)
                if k and not force_tags and abs((k[1] or 0) - st.st_mtime) < 1 and k[2] == st.st_size:
                    if k[3]:
                        pend["found"].append(k[0])
                    continue
                info = read_tags(path)
                if info is None:
                    continue
                akey = artist_key(info["artist"])
                values = (st.st_mtime, st.st_size, info["artist"], akey, info["albumartist"],
                          info["album"], (artist_key(info["albumartist"]) + "|" + title_key(info["album"])),
                          info["title"], title_key(info["title"]), info["year"], info["genre"],
                          genre_family(info["genre"]), info["artist_mbid"], info["duration"],
                          info["track_no"], info["disc_no"], akey + "|" + title_key(info["title"], loose=True),
                          info["is_compilation"], info["album_mbid"])
                if akey:
                    pend["artists"].setdefault(akey, info["artist"])
                if k:
                    pend["update"].append(values + (k[0],))
                    # size -1 = tags marked for re-reading after an upgrade: the audio itself is unchanged
                    if k[2] != -1 and not (abs((k[1] or 0) - st.st_mtime) < 1 and k[2] == st.st_size):
                        pend["changed"].append(k[0])
                    updated += 1
                else:
                    pend["insert"].append(values + (path,))
                    added += 1
                if len(pend["insert"]) + len(pend["update"]) >= 200 or time.time() - last_flush[0] > 5:
                    flush()
    flush()

    # Mark files missing only under folders that were reachable this time.
    gone = []
    for path, (tid, _, _, was_missing) in known.items():
        if path in seen or was_missing:
            continue
        if _inside(path, reachable_roots) or _excluded(path, excludes):
            gone.append((tid,))
    missing = len(gone)

    def finish(c):
        if gone:
            c.executemany("UPDATE tracks SET missing=1 WHERE id=?", gone)
    db.write(finish)
    remapped = apply_collaborations()
    result = {"added": added, "updated": updated, "missing": missing, "remapped": remapped, "files": len(seen),
              "seconds": round(time.time() - t0, 1), "folder": only_folder or "", "reread_tags": bool(force_tags)}
    log.info("Scan finished: %s", result)
    return result


def apply_collaborations():
    """Give every track its MAIN artist (used for cooldowns, popularity, genre, bans and boosts).
    'Santana feat. Rob Thomas' -> Santana (always). 'Muddy Waters & Johnny Winter' -> Muddy Waters,
    but only if Muddy Waters also appears on his own in the library, so band names such as
    'Simon & Garfunkel' or 'Earth, Wind & Fire' stay whole. The full credit is still what's shown.
    Returns how many credits changed artist."""
    conn = db.connect()
    credits = conn.execute("""SELECT COALESCE(credit_key, artist_key) ck, MIN(artist) name, MIN(artist_key) cur
                              FROM tracks WHERE missing=0 GROUP BY ck""").fetchall()
    standalone = {r["ck"] for r in credits if r["ck"]}
    changes = []
    for r in credits:
        ck = r["ck"] or ""
        target = ck
        first = first_credited(r["name"])
        if first:
            fk = artist_key(first)
            if fk and fk != ck and fk in standalone:
                target = fk
        if target != r["cur"]:
            changes.append((target, ck))

    n_null = conn.execute("SELECT COUNT(*) FROM tracks WHERE credit_key IS NULL").fetchone()[0]
    big = len(changes) > 200 or n_null > 20000
    if big:
        log.info("Collaborations: updating %d artist credits across the library (one-time, in the background)…", len(changes))
    # credit_key is filled first, so each change below is a quick indexed update.
    # Work is saved in small bursts so nothing else waits on the database.
    if n_null:
        db.write(lambda c: c.execute("UPDATE tracks SET credit_key = artist_key WHERE credit_key IS NULL"))
    last_log = time.time()
    for i in range(0, len(changes), 100):
        chunk = changes[i:i + 100]

        def apply(c, chunk=chunk):
            for target, ck in chunk:
                c.execute("""UPDATE tracks SET artist_key=?,
                                    song_key = ? || substr(song_key, instr(song_key, '|'))
                             WHERE credit_key=?""", (target, target, ck))
        db.write(apply)
        if big and time.time() - last_log > 10:
            last_log = time.time()
            log.info("Collaborations: %d of %d credits updated", min(i + 100, len(changes)), len(changes))

    # Read first, OUTSIDE the write lock (on a busy disk this read can take minutes), then save quickly.
    have = {r[0] for r in conn.execute("SELECT artist_key FROM artists")}
    add = [(r[0], r[1]) for r in conn.execute(
        "SELECT artist_key, MIN(artist) FROM tracks WHERE artist_key != '' GROUP BY artist_key") if r[0] not in have]

    def names(c):
        if add:
            c.executemany("INSERT OR IGNORE INTO artists (artist_key, name) VALUES (?,?)", add)
        if changes:
            # the main artist's name is the plainest credit, e.g. 'Santana' rather than 'Santana feat. ...'
            keys = sorted({t for t, _ in changes})
            for j in range(0, len(keys), 500):
                part = keys[j:j + 500]
                c.execute("""UPDATE artists SET name = (SELECT t.artist FROM tracks t WHERE t.artist_key = artists.artist_key
                                                        ORDER BY length(t.artist) LIMIT 1)
                             WHERE artist_key IN (%s)""" % ",".join("?" * len(part)), part)
    db.write(names)
    if changes:
        log.info("Collaborations: %d artist credits now count under their main artist", len(changes))
    return len(changes)


def find_art(path):
    """Return (bytes, mime) for cover art of a file, or (None, None)."""
    try:
        f = mutagen.File(path)
        if f is not None:
            # MP3 / ID3
            tags = getattr(f, "tags", None)
            if tags is not None and hasattr(tags, "getall"):
                pics = tags.getall("APIC")
                if pics:
                    front = [p for p in pics if getattr(p, "type", 0) == 3] or pics
                    return front[0].data, front[0].mime or "image/jpeg"
            # FLAC
            pics = getattr(f, "pictures", None)
            if pics:
                return pics[0].data, pics[0].mime or "image/jpeg"
            # MP4
            if tags is not None and "covr" in tags:
                c = tags["covr"][0]
                mime = "image/png" if getattr(c, "imageformat", 13) == 14 else "image/jpeg"
                return bytes(c), mime
    except Exception:
        pass
    d = os.path.dirname(path)
    try:
        names = os.listdir(d)
    except OSError:
        return None, None
    lower = {n.lower(): n for n in names}
    for cand in ("cover.jpg", "folder.jpg", "front.jpg", "cover.png", "folder.png", "front.png", "albumart.jpg"):
        if cand in lower:
            try:
                with open(os.path.join(d, lower[cand]), "rb") as fh:
                    return fh.read(), "image/png" if cand.endswith(".png") else "image/jpeg"
            except OSError:
                pass
    return None, None
