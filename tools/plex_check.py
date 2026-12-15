"""What does Plex know about your music?  (read-only check for Vibe Radio)

Run it with Vibe Radio's own Python (your Python 3.8 is not used):

    "C:\\Vibe Radio\\runtime\\python\\python.exe" plex_check.py

or, if Plex's data folder is somewhere unusual:

    "C:\\Vibe Radio\\runtime\\python\\python.exe" plex_check.py "D:\\Plex\\Plex Media Server"

It opens Plex's library database READ-ONLY, changes nothing, sends nothing anywhere, and prints a
short summary (also saved as plex-check.txt next to this script) to paste back into the chat.
It does not look at play history, accounts or Plex settings.
"""
import glob
import os
import shutil
import sqlite3
import sys
import tempfile
import time

LIB_DB = "com.plexapp.plugins.library.db"
OUT = []


def say(*a):
    line = " ".join(str(x) for x in a)
    OUT.append(line)
    print(line)


def find_db():
    cands = []
    if len(sys.argv) > 1:
        cands.append(sys.argv[1])
    if os.environ.get("LOCALAPPDATA"):
        cands.append(os.path.join(os.environ["LOCALAPPDATA"], "Plex Media Server"))
    for home in glob.glob(os.path.join(os.environ.get("SystemDrive", "C:") + os.sep, "Users", "*")):
        cands.append(os.path.join(home, "AppData", "Local", "Plex Media Server"))
    for c in cands:
        p = os.path.join(c, "Plug-in Support", "Databases", LIB_DB)
        if os.path.isfile(p):
            return p
    return None


def connect(path):
    def con(p):
        c = sqlite3.connect("file:%s?mode=ro" % p.replace("\\", "/"), uri=True, timeout=30)
        for name in ("icu_root", "naturalsort", "NOCASE_PLEX"):
            try:
                c.create_collation(name, lambda a, b: (a > b) - (a < b))
            except sqlite3.Error:
                pass
        c.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return c
    try:
        return con(path), None
    except sqlite3.Error as e:
        say("(couldn't open it in place: %s; reading a temporary copy instead)" % e)
    tmp = tempfile.mkdtemp(prefix="plexcheck")
    dst = os.path.join(tmp, LIB_DB)
    for suffix in ("", "-wal"):
        if os.path.exists(path + suffix):
            shutil.copyfile(path + suffix, dst + suffix)
    return con(dst), tmp


def q(c, sql, args=()):
    try:
        return c.execute(sql, args).fetchall()
    except sqlite3.Error as e:
        say("   (query failed: %s)" % e)
        return []


def cols(c, table):
    return [r[1] for r in q(c, "PRAGMA table_info(%s)" % table)]


def short(v, n=160):
    s = str(v)
    return s if len(s) <= n else s[:n] + "…"


def main():
    path = find_db()
    if not path:
        say("Plex's library database wasn't found. Run again with Plex's data folder, e.g.:")
        say('  plex_check.py "C:\\Users\\<you>\\AppData\\Local\\Plex Media Server"')
        return
    t0 = time.time()
    say("== Plex check for Vibe Radio ==")
    say("database:", path, "(%.0f MB)" % (os.path.getsize(path) / 1048576))
    c, tmp = connect(path)
    try:
        say("sqlite:", sqlite3.sqlite_version)
        tables = [r[0] for r in q(c, "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        say("tables:", ", ".join(t for t in tables if not t.startswith(("fts", "sqlite_"))))

        say("\n-- columns")
        for t in ("metadata_items", "tags", "taggings", "media_items", "media_parts"):
            if t in tables:
                say("%s: %s" % (t, ", ".join(cols(c, t))))

        say("\n-- items by type (8 = artist, 9 = album, 10 = track)")
        for t, n in q(c, "SELECT metadata_type, COUNT(*) FROM metadata_items GROUP BY 1 ORDER BY 1"):
            say("  type %s: %s" % (t, n))

        mcols = cols(c, "metadata_items")
        say("\n-- artist / album / track samples (non-empty fields)")
        for typ in (8, 9, 10):
            rows = q(c, "SELECT * FROM metadata_items WHERE metadata_type=? AND COALESCE(extra_data,'') != '' "
                        "ORDER BY id LIMIT 2", (typ,)) or q(c, "SELECT * FROM metadata_items WHERE metadata_type=? "
                                                              "ORDER BY id LIMIT 2", (typ,))
            for r in rows:
                d = {k: v for k, v in zip(mcols, r) if v not in (None, "", 0)
                     and k not in ("user_thumb_url", "user_art_url", "user_banner_url", "user_music_url", "hash")}
                say("  type %d: %s" % (typ, short(d, 900)))

        if "tags" in tables and "taggings" in tables:
            say("\n-- tag kinds: how many tags, and how many artists/albums/tracks carry them")
            kinds = q(c, "SELECT tag_type, COUNT(*) FROM tags GROUP BY 1 ORDER BY 1")
            for tt, n in kinds:
                use = q(c, """SELECT mi.metadata_type, COUNT(DISTINCT tg.metadata_item_id) FROM taggings tg
                              JOIN tags t ON t.id = tg.tag_id JOIN metadata_items mi ON mi.id = tg.metadata_item_id
                              WHERE t.tag_type = ? AND mi.metadata_type IN (8, 9, 10) GROUP BY 1""", (tt,))
                if not use:
                    continue
                top = q(c, """SELECT t.tag, COUNT(*) n FROM taggings tg JOIN tags t ON t.id = tg.tag_id
                              WHERE t.tag_type = ? GROUP BY t.id ORDER BY n DESC LIMIT 8""", (tt,))
                say("  tag_type %s: %s tags; on %s" % (tt, n, ", ".join("type %s: %s" % u for u in use)))
                say("     most used: %s" % short(", ".join("%s (%s)" % (t, k) for t, k in top), 400))

        say("\n-- MusicBrainz IDs anywhere?")
        for t in ("tags", "metadata_items", "guids", "external_guids"):
            if t not in tables:
                continue
            for col in cols(c, t):
                n = q(c, "SELECT COUNT(*) FROM %s WHERE CAST(%s AS TEXT) LIKE '%%mbid%%' OR CAST(%s AS TEXT) LIKE '%%musicbrainz%%'"
                      % (t, col, col))
                if n and n[0][0]:
                    ex = q(c, "SELECT %s FROM %s WHERE CAST(%s AS TEXT) LIKE '%%mbid%%' OR CAST(%s AS TEXT) LIKE '%%musicbrainz%%' LIMIT 2"
                           % (col, t, col, col))
                    say("  %s.%s: %s rows, e.g. %s" % (t, col, n[0][0], short([e[0] for e in ex], 300)))
        if "tags" in tables and "taggings" in tables:
            for typ in (8, 9, 10):
                n = q(c, """SELECT COUNT(DISTINCT tg.metadata_item_id) FROM taggings tg JOIN tags t ON t.id = tg.tag_id
                            JOIN metadata_items mi ON mi.id = tg.metadata_item_id
                            WHERE mi.metadata_type = ? AND t.tag LIKE 'mbid://%%'""", (typ,))
                if n and n[0][0]:
                    say("  items of type %d with an mbid:// tag: %s" % (typ, n[0][0]))

        say("\n-- popularity-like fields on tracks")
        for col in mcols:
            if any(w in col.lower() for w in ("rating", "count", "popular", "score")):
                n = q(c, "SELECT COUNT(*), MIN(%s), MAX(%s) FROM metadata_items WHERE metadata_type=10 AND %s IS NOT NULL AND %s != 0"
                      % (col, col, col, col))
                if n:
                    say("  %s: %s tracks (min %s, max %s)" % (col, n[0][0], n[0][1], n[0][2]))
        ex = q(c, "SELECT extra_data FROM metadata_items WHERE metadata_type=10 AND COALESCE(extra_data,'') != '' LIMIT 3")
        for (e,) in ex:
            say("  track extra_data: %s" % short(e, 300))
        n = q(c, "SELECT COUNT(*) FROM metadata_items WHERE metadata_type=10 AND extra_data LIKE '%ratingCount%'")
        if n:
            say("  tracks with ratingCount in extra_data: %s" % n[0][0])
        say("\ndone in %.1f s" % (time.time() - t0))
    finally:
        c.close()
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    try:
        main()
    finally:
        out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "plex-check.txt")
        try:
            with open(out, "w", encoding="utf-8") as f:
                f.write("\n".join(OUT) + "\n")
            print("\nSaved to", out)
        except OSError:
            pass
        if sys.stdin and sys.stdin.isatty():
            input("Press Enter to close")
