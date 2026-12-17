"""Web servers.

Public server (forward this port on your router):
    /                         the public page (files from the theme folder)
    /stream                   the MP3 stream (supports ICY "now playing" metadata)
    /api/nowplaying           JSON: current track, up next, recently played, show, features
    /api/art/<id>             cover art for the current, next or a recently played track
    /api/like        POST     like / unlike the current or a recent song
    /api/request/search       search the library for a song to request
    /api/request     POST     request a song
  When "private station" is on, every page needs ?key=<private key> once (then a cookie remembers it).

Admin server (home network only): admin page + /api/... (see AdminHandler)
"""
import collections
import datetime
import hashlib
import hmac
import http.cookies
import ipaddress
import json
import logging
import mimetypes
import os
import re
import posixpath
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import db
import netutil
import mbimport
import mixer
import plexsonic
from textutil import album_is_live
import pairs
from config import BASE_DIR, DATA_DIR, SCHEMA
from picker import DAY_NAMES, holiday_in_season
from textutil import FAMILY_NAMES, GENRE_NAMES, GENRE_TREE, PARENT, genre_family, refine_genre

log = logging.getLogger("server")

ICY_METAINT = 16000
ADMIN_DIR = os.path.join(BASE_DIR, "web", "admin")


def _track_json(t):
    if not t:
        return None
    return {"id": t["id"], "artist": t["artist"], "title": t["title"], "album": t["album"], "year": t["year"],
            "duration": round(t.get("duration") or 0), "started": t.get("started"), "length": t.get("length"),
            "art": "/api/art/%d" % t["id"],
            "is_new": bool(t.get("is_new"))}


_likes_timer = None
_likes_lock = threading.Lock()


def _likes_changed(app):
    """New likes count towards the like boost within a few minutes (one quiet song-list refresh, however many likes)."""
    global _likes_timer
    if not (app.settings["likes_enabled"] and app.settings["like_boost"] > 0):
        return
    with _likes_lock:
        if _likes_timer is None or not _likes_timer.is_alive():
            _likes_timer = threading.Timer(300, app.picker.request_reload)
            _likes_timer.daemon = True
            _likes_timer.start()


def _genre_match(g, want):
    """Library filter: "none" = no genre yet, a family name ("punk") = the whole family, else that sub-genre."""
    if want == "none":
        return not g
    if want in FAMILY_NAMES and want != "other":
        return PARENT.get(g) == want
    return g == want


def show_clip_files(settings):
    folder = settings.path_setting("show_clip_folder")
    try:
        return sorted((f for f in os.listdir(folder) if f.lower().endswith(mixer.AUDIO_EXTS)), key=str.lower)
    except OSError:
        return []


def _clip_now(app):
    c = app.mixer.clip_on_air
    now = time.time()
    return c[2] if c and c[0] <= now < c[1] else None


def app_settings_plex_info(app):
    try:
        return bool(app.settings["plex_info_enabled"])
    except Exception:
        return True


class RateLimit:
    def __init__(self):
        self.hits = collections.defaultdict(collections.deque)
        self.lock = threading.Lock()

    def allow(self, key, limit, per_seconds):
        now = time.time()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] > per_seconds:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self.hits) > 5000:
                self.hits.clear()
            return True


RATE = RateLimit()


class BaseHandler(BaseHTTPRequestHandler):
    server_version = "VibeRadio/1.0"
    sys_version = ""
    app = None  # set on subclass
    _cookie = None

    def log_message(self, fmt, *args):
        log.debug("%s %s", self.client_address[0], fmt % args)

    def end_headers(self):
        if self._cookie:
            self.send_header("Set-Cookie", self._cookie)
        super().end_headers()

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_bytes(self, data, ctype, cache="no-cache", code=200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_file_from(self, root, rel):
        rel = posixpath.normpath(urllib.parse.unquote(rel)).lstrip("/")
        if rel in ("", "."):
            rel = "index.html"
        if rel.startswith("..") or "\\" in rel or ":" in rel:
            return self.send_error(404)
        path = os.path.abspath(os.path.join(root, *rel.split("/")))
        if not path.startswith(os.path.abspath(root) + os.sep) or not os.path.isfile(path):
            return self.send_error(404)
        with open(path, "rb") as f:
            data = f.read()
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if rel.endswith(".webmanifest"):
            ctype = "application/manifest+json"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "application/manifest+json"):
            ctype += "; charset=utf-8"
        # pages and scripts are never kept by the browser, so an update shows straight away
        self.send_bytes(data, ctype, cache="no-store" if ctype.startswith(("text/html", "application/javascript", "text/css")) else "no-cache")

    def read_json(self, limit=100_000):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            return None
        try:
            return json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except ValueError:
            return None

    def client_id(self):
        raw = "%s|%s|%s" % (self.client_address[0], self.headers.get("User-Agent", ""), self.app.salt)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


# ----------------------------------------------------------------------------
class PublicHandler(BaseHandler):
    def _authorized(self, query):
        s = self.app.settings
        if not s["private_link"]:
            return True
        key = s["private_key"]
        given = (query.get("key") or [""])[0]
        if not given:
            c = http.cookies.SimpleCookie(self.headers.get("Cookie", ""))
            given = c["hrkey"].value if "hrkey" in c else ""
        if given and hmac.compare_digest(given.encode("utf-8"), key.encode("utf-8")):
            if (query.get("key") or [""])[0]:
                self._cookie = "hrkey=%s; Max-Age=31536000; Path=/; SameSite=Lax; HttpOnly" % key
            return True
        return False

    def _private_page(self):
        body = ("<!DOCTYPE html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                "<title>Private station</title><body style='font:17px system-ui;background:#121214;color:#ddd;"
                "display:grid;place-items:center;height:90vh'><div style='text-align:center'><h1>This station is private</h1>"
                "<p>Ask the owner for the listening link.</p></div>").encode("utf-8")
        self.send_bytes(body, "text/html; charset=utf-8", code=403)

    def do_HEAD(self):
        self.do_GET(head=True)

    def do_GET(self, head=False):
        u = urllib.parse.urlparse(self.path)
        path, qs = u.path, urllib.parse.parse_qs(u.query)
        try:
            if not self._authorized(qs):
                if path in ("/", "/index.html"):
                    return self._private_page()
                return self.send_error(403, "Private station")
            if path in ("/stream", "/stream.mp3", "/listen", "/;"):
                return self.stream(head)
            if path == "/api/nowplaying":
                return self.send_json(self.nowplaying())
            if path.startswith("/api/art/"):
                return self.art(path[len("/api/art/"):])
            if path == "/api/request/search":
                return self.request_search((qs.get("q") or [""])[0])
            return self.send_file_from(self.app.settings.theme_dir(), path)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if not self._authorized(urllib.parse.parse_qs(u.query)):
            return self.send_error(403)
        body = self.read_json(5000)
        if body is None:
            return self.send_json({"ok": False, "message": "Bad request"}, 400)
        try:
            if u.path == "/api/like":
                return self.like(body)
            if u.path == "/api/request":
                return self.make_request(body)
            return self.send_error(404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    # ---- now playing
    def nowplaying(self):
        app, s = self.app, self.app.settings
        cur, recent = app.mixer.now_playing()
        nxt = app.mixer.next_up() if s["show_up_next"] else None
        show = app.picker.active_show()
        out = {"station": s["station_name"], "now": _track_json(cur), "next": _track_json(nxt),
               "recent": [_track_json(r) for r in recent[: s["recent_tracks_shown"]]],
               "listeners": app.broadcaster.count(), "server_time": time.time(),
               "show": show["name"] if show else None, "clip": _clip_now(app),
               "off_air": ({"back": app.hours.back_on_at()} if app.mixer.off_air else None),
               "features": {"likes": s["likes_enabled"], "requests": s["requests_enabled"],
                            "requests_need_approval": s["requests_need_approval"]}}
        if cur and s["likes_enabled"]:
            conn = db.connect()
            out["now"]["likes"] = conn.execute("SELECT COUNT(*) FROM likes WHERE track_id=?", (cur["id"],)).fetchone()[0]
            out["now"]["liked"] = bool(conn.execute("SELECT 1 FROM likes WHERE track_id=? AND client=?",
                                                    (cur["id"], self.client_id())).fetchone())
        return out

    def _visible_ids(self):
        cur, recent = self.app.mixer.now_playing()
        nxt = self.app.mixer.next_up()
        return {t["id"] for t in ([cur] if cur else []) + ([nxt] if nxt else []) + recent}

    def art(self, ident):
        try:
            tid = int(ident.split(".")[0])
        except ValueError:
            return self.send_error(404)
        if tid not in self._visible_ids():
            return self.send_error(404)
        data, mime = self.app.art.get(tid)
        if not data:
            return self.send_error(404)
        self.send_bytes(data, mime, cache="public, max-age=86400")

    # ---- likes
    def like(self, body):
        if not self.app.settings["likes_enabled"]:
            return self.send_json({"ok": False, "message": "Likes are turned off."}, 403)
        try:
            tid = int(body.get("id"))
        except (TypeError, ValueError):
            return self.send_json({"ok": False}, 400)
        if tid not in self._visible_ids():
            return self.send_json({"ok": False, "message": "You can only like songs that are on or just played."}, 400)
        if not RATE.allow(("like", self.client_address[0]), 60, 3600):
            return self.send_json({"ok": False, "message": "Slow down a little!"}, 429)
        conn = db.connect()
        cid = self.client_id()
        if conn.execute("SELECT 1 FROM likes WHERE track_id=? AND client=?", (tid, cid)).fetchone():
            conn.execute("DELETE FROM likes WHERE track_id=? AND client=?", (tid, cid))
            liked = False
        else:
            conn.execute("INSERT INTO likes (track_id, client, ts) VALUES (?,?,?)", (tid, cid, time.time()))
            liked = True
        conn.commit()
        n = conn.execute("SELECT COUNT(*) FROM likes WHERE track_id=?", (tid,)).fetchone()[0]
        self.send_json({"ok": True, "liked": liked, "likes": n})
        _likes_changed(self.app)

    # ---- requests
    def request_search(self, q):
        if not self.app.settings["requests_enabled"]:
            return self.send_json({"ok": False, "message": "Requests are turned off."}, 403)
        q = q.strip()
        if len(q) < 3:
            return self.send_json({"ok": True, "results": []})
        if not RATE.allow(("search", self.client_address[0]), 60, 600):
            return self.send_json({"ok": False, "message": "Too many searches - try again in a few minutes."}, 429)
        lib = self.app.picker.lib
        ids = self.app.picker.search_ids(q, limit=400)
        if ids is not None:
            # searched in memory; skip non-songs and anything banned since the last rebuild
            ids = [t for t in ids if not lib.nonsong[lib.index[t]] and not lib.blocked[lib.index[t]]][:200]
            rows = db.connect().execute("SELECT t.id, t.artist, t.title, t.album, t.year FROM tracks t WHERE t.id IN (%s)"
                                        % ",".join("?" * len(ids)), ids).fetchall() if ids else []
            rows.sort(key=lambda r: ((r["artist"] or "").lower(), (r["title"] or "").lower()))
            return self.send_json({"ok": True, "results": [dict(r) for r in rows[:25]]})
        like = "%" + q.replace("%", "").replace("_", "") + "%"
        rows = db.connect().execute("""
            SELECT t.id, t.artist, t.title, t.album, t.year FROM tracks t LEFT JOIN artists a ON a.artist_key=t.artist_key
            WHERE t.missing=0 AND t.banned=0 AND COALESCE(a.banned,0)=0 AND (t.artist LIKE ? OR t.title LIKE ?)
            ORDER BY t.artist, t.title LIMIT 40""", (like, like)).fetchall()
        results = [dict(r) for r in rows if lib is None or (r["id"] in lib.index and not lib.nonsong[lib.index[r["id"]]])]
        self.send_json({"ok": True, "results": results[:25]})

    def make_request(self, body):
        app, s = self.app, self.app.settings
        if not s["requests_enabled"]:
            return self.send_json({"ok": False, "message": "Requests are turned off."}, 403)
        try:
            tid = int(body.get("id"))
        except (TypeError, ValueError):
            return self.send_json({"ok": False, "message": "Bad request"}, 400)
        name = str(body.get("name") or "")[:40].strip()
        cid = self.client_id()
        conn = db.connect()
        limit = s["request_limit_minutes"] * 60
        last = conn.execute("SELECT MAX(ts) FROM requests WHERE client=?", (cid,)).fetchone()[0]
        if last and time.time() - last < limit:
            mins = int((limit - (time.time() - last)) / 60) + 1
            return self.send_json({"ok": False, "message": "You can request another song in %d min." % mins})
        if conn.execute("SELECT 1 FROM requests WHERE track_id=? AND status IN ('pending','approved','lined_up')", (tid,)).fetchone():
            return self.send_json({"ok": False, "message": "Someone already requested that one - it's in the line-up!"})
        ok, msg = app.picker.check_request(tid)
        if not ok:
            return self.send_json({"ok": False, "message": msg})
        status = "pending" if s["requests_need_approval"] else "approved"
        conn.execute("INSERT INTO requests (track_id, client, name, ts, status) VALUES (?,?,?,?,?)",
                     (tid, cid, name, time.time(), status))
        conn.commit()
        if status == "approved":
            threading.Thread(target=app.mixer.replan, args=(0,), daemon=True).start()
        if status == "pending":
            msg = "Thanks! Your request will play once the DJ approves it."
        self.send_json({"ok": True, "message": msg})

    # ---- stream
    def stream(self, head):
        app = self.app
        if app.mixer.off_air:
            return self.send_error(503, "Off the air")
        if app.broadcaster.connections() >= app.settings["max_listeners"] + 5 or \
                app.broadcaster.count() >= app.settings["max_listeners"]:
            return self.send_error(503, "Station is full")
        want_meta = self.headers.get("Icy-MetaData", "0").strip() == "1"
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("Connection", "close")
        self.send_header("icy-name", app.settings["station_name"])
        self.send_header("icy-br", str(app.settings["bitrate_kbps"]))
        if want_meta:
            self.send_header("icy-metaint", str(ICY_METAINT))
        self.end_headers()
        if head:
            return
        self.close_connection = True
        # A player that stops reading (paused, phone asleep, connection lost) makes sends wait;
        # after 20 s of that we hang up instead of holding the connection forever.
        try:
            self.connection.settimeout(30)
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 64 * 1024)
        except OSError:
            pass
        q = app.broadcaster.subscribe()
        q.client = "%s|%s" % (self.client_address[0], self.headers.get("User-Agent", ""))
        log.info("Listener connected: %s (%d listening)", self.client_address[0], app.broadcaster.count())
        since_meta = 0
        last_title = None
        try:
            while not app.stop_event.is_set():
                if not q:
                    time.sleep(0.05)
                    continue
                data = q.popleft()
                if data is None:
                    break
                if not want_meta:
                    self.wfile.write(data)
                    q.last_ok = time.time()
                    continue
                while data:
                    room = ICY_METAINT - since_meta
                    part, data = data[:room], data[room:]
                    self.wfile.write(part)
                    since_meta += len(part)
                    if since_meta == ICY_METAINT:
                        cur, _ = app.mixer.now_playing()
                        title = "%s - %s" % (cur["artist"], cur["title"]) if cur else app.settings["station_name"]
                        if title != last_title:
                            meta = ("StreamTitle='%s';" % title.replace("'", "’")).encode("utf-8")[:4000]
                            meta += b"\0" * (-len(meta) % 16)
                            self.wfile.write(bytes([len(meta) // 16]) + meta)
                            last_title = title
                        else:
                            self.wfile.write(b"\0")
                        since_meta = 0
                q.last_ok = time.time()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            app.broadcaster.unsubscribe(q)
            log.info("Listener left: %s", self.client_address[0])


# ----------------------------------------------------------------------------
class AdminHandler(BaseHandler):
    def _allowed(self):
        try:
            ip = ipaddress.ip_address(self.client_address[0])
            if getattr(ip, "ipv4_mapped", None):
                ip = ip.ipv4_mapped
            tailscale = ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10")
            if not (ip.is_private or ip.is_loopback or ip.is_link_local or tailscale):
                self.send_error(403, "Admin page is only available on your home network")
                return False
        except ValueError:
            self.send_error(403)
            return False
        pw = self.app.settings["admin_password"]
        if pw and self.path.startswith("/api/"):
            given = self.headers.get("X-Admin-Password", "")
            if not hmac.compare_digest(given.encode("utf-8"), pw.encode("utf-8")):
                self.send_json({"error": "password"}, 401)
                return False
        return True

    def do_GET(self):
        if not self._allowed():
            return
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        q1 = lambda k, d="": (qs.get(k) or [d])[0]
        routes = {
            "/api/ping": lambda: {"ok": True},
            "/api/status": lambda: self.status(),
            "/api/settings": lambda: {"schema": SCHEMA, "values": self.app.settings.all(),
                                      "restart_needed": self.app.settings.restart_needed()},
            "/api/browse": lambda: self.browse(q1("path")),
            "/api/search": lambda: self.search(q1("q"), q1("banned") == "1"),
            "/api/requests": lambda: self.requests_list(),
            "/api/browse/artists": lambda: self.browse_artists(q1("letter"), q1("q"), q1("genre")),
            "/api/browse/letters": lambda: self.browse_letters(q1("genre")),
            "/api/banned": lambda: self.banned_lists(),
            "/api/browse/albums": lambda: self.browse_albums(q1("artist_key")),
            "/api/browse/tracks": lambda: self.browse_tracks(q1("artist_key"), q1("album_key")),
            "/api/boosts": lambda: self.boosts(),
            "/api/pairs": lambda: self.pairs_list(q1("view", "connected")),
            "/api/shows": lambda: {"shows": [dict(r) for r in db.connect().execute("SELECT * FROM shows ORDER BY id")],
                                   "genres": GENRE_TREE, "days": DAY_NAMES,
                                   "active": self.app.picker.active_show()},
            "/api/stats": lambda: self.stats(int(q1("days", "7") or 7)),
            "/api/why": lambda: self.why(int(q1("id", "0") or 0)),
            "/api/styles": lambda: {"styles": self.app.picker.styles()},
            "/api/shows/size": lambda: self.show_size(q1("kind"), q1("value")),
            "/api/station_hours": lambda: self.station_hours(),
            "/api/show_clips": lambda: {"clips": show_clip_files(self.app.settings)},
            "/api/backups": lambda: {"backups": self.app.backups.list(), "state": self.app.backups.state,
                                     "folder": self.app.backups.folder()},
        }
        try:
            if u.path in routes:
                return self.send_json(routes[u.path]())
            if u.path.startswith("/api/"):
                return self.send_error(404)
            return self.send_file_from(ADMIN_DIR, u.path)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path in ("/api/ban_track", "/api/ban_artist", "/api/ban_album", "/api/boost", "/api/genre"):
            self.app.picker.save_soon = True  # keep the startup copy of the song list current (saved at most every 5 min)
        try:
            self._do_post()
        finally:
            self.app.poke_counts()      # library totals on the Status tab catch up right away

    def _do_post(self):
        if not self._allowed():
            return
        if urllib.parse.urlparse(self.path).path == "/api/import_mbids":
            return self.import_mbids()
        if urllib.parse.urlparse(self.path).path == "/api/plex/upload":
            return self.plex_upload()
        if urllib.parse.urlparse(self.path).path == "/api/show_clips/upload":
            return self.clip_upload()
        body = self.read_json(1_000_000)
        if body is None:
            return self.send_json({"error": "bad json"}, 400)
        app = self.app
        conn = db.connect()
        p = urllib.parse.urlparse(self.path).path
        ok = lambda **kw: self.send_json(dict(ok=True, **kw))
        if p == "/api/settings":
            errors = app.settings.update(body)
            if not errors:
                app.on_settings_changed(body.keys())
            return self.send_json({"ok": not errors, "errors": errors, "restart_needed": app.settings.restart_needed()})
        if p == "/api/folders":
            errors = app.settings.update({"music_folders": body.get("music_folders", []),
                                          "exclude_folders": body.get("exclude_folders", [])})
            if not errors and app.settings["setup_complete"]:
                app.picker.request_reload()
                app.request_rescan()
            return self.send_json({"ok": not errors, "errors": errors})
        if p == "/api/setup/finish":
            if not app.settings["music_folders"]:
                return self.send_json({"ok": False, "errors": ["Choose at least one music folder first."]})
            app.finish_setup()
            return ok()
        if p == "/api/skip":
            app.mixer.skip()
            return ok()
        if p == "/api/ban_track":
            banned = bool(body.get("banned", True))
            tid = int(body["id"])
            r = conn.execute("SELECT artist, title FROM tracks WHERE id=?", (tid,)).fetchone()
            if not r:
                return self.send_json({"ok": False, "message": "That song isn't in the library any more."})
            db.write(lambda c: c.execute("UPDATE tracks SET banned=? WHERE id=?", (1 if banned else 0, tid)))
            app.picker.block("track", tid, banned)
            if banned:
                app.mixer.lineup_remove(track_id=tid)
            return ok(message=('"%s" by %s will never play.' if banned else '"%s" by %s can play again.') % (r["title"], r["artist"]))
        if p == "/api/ban_artist":
            key = body.get("artist_key") or self._artist_of(body.get("track_id"))
            name = self._ensure_artist(key)
            if not name:
                return self.send_json({"ok": False, "message": "Couldn't find that artist in the library."})
            banned = bool(body.get("banned", True))
            db.write(lambda c: c.execute("UPDATE artists SET banned=? WHERE artist_key=?", (1 if banned else 0, key)))
            app.picker.block("artist", key, banned)
            if banned:
                app.mixer.lineup_remove(artist_key=key)
            return ok(message=("%s will never play." if banned else "%s can play again.") % name, artist_key=key)
        if p == "/api/ban_album":
            key = body.get("album_key") or self._album_of(body.get("track_id"))
            if not key:
                return self.send_json({"ok": False, "message": "Couldn't find that album."})
            label = body.get("label") or self._album_label(key)
            banned = bool(body.get("banned", True))
            if banned:
                db.write(lambda c: c.execute("INSERT OR REPLACE INTO album_bans (album_key, label, ts) VALUES (?,?,?)",
                                             (key, label, time.time())))
            else:
                db.write(lambda c: c.execute("DELETE FROM album_bans WHERE album_key=?", (key,)))
            app.picker.block("album", key, banned)
            if banned:
                app.mixer.lineup_remove(album_key=key)
            return ok(message=("The album %s will never play." if banned else "The album %s can play again.") % label,
                      album_key=key, label=label)
        if p == "/api/live_ok":
            key = body.get("album_key")
            if not key:
                return self.send_json({"ok": False, "message": "Couldn't find that album."})
            label = body.get("label") or self._album_label(key)
            allow = bool(body.get("allow", True))
            if allow:
                db.write(lambda c: c.execute("INSERT OR REPLACE INTO album_live_ok (album_key, label) VALUES (?,?)", (key, label)))
            else:
                db.write(lambda c: c.execute("DELETE FROM album_live_ok WHERE album_key=?", (key,)))
            app.picker.allow_live(key, allow)
            return ok(message=("The live album %s now plays as often as studio albums." if allow
                               else "The album %s follows the Live albums setting again.") % label)
        if p == "/api/boost":
            return self.set_boost(body)
        if p == "/api/pair":
            return self.set_pair(body)
        if p == "/api/plex/read":
            threading.Thread(target=app.plex.run_once, kwargs={"force": True}, name="plex-read", daemon=True).start()
            return ok(message="Reading Plex's sound fingerprints in the background (about a minute).")
        if p == "/api/genre":
            return self.set_genre(body)
        if p == "/api/pairs/find":
            return self.send_json(app.find_pairs())
        if p == "/api/pairs/decide":
            a = body.get("action")
            if a in ("approve", "reject"):
                pairs.decide(conn, int(body["first_id"]), int(body["second_id"]), a == "approve")
                msg = "Connected: these two tracks will always play back to back." if a == "approve" else "Rejected: it won't be suggested again."
            elif a in ("approve_all", "reject_all"):
                n = pairs.decide_all(a == "approve_all", body.get("album_key"))
                msg = ("Connected %d pair(s)." if a == "approve_all" else "Rejected %d suggestion(s).") % n
            elif a == "disconnect_all":
                n = pairs.clear_connected()
                msg = "Disconnected all %d pair(s). Every song now plays on its own." % n
            else:
                return self.send_json({"ok": False, "message": "Unknown action."}, 400)
            app.picker.request_reload()
            return ok(message=msg)
        if p == "/api/queue":
            r = conn.execute("SELECT artist, title FROM tracks WHERE id=?", (int(body["id"]),)).fetchone()
            app.picker.enqueue(int(body["id"]))
            app.mixer.replan(0)
            return ok(message='Lined up: "%s" by %s plays after the song that\'s already starting.' % (r["title"], r["artist"]) if r else "Lined up.")
        if p == "/api/lineup/insert":
            tid = int(body["id"])
            r = conn.execute("SELECT artist, title FROM tracks WHERE id=? AND missing=0", (tid,)).fetchone()
            if not r:
                return self.send_json({"ok": False, "message": "That song isn't available."})
            pos = app.mixer.insert_at(tid, body.get("position", 0))
            where = "next" if pos == 1 else "as song %d of the line-up" % pos
            return ok(message='"%s" by %s plays %s.' % (r["title"], r["artist"], where))
        if p == "/api/station_hours":
            rows = []
            for w in body.get("windows") or []:
                days = ",".join(str(int(d)) for d in (w.get("days") or []) if str(d).isdigit() and 0 <= int(d) <= 6)
                st, en = str(w.get("start") or ""), str(w.get("end") or "")
                if days and re.fullmatch(r"\d{1,2}:\d{2}", st) and re.fullmatch(r"\d{1,2}:\d{2}", en) and st != en:
                    rows.append((days, st, en, 1 if w.get("enabled", True) else 0))
            have = set(show_clip_files(app.settings))
            clip = lambda k: os.path.basename(str(body.get(k) or "")) if os.path.basename(str(body.get(k) or "")) in have else ""

            def save(c):
                c.execute("DELETE FROM off_hours")
                c.executemany("INSERT INTO off_hours (days, start, end, enabled) VALUES (?,?,?,?)", rows)
                db.set_meta(c, "signoff_clip", clip("signoff_clip"))
                db.set_meta(c, "signon_clip", clip("signon_clip"))
            db.write(save)
            app.hours.changed()
            app.mixer.replan(0)          # fit the line-up to the new off time
            return ok(message="Station hours saved.")
        if p == "/api/onair":
            if body.get("on"):
                app.hours.go_on_now()
                msg = "Going on the air (within a few seconds)."
            else:
                app.hours.go_off_now()
                app.mixer.replan(0)
                msg = "Going off the air when the current song ends."
            return ok(message=msg)
        if p == "/api/stop":
            self.send_json({"ok": True})
            threading.Timer(0.5, app.stop_station).start()
            return
        if p == "/api/lineup/skip":
            return ok(message=app.mixer.lineup_remove(track_id=int(body["id"])))
        if p == "/api/requests/decide":
            rid = int(body["id"])
            r = conn.execute("SELECT status, track_id FROM requests WHERE id=?", (rid,)).fetchone()
            if not r:
                return self.send_json({"ok": False, "message": "That request is gone."})
            if body.get("approve"):
                db.write(lambda c: c.execute("UPDATE requests SET status='approved' WHERE id=? AND status='pending'", (rid,)))
                app.mixer.replan(0)
                return ok(message="Approved: it plays as soon as the rules allow.")
            db.write(lambda c: c.execute("UPDATE requests SET status='rejected' WHERE id=? AND status IN ('pending','approved','lined_up')", (rid,)))
            if r["status"] == "lined_up":
                app.mixer.lineup_remove(track_id=r["track_id"])
            return ok(message="Rejected.")
        if p == "/api/shows/save":
            return self.save_show(body)
        if p == "/api/shows/delete":
            conn.execute("DELETE FROM shows WHERE id=?", (int(body["id"]),))
            conn.commit()
            app.picker.shows_changed()
            app.mixer.replan(0)
            return ok()
        if p == "/api/rescan":
            res = app.request_rescan(body.get("folder") or None, bool(body.get("reread")))
            return self.send_json(res)
        if p == "/api/reanalyze":
            conn.execute("UPDATE tracks SET analyzed=0 WHERE analyzed=-1")
            conn.commit()
            app.analyzer.poke()
            return ok()
        if p == "/api/refresh_popularity":
            db.write(lambda c: c.execute("UPDATE artists SET pop_checked=NULL, dz_checked=NULL"))
            app.popularity.poke()
            return ok()
        if p == "/api/backup_now":
            app.backups.run_now()
            return ok()
        if p == "/api/new_private_key":
            import secrets
            app.settings.update({"private_key": secrets.token_urlsafe(9)})
            return ok(key=app.settings["private_key"])
        if p == "/api/restart":
            self.send_json({"ok": True})
            threading.Timer(0.5, app.restart).start()
            return
        return self.send_error(404)

    # ---- helpers
    def _ensure_artist(self, key):
        """Make sure the artist has a row (it may not yet, mid-scan). Returns the artist's name or None."""
        r = db.connect().execute("SELECT MIN(artist) n FROM tracks WHERE artist_key=?", (key,)).fetchone()
        if not r or not r["n"]:
            return None
        db.write(lambda c: c.execute("INSERT OR IGNORE INTO artists (artist_key, name) VALUES (?, ?)", (key, r["n"])))
        return r["n"]

    def _album_of(self, track_id):
        if not track_id:
            return None
        r = db.connect().execute("SELECT album_key FROM tracks WHERE id=?", (int(track_id),)).fetchone()
        return r["album_key"] if r else None

    def _album_label(self, key):
        r = db.connect().execute("SELECT album, COALESCE(NULLIF(albumartist,''), artist) a FROM tracks WHERE album_key=? LIMIT 1",
                                 (key,)).fetchone()
        return "%s — %s" % (r["album"], r["a"]) if r else key

    def _artist_of(self, track_id):
        if not track_id:
            return None
        r = db.connect().execute("SELECT artist_key FROM tracks WHERE id=?", (int(track_id),)).fetchone()
        return r["artist_key"] if r else None

    def status(self):
        app, s = self.app, self.app.settings
        conn = db.connect()
        q = lambda sql: conn.execute(sql).fetchone()[0]
        cur, recent = app.mixer.now_playing()
        nxt = app.mixer.next_up()

        def full(t):
            if not t:
                return None
            r = conn.execute("""SELECT t.artist_key, t.album_key, t.genre_family, t.popularity, t.end_type, t.start_type,
                                       a.genre_family afam, COALESCE(a.boost,1) artist_boost, COALESCE(ab.boost,1) album_boost,
                                       (SELECT COUNT(*) FROM likes l WHERE l.track_id=t.id) likes
                                FROM tracks t LEFT JOIN artists a ON a.artist_key=t.artist_key
                                LEFT JOIN album_boosts ab ON ab.album_key=t.album_key WHERE t.id=?""", (t["id"],)).fetchone()
            d = dict(_track_json(t), reason=t.get("reason"))
            if r:
                d.update({k: r[k] for k in r.keys()})
            return d
        show = app.picker.active_show()
        mood, _ = app.picker.current_mood()
        priv = None
        if s["private_link"]:
            priv = "http://YOUR-ADDRESS:%d/?key=%s" % (s["public_port"], s["private_key"])
        lineup = []
        for t in app.mixer.get_lineup():
            d = full(t)
            if d:
                d.update(locked=t["locked"], skip_pending=t.get("skip_pending", False), eta=t.get("eta"), clips=t.get("clips") or [])
                lineup.append(d)
        return {
            "now": full(cur), "next": full(nxt), "lineup": lineup, "recent": [_track_json(r) for r in recent[:30]],
            "clip": _clip_now(app), "server_time": time.time(),
            "off_air": app.mixer.off_air, "hours": app.hours.status(),
            "listeners": app.broadcaster.count(), "peak_today": self._peak_today(),
            "library": app.counts,
            "songlist": app.picker.state, "on_air": app.on_air(), "pairs_job": app.pairs_job, "plex": app.plex.state, "mb_min_songs": app.settings["mb_min_songs"],
            "scan": app.scan_state, "analysis": app.analyzer.state, "popularity": app.popularity.state,
            "backup": app.backups.state,
            "uptime": round(time.time() - app.started), "restart_needed": s.restart_needed(),
            "setup_complete": s["setup_complete"], "firewall": app.firewall_state, "plex_found": (plexsonic.find_plex_folder(s["plex_data_folder"].strip()) if not s["setup_complete"] else None),
            "lan_ip": netutil.lan_ip(), "public_port": s["public_port"], "admin_port": s["admin_port"],
            "running_ports": app.running_ports,
            "show": show["name"] if show else None, "mood": mood,
            "holiday_season": bool(s["holiday_enabled"] and holiday_in_season(s)),
            "private_link": priv,
            "pending_requests": q("SELECT COUNT(*) FROM requests WHERE status='pending'") if s["requests_enabled"] else 0,
        }

    def _peak_today(self):
        midnight = time.mktime(datetime.date.today().timetuple())
        logged = db.connect().execute("SELECT MAX(listeners) FROM listener_counts WHERE ts >= ?", (midnight,)).fetchone()[0]
        return max(self.app.update_peak(), logged or 0)

    def browse(self, path):
        d = netutil.browse(path)
        inc = [os.path.normcase(os.path.abspath(f)) for f in self.app.settings["music_folders"]]
        exc = [os.path.normcase(os.path.abspath(f)) for f in self.app.settings["exclude_folders"]]

        def state(p):
            n = os.path.normcase(os.path.abspath(p))
            under = lambda roots: any(n == r or n.startswith(r.rstrip("\\/") + os.sep) for r in roots)
            if n in exc:
                return "excluded"
            if n in inc:
                return "included"
            if under(exc):
                return "inside-excluded"
            if under(inc):
                return "inside-included"
            if any(r.startswith(n.rstrip("\\/") + os.sep) for r in inc):
                return "contains-included"
            return ""
        for x in d["dirs"]:
            x["state"] = state(x["path"])
        return d

    def search(self, text, banned_only):
        conn = db.connect()
        base = """SELECT t.id, t.artist, t.artist_key, t.title, t.album, t.album_key, t.year, t.track_no, t.banned,
                         COALESCE(a.banned,0) artist_banned, COALESCE(a.boost,1) artist_boost, COALESCE(ab.boost,1) album_boost,
                         (abn.album_key IS NOT NULL) album_banned,
                         (SELECT enabled FROM pairs p WHERE p.first_id=t.id) pair_enabled
                  FROM tracks t LEFT JOIN artists a ON a.artist_key=t.artist_key
                  LEFT JOIN album_boosts ab ON ab.album_key=t.album_key
                  LEFT JOIN album_bans abn ON abn.album_key=t.album_key """
        if banned_only:
            rows = conn.execute(base + "WHERE t.banned=1 OR a.banned=1 OR abn.album_key IS NOT NULL "
                                       "ORDER BY t.artist, t.album, COALESCE(t.disc_no,1), t.track_no LIMIT 1000").fetchall()
        else:
            if len(text.strip()) < 2:
                return []
            ids = self.app.picker.search_ids(text)
            if ids is not None:
                # searched in memory; only the matching songs are read from the database
                rows = []
                for i in range(0, len(ids), 500):
                    part = ids[i:i + 500]
                    rows += conn.execute(base + "WHERE t.id IN (%s)" % ",".join("?" * len(part)), part).fetchall()
                rows.sort(key=lambda r: ((r["artist"] or "").lower(), (r["album"] or "").lower(), r["track_no"] or 0, r["title"] or ""))
                return [dict(r) for r in rows[:200]]
            like = "%" + text.strip().replace("%", "") + "%"
            rows = conn.execute(base + """WHERE t.missing=0 AND (t.artist LIKE ? OR t.title LIKE ? OR t.album LIKE ?)
                                         ORDER BY t.artist, t.album, COALESCE(t.disc_no,1), t.track_no, t.title LIMIT 200""",
                                (like, like, like)).fetchall()
        return [dict(r) for r in rows]

    # ---- library browser (Artists -> Albums -> Tracks)
    # ---- genres: what each artist / album counts as, and where that came from
    def _genre_info(self, conn, keys=None):
        """artist_key -> {"genre", "source", "tags"} for the given artists (or all of them)."""
        where, args = "t.missing=0 AND t.artist_key != ''", []
        if keys is not None:
            if not keys:
                return {}
            where += " AND t.artist_key IN (%s)" % ",".join("?" * len(keys))
            args = list(keys)
        fam_of = {}
        per = {}
        for r in conn.execute("""SELECT t.artist_key k, COALESCE(t.genre_family,'') fam, COALESCE(t.genre,'') raw, COUNT(*) n
                                 FROM tracks t WHERE %s GROUP BY 1, 2, 3""" % where, args):
            raw = r["raw"]
            if raw not in fam_of:
                fam_of[raw] = genre_family(raw)
            d = per.setdefault(r["k"], {"fams": {}, "file": {}, "raw": {}})
            if r["fam"]:
                d["fams"][r["fam"]] = d["fams"].get(r["fam"], 0) + r["n"]
                if fam_of[raw] == r["fam"]:
                    d["file"][r["fam"]] = d["file"].get(r["fam"], 0) + r["n"]
            if raw.strip():
                d["raw"][raw.strip()] = d["raw"].get(raw.strip(), 0) + r["n"]
        akeys = list(per)
        arts = {}
        for i in range(0, len(akeys), 500):
            part = akeys[i:i + 500]
            for r in conn.execute("SELECT artist_key, genre_override, genre_family, mb_tags, plex_styles FROM artists WHERE artist_key IN (%s)"
                                  % ",".join("?" * len(part)), part):
                arts[r["artist_key"]] = r
        out = {}
        for k, d in per.items():
            a = arts.get(k)
            mb = (a["mb_tags"] if a else "") or ""
            files = ", ".join(sorted(d["raw"], key=lambda x: -d["raw"][x])[:4])
            tags = "; ".join(x for x in (("File tags: " + files) if files else "", ("MusicBrainz: " + mb) if mb else "") if x)
            plex = (a["plex_styles"] if a and app_settings_plex_info(self.app) else "") or ""
            if plex:
                tags += ("; " if tags else "") + "Plex: " + plex
            if a and a["genre_override"]:
                out[k] = {"genre": refine_genre(a["genre_override"], plex, mb), "source": "set by you", "tags": tags}
                continue
            if d["fams"]:
                g = max(d["fams"], key=lambda f: d["fams"][f])
                src = "from file tags" if d["file"].get(g, 0) * 2 >= d["fams"][g] else "from MusicBrainz"
            elif a and a["genre_family"]:
                g, src = a["genre_family"], "from MusicBrainz"
            else:
                g, src = "", "no genre yet"
            g2 = refine_genre(g, plex, mb) if g else g      # "punk" made specific by Plex styles / MusicBrainz tags
            if g2 != g:
                g, src = g2, src + ", refined by " + ("Plex" if refine_genre(g, plex) == g2 else "MusicBrainz")
            out[k] = {"genre": g, "source": src, "tags": tags}
        return out

    def browse_letters(self, genre=""):
        """How many artists start with each letter (optionally only one genre group)."""
        conn = db.connect()
        if genre:
            info = self._genre_info(conn)
            keys = [k for k, v in info.items() if _genre_match(v["genre"], genre)]
        else:
            keys = [r[0] for r in conn.execute("SELECT DISTINCT artist_key FROM tracks WHERE missing=0 AND artist_key != ''")]
        counts = {}
        for k in keys:
            c = k[:1]
            c = c if "a" <= c <= "z" else "#"
            counts[c] = counts.get(c, 0) + 1
        return {"letters": counts, "total": len(keys), "genres": GENRE_TREE}

    def browse_artists(self, letter, text, genre=""):
        conn = db.connect()
        where, args = "t.missing=0 AND t.artist_key != ''", []
        if text.strip():
            where += " AND t.artist LIKE ?"
            args.append("%" + text.strip().replace("%", "") + "%")
        if letter == "#":
            where += " AND (t.artist_key < 'a' OR t.artist_key >= '{')"
        elif letter:
            c = letter.lower()[:1]
            where += " AND t.artist_key >= ? AND t.artist_key < ?"      # a range: uses the artist index
            args += [c, chr(ord(c) + 1)]
        if not (text.strip() or letter or genre):
            return {"artists": []}
        rows = conn.execute("""SELECT t.artist_key, MIN(t.artist) name, COUNT(DISTINCT t.album_key) albums, COUNT(*) tracks,
                                      COALESCE(MAX(a.banned),0) banned, COALESCE(MAX(a.boost),1) boost
                               FROM tracks t LEFT JOIN artists a ON a.artist_key=t.artist_key
                               WHERE %s GROUP BY t.artist_key ORDER BY t.artist_key""" % where, args).fetchall()
        info = self._genre_info(conn, None if (genre and len(rows) > 900) else [r["artist_key"] for r in rows])
        out = []
        for r in rows:
            g = info.get(r["artist_key"], {"genre": "", "source": "no genre yet", "tags": ""})
            if genre and not _genre_match(g["genre"], genre):
                continue
            out.append(dict(r, **g))
        return {"artists": out[:1500], "more": len(out) > 1500}

    def browse_albums(self, akey):
        conn = db.connect()
        rows = conn.execute("""
            SELECT t.album_key, MIN(t.album) album, MIN(t.year) year, COUNT(*) tracks,
                   MIN(COALESCE(NULLIF(t.albumartist,''), t.artist)) album_artist,
                   (abn.album_key IS NOT NULL) banned, COALESCE(ab.boost,1) boost, ag.family genre_set,
                   MIN(COALESCE(ap.types,'')) album_types, (alo.album_key IS NOT NULL) live_ok
            FROM tracks t LEFT JOIN album_bans abn ON abn.album_key=t.album_key
                          LEFT JOIN album_plex ap ON ap.album_key=t.album_key
                          LEFT JOIN album_live_ok alo ON alo.album_key=t.album_key
                          LEFT JOIN album_boosts ab ON ab.album_key=t.album_key
                          LEFT JOIN album_genres ag ON ag.album_key=t.album_key
            WHERE t.missing=0 AND t.artist_key=? GROUP BY t.album_key ORDER BY MIN(t.year), MIN(t.album)""", (akey,)).fetchall()
        artist = self._genre_info(conn, [akey]).get(akey, {"genre": "", "source": "", "tags": ""})
        fams = {}
        for r in conn.execute("""SELECT album_key, genre_family, COUNT(*) n FROM tracks WHERE missing=0 AND artist_key=?
                                 AND COALESCE(genre_family,'') != '' GROUP BY 1, 2""", (akey,)):
            fams.setdefault(r["album_key"], {})[r["genre_family"]] = r["n"]
        out = []
        use_plex = app_settings_plex_info(self.app)
        for r in rows:
            d = dict(r)
            d["live"] = album_is_live(r["album"], r["album_types"], use_plex)
            d.pop("album_types", None)
            if r["genre_set"]:
                d["genre"], d["source"] = r["genre_set"], "set by you"
            elif artist["source"] == "set by you":
                d["genre"], d["source"] = artist["genre"], "artist setting"
            elif fams.get(r["album_key"]):
                f = fams[r["album_key"]]
                d["genre"], d["source"] = max(f, key=lambda x: f[x]), "automatic"
            else:
                d["genre"], d["source"] = artist["genre"], "automatic" if artist["genre"] else "no genre yet"
            out.append(d)
        return {"albums": out, "artist": artist}

    def set_genre(self, body):
        fam = (body.get("family") or "").strip()
        if fam and fam not in GENRE_NAMES:
            return self.send_json({"ok": False, "message": "Unknown genre."}, 400)
        key = body.get("key") or ""
        if body.get("kind") == "artist":
            name = self._ensure_artist(key)
            if not name:
                return self.send_json({"ok": False, "message": "Couldn't find that artist."})
            db.write(lambda c: c.execute("UPDATE artists SET genre_override=? WHERE artist_key=?", (fam or None, key)))
            what = name
        else:
            label = body.get("label") or self._album_label(key)
            if fam:
                db.write(lambda c: c.execute("""INSERT INTO album_genres (album_key, family, label) VALUES (?,?,?)
                                                ON CONFLICT(album_key) DO UPDATE SET family=excluded.family""", (key, fam, label)))
            else:
                db.write(lambda c: c.execute("DELETE FROM album_genres WHERE album_key=?", (key,)))
            what = "the album " + label
        self.app.picker.request_reload()
        self.app.mixer.replan(0)
        msg = ("%s now counts as %s." % (what, fam)) if fam else ("%s is back to its automatic genre." % what)
        return self.send_json({"ok": True, "message": msg[0].upper() + msg[1:]})

    def plex_upload(self):
        """Plex on another computer: one of its three files, uploaded from the admin page."""
        name = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("name", [""])[0]
        allowed = {"track.tree": "Track.tree", "mapping.db": "Mapping.db", plexsonic.LIB_DB.lower(): plexsonic.LIB_DB}
        if name.lower() not in allowed:
            return self.send_json({"ok": False, "message": "Expected Track.tree, Mapping.db or %s." % plexsonic.LIB_DB}, 400)
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 20_000_000_000:
            return self.send_json({"ok": False, "message": "No file, or the file is too big."}, 400)
        os.makedirs(plexsonic.UPLOAD_DIR, exist_ok=True)
        dest = os.path.join(plexsonic.UPLOAD_DIR, allowed[name.lower()])
        tmp = dest + ".part"
        with open(tmp, "wb") as f:
            left = n
            while left > 0:
                chunk = self.rfile.read(min(1 << 20, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        if left:
            os.remove(tmp)
            return self.send_json({"ok": False, "message": "The upload was cut off; please try again."})
        os.replace(tmp, dest)
        have = [x for x in allowed.values() if os.path.isfile(os.path.join(plexsonic.UPLOAD_DIR, x))]
        missing = [x for x in allowed.values() if x not in have]
        msg = "Saved %s." % allowed[name.lower()]
        if plexsonic.LIB_DB not in have:
            msg += " Still needed: %s (and Track.tree + Mapping.db for the sound fingerprints)." % plexsonic.LIB_DB
        elif not self.app.settings["plex_use_uploaded"]:
            msg += " Turn on Settings → Plex → \"Plex is on another computer\" to use them."
        else:
            threading.Thread(target=self.app.plex.run_once, kwargs={"force": True}, name="plex-read", daemon=True).start()
            msg += " Reading Plex's files now." + (" (Add %s for the sound fingerprints.)" % " and ".join(missing) if missing else "")
        return self.send_json({"ok": True, "message": msg})

    def import_mbids(self):
        """The admin page uploads another program's database file; only its artist IDs are used."""
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 2_000_000_000:
            return self.send_json({"ok": False, "message": "No file, or the file is too big."}, 400)
        tmp = os.path.join(DATA_DIR, "import-%d.tmp" % os.getpid())
        try:
            with open(tmp, "wb") as f:
                left = n
                while left > 0:
                    chunk = self.rfile.read(min(1 << 20, left))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
            try:
                r = mbimport.import_mbids(tmp)
            except ValueError as e:
                return self.send_json({"ok": False, "message": str(e)})
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        self.app.popularity.poke()
        msg = ("Matched %(matched)d of your artists: %(new)d new MusicBrainz IDs, %(corrected)d corrected, %(same)d already right. "
               "Genres and ListenBrainz rankings for them are being fetched in the background." % r)
        return self.send_json({"ok": True, "message": msg, "summary": r})

    def banned_lists(self):
        """Banned artists, banned albums, and songs banned one at a time: three short lists."""
        conn = db.connect()
        artists = conn.execute("""SELECT a.artist_key, a.name, (SELECT COUNT(*) FROM tracks t WHERE t.artist_key=a.artist_key AND t.missing=0) tracks
                                  FROM artists a WHERE a.banned=1 ORDER BY a.artist_key""").fetchall()
        albums = conn.execute("""SELECT b.album_key, b.label, (SELECT COUNT(*) FROM tracks t WHERE t.album_key=b.album_key AND t.missing=0) tracks
                                 FROM album_bans b ORDER BY b.label""").fetchall()
        songs = conn.execute("""SELECT t.id, t.artist, t.artist_key, t.title, t.album, t.album_key, t.year, t.track_no, t.banned,
                                       0 artist_banned, 1 artist_boost, 1 album_boost, 0 album_banned, NULL pair_enabled
                                FROM tracks t WHERE t.banned=1 AND t.missing=0 ORDER BY t.artist_key, t.album, t.track_no""").fetchall()
        return {"artists": [dict(r) for r in artists], "albums": [dict(r) for r in albums], "songs": [dict(r) for r in songs]}

    def browse_tracks(self, akey, album_key):
        conn = db.connect()
        rows = conn.execute("""SELECT t.id, t.artist, t.artist_key, t.title, t.album, t.album_key, t.year, t.track_no, t.banned,
                         COALESCE(a.banned,0) artist_banned, COALESCE(a.boost,1) artist_boost, COALESCE(ab.boost,1) album_boost,
                         (abn.album_key IS NOT NULL) album_banned,
                         (SELECT enabled FROM pairs p WHERE p.first_id=t.id) pair_enabled
                  FROM tracks t LEFT JOIN artists a ON a.artist_key=t.artist_key
                  LEFT JOIN album_boosts ab ON ab.album_key=t.album_key
                  LEFT JOIN album_bans abn ON abn.album_key=t.album_key
                  WHERE t.missing=0 AND t.album_key=? AND t.artist_key=?
                  ORDER BY COALESCE(t.disc_no,1), t.track_no, t.title""", (album_key, akey)).fetchall()
        return {"tracks": [dict(r) for r in rows]}

    def requests_list(self):
        """Only requests that still need something (approval, or their turn). Played ones leave the list."""
        conn = db.connect()
        rows = conn.execute("""SELECT r.*, t.artist, t.title FROM requests r LEFT JOIN tracks t ON t.id=r.track_id
                               WHERE r.status IN ('pending','approved','lined_up')
                               ORDER BY (r.status='pending') DESC, r.ts LIMIT 100""").fetchall()
        midnight = time.mktime(datetime.date.today().timetuple())
        played = conn.execute("SELECT COUNT(*) FROM requests WHERE status='played' AND COALESCE(played_ts, ts) >= ?",
                              (midnight,)).fetchone()[0]
        return {"requests": [dict(r, client=None) for r in rows], "played_today": played}

    def boosts(self):
        conn = db.connect()
        return {"artists": [dict(r) for r in conn.execute(
                    "SELECT artist_key, name, boost FROM artists WHERE boost IS NOT NULL AND boost != 1 ORDER BY name")],
                "albums": [dict(r) for r in conn.execute("SELECT album_key, label, boost FROM album_boosts ORDER BY label")],
                "album_bans": [dict(r) for r in conn.execute("SELECT album_key, label FROM album_bans ORDER BY label")]}

    def set_boost(self, body):
        boost = max(0.1, min(10.0, float(body.get("boost", 1))))
        key = body.get("key")
        if body.get("kind") == "artist":
            name = self._ensure_artist(key)
            if not name:
                return self.send_json({"ok": False, "message": "Couldn't find that artist in the library."})
            db.write(lambda c: c.execute("UPDATE artists SET boost=? WHERE artist_key=?", (boost, key)))
            what = name
        else:
            label = body.get("label") or self._album_label(key)
            if boost == 1:
                db.write(lambda c: c.execute("DELETE FROM album_boosts WHERE album_key=?", (key,)))
            else:
                db.write(lambda c: c.execute("""INSERT INTO album_boosts (album_key, label, boost) VALUES (?,?,?)
                                                ON CONFLICT(album_key) DO UPDATE SET boost=excluded.boost, label=excluded.label""",
                                             (key, label, boost)))
            what = "the album " + label
        self.app.picker.request_reload()
        msg = ("%s is back to normal." % what) if boost == 1 else ("%s now comes up about %g× as often." % (what, boost))
        self.send_json({"ok": True, "message": msg[0].upper() + msg[1:]})

    def pairs_list(self, view="connected"):
        where = {"connected": "p.enabled=1", "suggested": "p.source='suggested'",
                 "off": "p.enabled=0 AND p.source IN ('manual','rejected')"}.get(view, "p.enabled=1")
        order = "p.score DESC, a.artist, a.album, a.track_no" if view == "suggested" else "a.artist, a.album, a.track_no"
        conn = db.connect()
        rows = conn.execute("""SELECT p.*, a.artist, a.album, a.album_key, a.title first_title, b.title second_title,
                                      a.track_no first_no, b.track_no second_no
                               FROM pairs p JOIN tracks a ON a.id=p.first_id JOIN tracks b ON b.id=p.second_id
                               WHERE %s ORDER BY %s LIMIT 500""" % (where, order)).fetchall()
        counts = {k: conn.execute("SELECT COUNT(*) FROM pairs p WHERE " + w).fetchone()[0] for k, w in
                  (("connected", "p.enabled=1"), ("suggested", "p.source='suggested'"),
                   ("off", "p.enabled=0 AND p.source IN ('manual','rejected')"))}
        return {"pairs": [dict(r) for r in rows], "counts": counts, "view": view, "job": self.app.pairs_job,
                "checked": conn.execute("SELECT COUNT(*) FROM pair_checks").fetchone()[0]}

    def set_pair(self, body):
        conn = db.connect()
        first = int(body["first_id"])
        second = body.get("second_id")
        if not second:
            second = pairs.next_track_on_album(conn, first)
            if not second:
                return self.send_json({"ok": False, "message": "No next track found on that album (check track numbers)."})
        pairs.set_manual(conn, first, int(second), bool(body.get("enabled", True)))
        self.app.mixer.replan(0)
        self.app.picker.request_reload()
        self.send_json({"ok": True, "message": "Connected: these two tracks will always play back to back." if body.get("enabled", True)
                        else "Disconnected: these tracks can play separately."})

    def show_size(self, kind, value):
        r = self.app.picker.show_size(kind, value) if kind and value else None
        if r is None:
            return {"artists": None, "songs": None}
        artists, songs = r
        hours = self.app.settings["artist_cooldown_hours"]
        # about 15 songs an hour; with the artist break, each artist can play about once every `hours`
        verdict = ("plenty" if artists >= 30 else "enough for about an hour" if artists >= 15 else
                   "too few for a full hour: the show will mix in other music" if artists else "nothing matches yet")
        return {"artists": artists, "songs": songs, "verdict": verdict, "cooldown_hours": hours}

    def save_show(self, body):
        conn = db.connect()
        days = ",".join(str(int(d)) for d in body.get("days", []) if str(d).isdigit() and 0 <= int(d) <= 6)
        have = set(show_clip_files(self.app.settings))
        clip = lambda k: (os.path.basename(str(body.get(k) or "")) if os.path.basename(str(body.get(k) or "")) in have else None)
        vals = (str(body.get("name") or "Show")[:60], days, str(body.get("start") or "20:00"), str(body.get("end") or "21:00"),
                body.get("kind") if body.get("kind") in ("genre", "decade", "year", "folder", "artist", "style") else "genre",
                str(body.get("value") or ""), max(0.0, min(1.0, float(body.get("share", 0.8)))),
                1 if body.get("enabled", True) else 0, clip("open_clip"), clip("close_clip"))
        if body.get("id"):
            conn.execute("UPDATE shows SET name=?, days=?, start=?, end=?, kind=?, value=?, share=?, enabled=?, "
                         "open_clip=?, close_clip=? WHERE id=?", vals + (int(body["id"]),))
        else:
            conn.execute("INSERT INTO shows (name, days, start, end, kind, value, share, enabled, open_clip, close_clip) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?)", vals)
        conn.commit()
        self.app.picker.shows_changed()
        self.app.mixer.replan(0)        # the new times and clips apply to the songs already planned
        self.send_json({"ok": True})

    def clip_upload(self):
        """An opening/closing clip for a show, uploaded from the show editor (e.g. from a phone)."""
        raw = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("name", [""])[0]
        name = os.path.basename(raw.replace("\\", "/")).strip()
        name = "".join(ch for ch in name if ch.isalnum() or ch in " ._-()").strip(" .")
        if not name.lower().endswith(mixer.AUDIO_EXTS):
            return self.send_json({"ok": False, "message": "That doesn't look like an audio file (MP3, WAV, M4A, FLAC, OGG)."}, 400)
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 100_000_000:
            return self.send_json({"ok": False, "message": "No file, or the file is too big (100 MB max)."}, 400)
        folder = self.app.settings.path_setting("show_clip_folder")
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, name)
        tmp = dest + ".part"
        with open(tmp, "wb") as f:
            left = n
            while left > 0:
                chunk = self.rfile.read(min(1 << 20, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        if left:
            os.remove(tmp)
            return self.send_json({"ok": False, "message": "The upload was cut off; please try again."})
        os.replace(tmp, dest)
        log.info("Show clip uploaded: %s", name)
        self.send_json({"ok": True, "name": name, "message": "Uploaded %s." % name})

    def station_hours(self):
        conn = db.connect()
        return {"windows": [dict(r) for r in conn.execute("SELECT * FROM off_hours ORDER BY id")],
                "signoff_clip": db.get_meta(conn, "signoff_clip") or "", "signon_clip": db.get_meta(conn, "signon_clip") or "",
                "clips": show_clip_files(self.app.settings), "status": self.app.hours.status(), "days": DAY_NAMES,
                "off_air": self.app.mixer.off_air}

    def why(self, tid):
        d = self.app.mixer.why.get(tid)
        conn = db.connect()
        if not d:
            return {"kind": "none"}
        d = dict(d)
        if d.get("runners"):
            rows = {r["id"]: r for r in conn.execute("SELECT id, artist, title FROM tracks WHERE id IN (%s)"
                                                     % ",".join("?" * len(d["runners"])), d["runners"])}
            d["runners"] = [{"artist": rows[i]["artist"], "title": rows[i]["title"]} for i in d["runners"] if i in rows]
        return d

    def _genre_mix(self, conn, since):
        """Plays per genre (as the song picker sees them: sub-genres made specific by Plex / MusicBrainz) and per family."""
        lib = getattr(self.app.picker, "lib", None)
        per = {}
        rows = conn.execute("SELECT track_id, COUNT(*) n FROM plays WHERE started>=? AND track_id IS NOT NULL GROUP BY 1",
                            (since,)).fetchall()
        for r in rows:
            i = lib.index.get(r["track_id"]) if lib is not None else None
            g = GENRE_NAMES[int(lib.family[i])] if i is not None and lib.family[i] >= 0 else "unknown"
            per[g] = per.get(g, 0) + r["n"]
        fams = {}
        for g, n in per.items():
            f = PARENT.get(g, g)
            fams[f] = fams.get(f, 0) + n
        srt = lambda d: [{"fam": k, "n": v} for k, v in sorted(d.items(), key=lambda kv: -kv[1])]
        return {"genres": srt(per), "families": srt(fams)}

    def stats(self, days):
        conn = db.connect()
        since = time.time() - days * 86400
        q = lambda sql, *a: [dict(r) for r in conn.execute(sql, a)]
        plays = conn.execute("SELECT COUNT(*) FROM plays WHERE started>=? AND started<=?", (since, time.time())).fetchone()[0]
        mix = conn.execute("""SELECT SUM(CASE WHEN t.popularity IS NULL THEN 1 ELSE 0 END) unknown,
                                     SUM(CASE WHEN t.popularity >= ? THEN 1 ELSE 0 END) hits,
                                     SUM(CASE WHEN t.popularity < ? THEN 1 ELSE 0 END) deep,
                                     SUM(CASE WHEN t.year >= ? THEN 1 ELSE 0 END) new_releases
                              FROM plays p JOIN tracks t ON t.id=p.track_id WHERE p.started>=?""",
                           (self.app.settings["hit_threshold"], self.app.settings["hit_threshold"],
                            datetime.date.today().year - self.app.settings["new_years"] + 1, since)).fetchone()
        hours = q("""SELECT CAST(strftime('%H', ts, 'unixepoch', 'localtime') AS INTEGER) hour,
                            ROUND(AVG(listeners), 2) avg, MAX(listeners) peak
                     FROM listener_counts WHERE ts>=? GROUP BY hour ORDER BY hour""", since)
        return {
            "days": days, "plays": plays,
            "mix": dict(mix) if mix else {},
            "top_artists": q("""SELECT t.artist, COUNT(*) n FROM plays p JOIN tracks t ON t.id=p.track_id
                                WHERE p.started>=? GROUP BY t.artist_key ORDER BY n DESC LIMIT 15""", since),
            # same order as the song picker: album genre you set, artist genre you set, the song's tag, the artist's.
            # (Grouped by position: "genre" alone would group by the raw tag column of the same name.)
            **self._genre_mix(conn, since),
            "decades": q("""SELECT (t.year/10)*10 decade, COUNT(*) n FROM plays p JOIN tracks t ON t.id=p.track_id
                            WHERE p.started>=? AND t.year IS NOT NULL GROUP BY decade ORDER BY decade""", since),
            "liked": q("""SELECT t.artist, t.title, COUNT(*) n FROM likes l JOIN tracks t ON t.id=l.track_id
                          WHERE l.ts>=? GROUP BY l.track_id ORDER BY n DESC LIMIT 15""", since),
            "requests": q("""SELECT status, COUNT(*) n FROM requests WHERE ts>=? GROUP BY status""", since),
            "listeners_by_hour": hours,
            "peak_listeners": conn.execute("SELECT MAX(listeners) FROM listener_counts WHERE ts>=?", (since,)).fetchone()[0] or 0,
        }


def make_server(port, handler_cls, app):
    cls = type(handler_cls.__name__ + "Bound", (handler_cls,), {"app": app})
    srv = ThreadingHTTPServer(("0.0.0.0", port), cls)
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, name="http-%d" % port, daemon=True)
    t.start()
    return srv
