"""Popularity lookups (Deezer + ListenBrainz) and MusicBrainz artist IDs/genres.

All free, no API keys. Results are cached in the database and refreshed every
N days (setting: popularity_refresh_days).
"""
import json
import logging
import sqlite3
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import db
from textutil import artist_key, clean_mbid, genre_family, title_key

log = logging.getLogger("popularity")

NO_MATCH_SCORE = 0.1   # artist has ranking data, but this song isn't in it
NO_DATA_SCORE = None   # nothing known about this artist


class NetworkError(Exception):
    pass


class ServiceBusy(Exception):
    """One service is overloaded or limiting us (empty reply, 'slow down', dropped connection).
    Only that service is given a rest; the others carry on."""
    pass


class MaybeNoData(Exception):
    """ListenBrainz gave one empty reply: probably no data for this artist. Checked again in a few days."""
    pass


class EmptyReply(ServiceBusy):
    """The service answered, but with nothing readable. Could mean 'busy', could mean 'no data'."""
    pass


class Http:
    def __init__(self, settings):
        self.settings = settings
        self._last = {}
        self._hold = {}            # host -> time before which we don't ask it again (its own "slow down")

    def _note_limits(self, host, headers):
        """ListenBrainz (and some others) say how many requests are left and when the count resets."""
        try:
            left = headers.get("X-RateLimit-Remaining")
            reset = headers.get("X-RateLimit-Reset-In") or headers.get("Retry-After")
            if left is not None and int(left) <= 1 and reset:
                self._hold[host] = time.time() + min(120.0, float(reset) + 1)
        except (TypeError, ValueError):
            pass

    def get_json(self, url, min_interval=0.2, tries=3, busy_is_local=False, conn_errors_busy=None):
        """busy_is_local: problems with this service (empty replies, dropped connections) raise
        ServiceBusy instead of pausing every lookup."""
        host = urllib.parse.urlparse(url).netloc
        contact = self.settings["contact_email"] or "personal use"
        ua = "VibeRadioStation/1.0 ( %s )" % contact
        busy = None
        for attempt in range(tries + 1):
            wait = max(self._last.get(host, 0) + min_interval, self._hold.get(host, 0)) - time.time()
            if wait > 0:
                time.sleep(wait)
            self._last[host] = time.time()
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    self._note_limits(host, r.headers)
                    body = r.read()
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if e.code in (429, 502, 503, 504) and attempt < tries - 1:
                    self._note_limits(host, e.headers)
                    busy = "%s asked us to slow down (HTTP %s)" % (host, e.code)
                    time.sleep(max(5 * (attempt + 1), self._hold.get(host, 0) - time.time()))
                    continue
                if e.code in (429, 502, 503, 504):
                    busy = "%s asked us to slow down (HTTP %s)" % (host, e.code)
                    break
                log.debug("HTTP %s for %s", e.code, url)
                return None
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                log.debug("Request failed %s: %s", url, e)
                time.sleep(2 * (attempt + 1))
                if attempt >= tries - 1:
                    if busy_is_local if conn_errors_busy is None else conn_errors_busy:
                        raise ServiceBusy("%s unreachable: %s" % (host, e))
                    raise NetworkError("%s unreachable: %s" % (host, e))
                continue
            except Exception as e:
                # anything else (odd tag data, a malformed address) only affects this one lookup
                log.warning("Skipping one lookup (%s): %s", url[:120], e)
                return None
            try:
                return json.loads(body.decode("utf-8"))
            except ValueError:
                # an empty or garbled reply: try once more after a short wait
                if busy == "empty":
                    if busy_is_local:
                        raise EmptyReply("%s sent an empty reply" % host)
                    log.info("Skipping one lookup: %s sent an empty reply", host)
                    return None
                busy = "empty"
                time.sleep(5)
        if busy:
            if busy_is_local:
                raise ServiceBusy(busy)
            log.info("Skipping one lookup: %s", busy)
        return None


def rank_score(pos):
    """0-based position in a top list -> 0..1 (top song = 1.0, #8 ~ 0.5)."""
    return math.exp(-pos / 11.0)


class PopularityManager:
    def __init__(self, settings, on_update=None):
        self.settings = settings
        self.http = Http(settings)
        self.on_update = on_update
        self.stop_event = threading.Event()
        self.wakes = {"dz": threading.Event(), "mb": threading.Event(), "lbtags": threading.Event()}
        self.state = {"running": False, "artists_done": 0, "artists_pending": 0, "last_error": "",
                      "dz": {"running": False, "pending": 0, "done": 0},
                      "mb": {"running": False, "pending": 0, "done": 0},
                      "lbtags": {"running": False, "pending": 0, "done": 0}}
        self.mb_rest_until = 0.0
        self.plex_ready = None
        self.lb_rest_until = 0.0
        self.lb_busy_streak = 0
        self.thread = threading.Thread(target=self._run, name="popularity", daemon=True)

    def start(self):
        self.thread.start()

    def poke(self):
        for w in self.wakes.values():
            w.set()

    # ---------- sources
    def musicbrainz(self, name, mbid):
        """Return (mbid, tags list)."""
        if mbid:
            d = self.http.get_json("https://musicbrainz.org/ws/2/artist/%s?inc=tags+genres&fmt=json" % mbid, 1.1,
                                   tries=1, busy_is_local=True, conn_errors_busy=False)
            if d:
                tags = [t["name"] for t in sorted(d.get("genres") or d.get("tags") or [], key=lambda t: -t.get("count", 0))]
                return mbid, tags[:8]
            return mbid, []
        q = urllib.parse.quote('artist:"%s"' % name.replace('"', ""))
        d = self.http.get_json("https://musicbrainz.org/ws/2/artist/?query=%s&limit=5&fmt=json" % q, 1.1,
                               tries=1, busy_is_local=True, conn_errors_busy=False)
        if not d:
            return None, []
        want = artist_key(name)
        for a in d.get("artists", []):
            if a.get("score", 0) >= 90 and artist_key(a.get("name", "")) == want:
                tags = [t["name"] for t in sorted(a.get("tags") or [], key=lambda t: -t.get("count", 0))]
                return a["id"], tags[:8]
        return None, []

    def listenbrainz(self, mbid):
        """Raises ServiceBusy if ListenBrainz is resting (the artist is then tried again later)."""
        if not mbid:
            return []
        if time.time() < self.lb_rest_until:
            raise ServiceBusy("resting")
        try:
            d = self.http.get_json("https://api.listenbrainz.org/1/popularity/top-recordings-for-artist/%s" % mbid,
                                   1.5, busy_is_local=True)
            self.lb_busy_streak = 0
        except EmptyReply as e:
            # One empty reply may just mean "nothing for this artist". Several artists in a row means busy.
            self.lb_busy_streak += 1
            if self.lb_busy_streak < 3:
                raise MaybeNoData()
            self._lb_rest(e)
            raise
        except ServiceBusy as e:
            self.lb_busy_streak += 1
            if self.lb_busy_streak >= 3:
                self._lb_rest(e)
            raise
        if not isinstance(d, list):
            return []
        out = []
        for r in d:
            name = r.get("recording_name")
            if name:
                out.append((name, r.get("total_listen_count") or 0))
        out.sort(key=lambda x: -x[1])
        return [n for n, _ in out]

    def _lb_rest(self, why):
        self.lb_rest_until = time.time() + 1200
        self.lb_busy_streak = 0
        self.state["last_error"] = "ListenBrainz is busy (%s); giving it a 20-minute rest" % why
        log.warning("ListenBrainz is busy (%s). Giving it a 20-minute rest; Deezer lookups carry on "
                    "and the skipped artists are checked on ListenBrainz again later.", why)

    @staticmethod
    def _deezer_check(d):
        """Deezer reports 'too many requests' inside an ordinary reply."""
        err = d.get("error") if isinstance(d, dict) else None
        if isinstance(err, dict) and (err.get("code") == 4 or "quota" in str(err).lower()):
            raise ServiceBusy("Deezer request limit")

    def deezer(self, name, deezer_id):
        if not deezer_id:
            q = urllib.parse.quote(name)
            d = self.http.get_json("https://api.deezer.com/search/artist?q=%s&limit=10" % q, 0.15,
                                   busy_is_local=True, conn_errors_busy=False)
            self._deezer_check(d)
            want = artist_key(name)
            for a in (d or {}).get("data", []):
                if artist_key(a.get("name", "")) == want:
                    deezer_id = a["id"]
                    break
        if not deezer_id:
            return None, []
        d = self.http.get_json("https://api.deezer.com/artist/%s/top?limit=50" % deezer_id, 0.15,
                               busy_is_local=True, conn_errors_busy=False)
        self._deezer_check(d)
        tracks = [(t.get("title_short") or t.get("title") or "", t.get("rank") or 0) for t in (d or {}).get("data", [])]
        tracks = [t for t in tracks if t[0]]
        tracks.sort(key=lambda x: -x[1])
        return deezer_id, [t for t, _ in tracks]

    # ---------- scoring
    @staticmethod
    def build_scores(ranked_lists):
        """ranked_lists: list of lists of titles, most popular first -> {title_key: score}."""
        per_source = []
        for lst in ranked_lists:
            m = {}
            for pos, t in enumerate(lst):
                for k in (title_key(t), title_key(t, loose=True)):
                    if k and k not in m:
                        m[k] = rank_score(pos)
            if m:
                per_source.append(m)
        return per_source

    @staticmethod
    def score_title(per_source, title):
        vals = []
        for m in per_source:
            v = m.get(title_key(title))
            if v is None:
                v = m.get(title_key(title, loose=True))
            if v is not None:
                vals.append(v)
        if not vals:
            return NO_MATCH_SCORE
        return max(vals) * 0.7 + (sum(vals) / len(vals)) * 0.3

    # ---------- two lanes
    # Deezer lane: fast (Deezer allows many requests a second). Gives every artist a popularity score soon.
    # MusicBrainz lane: slow (about one request a second). Adds the artist's ID, genre and ListenBrainz ranking.
    # Each lane stores its own top-song list on the artist; the artist's songs are then scored from
    # whatever lists are known so far.

    def _retry_in(self, seconds):
        """A 'checked' time that makes the artist come up again in about `seconds`."""
        full = self.settings["popularity_refresh_days"] * 86400
        return time.time() - full + min(seconds, full / 2)

    def rescore(self, c, key):
        """Score an artist's songs from the stored Deezer and ListenBrainz lists (inside a db.write)."""
        r = c.execute("SELECT dz_top, lb_top FROM artists WHERE artist_key=?", (key,)).fetchone()
        lists = []
        for col in ("lb_top", "dz_top"):
            if r and r[col]:
                try:
                    lst = json.loads(r[col])
                    if lst:
                        lists.append(lst)
                except ValueError:
                    pass
        per_source = self.build_scores(lists)
        tracks = c.execute("SELECT id, title, plex_count FROM tracks WHERE artist_key=?", (key,)).fetchall()
        plex = self._plex_scores(tracks)
        if plex:
            per_source.append(plex)
        c.executemany("UPDATE tracks SET popularity=? WHERE id=?",
                      [(self.score_title(per_source, t["title"]) if per_source else NO_DATA_SCORE, t["id"]) for t in tracks])
        c.execute("UPDATE artists SET pop_has_data=? WHERE artist_key=?", (1 if per_source else 0, key))

    def _plex_scores(self, tracks):
        """Plex's play counts as one more popularity source: {title key: 0..1}.
        Three or more counted songs: ranked within the artist like a top list.
        Fewer (one-offs on compilations): judged by the count itself (1,000 plays ~ 0.5, 1,000,000 ~ 1)."""
        if not self.settings["plex_info_enabled"]:
            return None
        counted = sorted([t for t in tracks if t["plex_count"]], key=lambda t: -t["plex_count"])
        if not counted:
            return None
        out = {}
        if len(counted) >= 3:
            pos = 0
            for t in counted:
                k = title_key(t["title"])
                if k and k not in out:
                    out[k] = rank_score(pos)
                    out.setdefault(title_key(t["title"], loose=True), out[k])
                    pos += 1
        else:
            for t in counted:
                v = min(1.0, max(0.0, math.log10(t["plex_count"]) / 6.0))
                for k in (title_key(t["title"]), title_key(t["title"], loose=True)):
                    if k and k not in out:
                        out[k] = v
        return out

    def rescore_many(self, keys):
        """Score these artists' songs again (after Plex's information was read). In small bursts."""
        keys = list(keys)
        for i in range(0, len(keys), 200):
            part = keys[i:i + 200]

            def w(c, part=part):
                for k in part:
                    self.rescore(c, k)
            db.write(w)

    def deezer_artist(self, conn, row):
        key = row["artist_key"]
        try:
            deezer_id, dz = self.deezer(row["name"], row["deezer_id"])
        except ServiceBusy as e:
            # Deezer asked us to slow down: try this artist again in an hour, and rest the lane briefly
            log.info("Deezer is busy (%s): pausing its lookups for 30 seconds", e)
            db.write(lambda c: c.execute("UPDATE artists SET dz_checked=? WHERE artist_key=?", (self._retry_in(3600), key)))
            self.stop_event.wait(30)
            return

        def apply(c):
            c.execute("UPDATE artists SET deezer_id=?, dz_top=?, dz_checked=? WHERE artist_key=?",
                      (deezer_id, json.dumps(dz), time.time(), key))
            # artists looked up before 1.0.8 keep their combined score until the MusicBrainz lane
            # refreshes them (it then stores their ListenBrainz list too)
            if not (row["pop_checked"] and row["lb_top"] is None and row["mbid"]):
                self.rescore(c, key)
        db.write(apply)

    def musicbrainz_artist(self, conn, row):
        key, name = row["artist_key"], row["name"]
        mbid = clean_mbid(row["mbid"])
        if not mbid:
            # prefer the ID on the artist's own (non-collaboration) tracks
            for r in conn.execute("""SELECT artist_mbid, (COALESCE(credit_key, artist_key) = artist_key) own, COUNT(*) n
                                     FROM tracks WHERE artist_key=? AND artist_mbid != ''
                                     GROUP BY artist_mbid, own ORDER BY own DESC, n DESC LIMIT 5""", (key,)):
                mbid = clean_mbid(r["artist_mbid"])
                if mbid:
                    break
        retry = 0
        fresh = time.time() - self.settings["popularity_refresh_days"] * 86400
        try:
            if mbid and (row["plex_styles"] or (row["mb_tags"] and (row["lb_tags_checked"] or 0) > fresh)):
                # ID known (e.g. imported) and genres already fetched from ListenBrainz: no need to ask MusicBrainz
                tags = [t.strip() for t in (row["mb_tags"] or "").split(",") if t.strip()]
            else:
                mbid, tags = self.musicbrainz(name, mbid)
        except ServiceBusy as e:
            # MusicBrainz said "slow down": rest this lane a minute, and look this artist up again later
            self.mb_rest_until = time.time() + 60
            self.state["last_error"] = "MusicBrainz asked us to slow down; pausing it for a minute"
            log.info("MusicBrainz asked us to slow down (%s): pausing its lookups for a minute; %s is tried again later", e, name)
            tags, retry = [], 6 * 3600
        lb = None
        if self.settings["use_listenbrainz"] and mbid:
            try:
                lb = self.listenbrainz(mbid)
            except ServiceBusy:
                retry = retry or 6 * 3600          # busy: try ListenBrainz again in ~6 hours
            except MaybeNoData:
                lb, retry = [], retry or 3 * 86400  # probably nothing there: check again in a few days
        fam = ""
        for tag in tags:  # tags are sorted by votes, so use the top one that maps to a family
            f = genre_family(tag)
            if f and f != "other":
                fam = f
                break
        checked = self._retry_in(retry) if retry else time.time()

        def apply(c):   # one quick burst; the slow network lookups are already done
            c.execute("""UPDATE artists SET mbid=COALESCE(?, mbid), pop_checked=?,
                                mb_tags=CASE WHEN ? != '' THEN ? ELSE mb_tags END,
                                genre_family=CASE WHEN ? != '' THEN ? ELSE genre_family END,
                                lb_top=COALESCE(?, lb_top)
                         WHERE artist_key=?""",
                      (mbid, checked, ", ".join(tags), ", ".join(tags), fam, fam,
                       json.dumps(lb) if lb is not None else None, key))
            if fam:
                # Fill in genre for tracks with no usable genre tag
                c.execute("UPDATE tracks SET genre_family=? WHERE artist_key=? AND "
                          "(genre_family IS NULL OR genre_family='' OR genre_family='other')", (fam, key))
            if lb is not None or not self.settings["use_deezer"]:
                self.rescore(c, key)
        db.write(apply)

    def _queue(self, conn, lane):
        cutoff = time.time() - self.settings["popularity_refresh_days"] * 86400
        col = "dz_checked" if lane == "dz" else "pop_checked"
        rows = conn.execute("""SELECT a.*, (SELECT COUNT(*) FROM tracks t WHERE t.artist_key=a.artist_key AND t.missing=0) n
                               FROM artists a WHERE (%s IS NULL OR %s < ?)
                               ORDER BY (%s IS NOT NULL), n DESC""" % (col, col, col), (cutoff,)).fetchall()
        if lane == "mb":
            least = max(1, self.settings["mb_min_songs"])
            return [r for r in rows if r["n"] >= least]
        return [r for r in rows if r["n"] > 0]

    def _lane(self, lane):
        """One lane's loop: 'dz' (Deezer) or 'mb' (MusicBrainz + ListenBrainz)."""
        st = self.state[lane]
        time.sleep(5)
        while not self.stop_event.is_set():
            enabled = self.settings["use_deezer"] if lane == "dz" else True
            if not enabled:
                st.update(running=False, pending=0)
                self.stop_event.wait(600)
                continue
            conn = db.connect()
            rows = self._queue(conn, lane)
            st["pending"] = len(rows)
            if not rows:
                st["running"] = False
                self._update_totals()
                self.wakes[lane].wait(3600)
                self.wakes[lane].clear()
                continue
            st["running"] = True
            changed = 0
            for r in rows:
                if self.stop_event.is_set():
                    return
                if lane == "mb":
                    while time.time() < self.mb_rest_until and not self.stop_event.is_set():
                        time.sleep(1)
                try:
                    (self.deezer_artist if lane == "dz" else self.musicbrainz_artist)(conn, r)
                    st["done"] += 1
                    changed += 1
                except NetworkError as e:
                    self.state["last_error"] = str(e)[:200]
                    log.warning("Popularity lookups (%s) paused for 15 minutes (network problem): %s",
                                "Deezer" if lane == "dz" else "MusicBrainz", e)
                    self.stop_event.wait(900)
                    break
                except sqlite3.OperationalError as e:
                    # the database was busy for minutes: wait, and look this artist up again on the next round
                    self.state["last_error"] = "database busy; carrying on in a minute"
                    log.warning("Popularity lookups (%s): couldn't save %s (%s); trying again later",
                                "Deezer" if lane == "dz" else "MusicBrainz", r["name"], e)
                    self.stop_event.wait(60)
                except Exception as e:
                    self.state["last_error"] = str(e)[:200]
                    log.exception("Popularity lookup failed for %s", r["name"])
                    col = "dz_checked" if lane == "dz" else "pop_checked"
                    try:
                        db.write(lambda c: c.execute("UPDATE artists SET %s=? WHERE artist_key=?" % col,
                                                     (self._retry_in(86400), r["artist_key"])))
                    except Exception:
                        pass
                st["pending"] = max(0, st["pending"] - 1)
                self._update_totals()
                if changed >= 300 and self.on_update:
                    self.on_update()
                    changed = 0
            if self.on_update:
                self.on_update()

    # ---------- genre tags from ListenBrainz, many artists per request
    LB_BATCH = 25

    def _lb_tags_loop(self):
        st = self.state["lbtags"]
        time.sleep(8)
        while not self.stop_event.is_set():
            fresh = time.time() - self.settings["popularity_refresh_days"] * 86400
            conn = db.connect()
            rows = [r for r in conn.execute(
                """SELECT artist_key, mbid FROM artists WHERE COALESCE(mbid,'') != ''
                   AND (lb_tags_checked IS NULL OR lb_tags_checked < ?)""", (fresh,)).fetchall() if clean_mbid(r["mbid"])]
            st.update(pending=len(rows), running=bool(rows))
            if not rows:
                self.wakes["lbtags"].wait(3600)
                self.wakes["lbtags"].clear()
                continue
            for i in range(0, len(rows), self.LB_BATCH):
                if self.stop_event.is_set():
                    return
                if time.time() < self.lb_rest_until:
                    self.stop_event.wait(max(1, self.lb_rest_until - time.time()))
                part = rows[i:i + self.LB_BATCH]
                ids = [clean_mbid(r["mbid"]) for r in part]
                try:
                    d = self.http.get_json("https://api.listenbrainz.org/1/metadata/artist/?artist_mbids=%s&inc=tag"
                                           % ",".join(ids), 1.5, busy_is_local=True, conn_errors_busy=False)
                except NetworkError as e:
                    self.state["last_error"] = str(e)[:200]
                    self.stop_event.wait(900)
                    break
                except ServiceBusy as e:
                    log.info("ListenBrainz is busy (%s): genre batches pause for 5 minutes", e)
                    self.stop_event.wait(300)
                    break
                tags = self._parse_lb_tags(d)
                try:
                    self._save_lb_tags(part, ids, tags)
                except sqlite3.OperationalError as e:
                    log.warning("ListenBrainz genres: couldn't save a batch (%s); trying again later", e)
                    self.stop_event.wait(60)
                    break
                st["done"] += len(part)
                st["pending"] = max(0, st["pending"] - len(part))
            if self.on_update:
                self.on_update()

    @staticmethod
    def _parse_lb_tags(d):
        """mbid -> [tag, ...] most-voted first (real genres before other tags)."""
        out = {}
        items = d if isinstance(d, list) else list(d.values()) if isinstance(d, dict) else []
        for a in items:
            if not isinstance(a, dict):
                continue
            mbid = a.get("artist_mbid") or a.get("mbid")
            tl = (a.get("tag") or {}).get("artist") if isinstance(a.get("tag"), dict) else a.get("tag")
            if not mbid or not isinstance(tl, list):
                continue
            tl = [t for t in tl if isinstance(t, dict) and t.get("tag")]
            tl.sort(key=lambda t: (0 if t.get("genre_mbid") else 1, -(t.get("count") or 0)))
            out[mbid] = [t["tag"] for t in tl[:10]]
        return out

    def _save_lb_tags(self, part, ids, tags):
        now = time.time()

        def w(c):
            for r, mbid in zip(part, ids):
                tl = tags.get(mbid)
                if tl:
                    fam = genre_family(", ".join(tl))
                    fam = "" if fam == "other" else fam
                    c.execute("UPDATE artists SET mb_tags=?, genre_family=CASE WHEN ?!='' THEN ? ELSE genre_family END, "
                              "lb_tags_checked=? WHERE artist_key=?", (", ".join(tl), fam, fam, now, r["artist_key"]))
                    if fam:
                        c.execute("UPDATE tracks SET genre_family=? WHERE artist_key=? AND "
                                  "(genre_family IS NULL OR genre_family='' OR genre_family='other')", (fam, r["artist_key"]))
                else:
                    # nothing on ListenBrainz: look again in a few days
                    c.execute("UPDATE artists SET lb_tags_checked=? WHERE artist_key=?", (self._retry_in(3 * 86400), r["artist_key"]))
        db.write(w)

    def _update_totals(self):
        dz, mb = self.state["dz"], self.state["mb"]
        self.state["running"] = dz["running"] or mb["running"]
        self.state["artists_pending"] = max(dz["pending"], mb["pending"])
        self.state["artists_done"] = dz["done"] + mb["done"]

    def _supervised(self, key, fn, *args):
        """Run a lane forever: if it ever stops on an unexpected error, log it and start it again a minute later."""
        st = self.state[key]
        while not self.stop_event.is_set():
            try:
                st.pop("stopped", None)
                fn(*args)
                return
            except Exception as e:
                st.update(running=False, stopped="stopped by an error, restarting in a minute: %s" % str(e)[:120])
                log.exception("Popularity lane '%s' stopped; restarting it in a minute", key)
                self.stop_event.wait(60)

    def _run(self):
        # with Plex's information on, wait for it (after the first scan on a new install): it fills most gaps
        # without any lookups. Never more than 6 hours.
        if self.settings["plex_info_enabled"] and self.plex_ready is not None:
            self.plex_ready.wait(6 * 3600)
        threading.Thread(target=self._supervised, args=("dz", self._lane, "dz"), name="popularity-deezer", daemon=True).start()
        if self.settings["use_listenbrainz"]:
            threading.Thread(target=self._supervised, args=("lbtags", self._lb_tags_loop), name="popularity-lbtags",
                             daemon=True).start()
        self._supervised("mb", self._lane, "mb")
