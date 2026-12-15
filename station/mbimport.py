"""Import MusicBrainz artist IDs from another program's database (e.g. musictracker.db).

Only the `artists` table is read (name, mb_name, mbid, status). Nothing else in that file is
looked at or kept: it may hold that program's own settings, such as e-mail details.
"""
import logging
import sqlite3

import db
from textutil import artist_key, clean_mbid

log = logging.getLogger("import")


def import_mbids(path):
    """Returns a summary dict. Raises ValueError with a readable message if the file isn't usable."""
    try:
        src = sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True)
        cols = {r[1] for r in src.execute("PRAGMA table_info(artists)")}
    except sqlite3.Error as e:
        raise ValueError("That isn't a database file this can read (%s)." % e)
    if not {"name", "mbid"} <= cols:
        src.close()
        raise ValueError("That database has no artists table with MusicBrainz IDs.")
    want = "name, mbid" + (", mb_name" if "mb_name" in cols else "") + (", status" if "status" in cols else "")
    found = {}
    for r in src.execute("SELECT %s FROM artists" % want):
        d = dict(zip([c.strip() for c in want.split(",")], r))
        if d.get("status") not in (None, "matched"):
            continue
        mbid = clean_mbid(d.get("mbid"))
        if not mbid:
            continue
        for nm in (d.get("name"), d.get("mb_name")):
            k = artist_key(nm or "")
            if k:
                found.setdefault(k, mbid)
            # folder names like "Michelini, Luciano"
            if nm and "," in nm and nm.count(",") == 1:
                last, first = [x.strip() for x in nm.split(",")]
                k2 = artist_key("%s %s" % (first, last))
                if k2:
                    found.setdefault(k2, mbid)
    src.close()

    conn = db.connect()
    ours = {r["artist_key"]: clean_mbid(r["mbid"]) for r in conn.execute("SELECT artist_key, mbid FROM artists")}
    new, changed, same = [], [], []
    for k, mbid in found.items():
        if k not in ours:
            continue
        if ours[k] == mbid:
            same.append(k)
        elif ours[k]:
            changed.append((k, mbid))
        else:
            new.append((k, mbid))

    def w(c):
        # a new or corrected ID: fetch genres and ListenBrainz popularity again for that artist
        c.executemany("""UPDATE artists SET mbid=?, id_source='import', lb_tags_checked=NULL, lb_top=NULL, pop_checked=NULL
                         WHERE artist_key=?""", [(m, k) for k, m in new + changed])
        c.executemany("UPDATE artists SET id_source='import' WHERE artist_key=?", [(k,) for k in same])
    db.write(w)
    summary = {"in_file": len({m for m in found.values()}), "matched": len(new) + len(changed) + len(same),
               "new": len(new), "corrected": len(changed), "same": len(same)}
    log.info("Imported MusicBrainz IDs: %(matched)d artists matched (%(new)d new IDs, %(corrected)d corrected, "
             "%(same)d already right) from %(in_file)d in the file", summary)
    return summary
