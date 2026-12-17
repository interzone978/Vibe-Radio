"""The on-air engine: decodes tracks, crossfades them, encodes MP3 and hands
the bytes to the broadcaster.

Each track is decoded by ffmpeg into raw 44.1 kHz stereo floats. We always
hold back the last few seconds of the current track; when it ends, that tail
is blended with the start of the next track according to a "transition plan"
chosen from how the two songs end and begin.
"""
import collections
import logging
import os
import random
import subprocess
import threading
import time

import numpy as np

import db
from config import ffmpeg_path

log = logging.getLogger("mixer")

SR = 44100
CH = 2
CHUNK = SR // 10            # 100 ms
LEAD_SECONDS = 5.0          # how far ahead of real time we encode (headroom against hiccups)
HOLD_SECONDS = 10.0         # tail kept back for transitions (>= max overlap)
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# ----------------------------------------------------------------------------
# Transition planning
# ----------------------------------------------------------------------------
def plan_transition(a, b, s):
    """a, b: track rows (dicts) or None. Returns dict:
        overlap  - seconds of A's tail that B is mixed over (0 = no overlap)
        a_fade   - fade-out length applied to the very end of A
        b_delay  - seconds into the overlap at which B starts
        b_fade   - fade-in length for B
        gap      - silence inserted between A and B (only when overlap == 0)
        kind     - description for the log
    """
    std = s["standard_overlap_seconds"]
    mx = s["max_overlap_seconds"]
    a_end = (a or {}).get("end_type") or "unknown"
    b_start = (b or {}).get("start_type") or "unknown"
    fade_len = (a or {}).get("fade_len") or std

    # Station IDs always play whole: never faded, never mixed under the next song.
    if a and a.get("is_id"):
        return dict(overlap=0, a_fade=0, b_delay=0, gap=0.0, b_fade=0.02 if b_start == "cold" else 1.0,
                    kind="station ID played in full, then the song")
    if b and b.get("is_id"):
        if a_end == "fade":
            ov = min(1.5, max(0.5, fade_len * 0.3))      # over the very end of the song's fade-out, like a DJ
            return dict(overlap=ov, a_fade=ov, b_delay=0, b_fade=0, gap=0.0, kind="station ID over the end of the fade")
        return dict(overlap=0, a_fade=0.03, b_delay=0, b_fade=0, gap=0.15, kind="song ends, then the station ID")

    # Energy at the junction, after leveling
    def lvl(row, which):
        if not row or row.get(which + "_db") is None or row.get("loudness") is None:
            return None
        gain = max(-s["max_gain_db"] - 6, min(s["max_gain_db"], s["target_loudness_db"] - row["loudness"]))
        return row[which + "_db"] + gain

    la, lb = lvl(a, "out"), lvl(b, "in")
    jump = (lb - la) if (la is not None and lb is not None) else 0.0

    if a_end == "fade":
        ov = min(mx, max(std, fade_len))
        if b_start == "cold":
            p = dict(overlap=ov, a_fade=ov * 0.6, b_delay=ov * 0.7, b_fade=0.05, kind="fade-out into cold open")
        else:
            p = dict(overlap=ov, a_fade=ov * 0.6, b_delay=ov * 0.35, b_fade=min(2.5, ov * 0.5), kind="fade-out into build")
    elif a_end == "cold":
        if b_start == "cold":
            p = dict(overlap=0, a_fade=0.03, b_delay=0, b_fade=0.02, gap=s["cold_gap_seconds"], kind="hard stop, clean gap")
        else:
            ov = min(mx, 2.0)
            p = dict(overlap=ov, a_fade=0.3, b_delay=0, b_fade=1.5, kind="hard stop over soft intro")
    elif a_end == "decay":
        ov = min(mx, max(std, 3.0))
        if b_start == "cold":
            p = dict(overlap=ov, a_fade=ov, b_delay=ov * 0.75, b_fade=0.05, kind="ring-out into cold open")
        else:
            p = dict(overlap=ov, a_fade=ov, b_delay=ov * 0.3, b_fade=2.0, kind="ring-out into build")
    else:  # unanalyzed: plain crossfade
        ov = min(mx, std)
        p = dict(overlap=ov, a_fade=ov, b_delay=0, b_fade=min(1.5, ov), kind="standard crossfade")

    # Big loudness jumps: let the quiet side breathe.
    if p["overlap"] > 0 and jump > 8:          # B much louder -> start it later
        p["b_delay"] = max(p["b_delay"], p["overlap"] * 0.8)
        p["a_fade"] = max(p["a_fade"], p["overlap"] * 0.9)
    elif p["overlap"] > 0 and jump < -8:       # A much louder -> duck A sooner
        p["a_fade"] = p["overlap"]
    p.setdefault("gap", 0.0)
    p["b_delay"] = min(p["b_delay"], max(0.0, p["overlap"] - 0.05))
    return p


def _fade_curve(n, fade_in):
    x = np.linspace(0, 1, n, endpoint=False, dtype=np.float32) if n > 0 else np.zeros(0, np.float32)
    return np.sin(x * np.pi / 2) if fade_in else np.cos(x * np.pi / 2)


def _soft_limit(x, knee=0.89):
    a = np.abs(x)
    over = a > knee
    if over.any():
        x = x.copy()
        x[over] = np.sign(x[over]) * (knee + (1 - knee) * np.tanh((a[over] - knee) / (1 - knee)))
    return x


# ----------------------------------------------------------------------------
# Decoding
# ----------------------------------------------------------------------------
class TrackReader:
    def __init__(self, row, gain_db):
        self.row = row
        self.gain = np.float32(10 ** (gain_db / 20))
        cue_in = row.get("cue_in") or 0.0
        cue_out = row.get("cue_out")
        cmd = [ffmpeg_path(), "-nostdin", "-hide_banner", "-loglevel", "error"]
        if cue_in > 0.01:
            cmd += ["-ss", "%.3f" % cue_in]
        cmd += ["-i", row["path"], "-map", "0:a:0"]
        if cue_out and cue_out > cue_in + 1:
            cmd += ["-t", "%.3f" % (cue_out - cue_in)]
        cmd += ["-ac", str(CH), "-ar", str(SR), "-f", "f32le", "pipe:1"]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                     creationflags=CREATE_NO_WINDOW, bufsize=0)
        self.eof = False
        self.frames_read = 0
        self._partial = b""

    def read(self, nframes):
        """Return up to nframes x 2 float32 array (shorter or empty at end)."""
        if self.eof:
            return np.zeros((0, CH), np.float32)
        need = nframes * CH * 4 - len(self._partial)
        parts = [self._partial]
        while need > 0:
            b = self.proc.stdout.read(need)
            if not b:
                self.eof = True
                break
            parts.append(b)
            need -= len(b)
        data = b"".join(parts)
        usable = len(data) - (len(data) % (CH * 4))
        self._partial = data[usable:]
        arr = np.frombuffer(data[:usable], dtype=np.float32).reshape(-1, CH) * self.gain
        self.frames_read += len(arr)
        return arr

    def close(self):
        try:
            self.proc.kill()
        except Exception:
            pass
        try:
            self.proc.stdout.close()
            self.proc.wait(timeout=2)
        except Exception:
            pass


# ----------------------------------------------------------------------------
# Broadcasting
# ----------------------------------------------------------------------------
ACTIVE_SECONDS = 20   # a listener counts only if audio reached them this recently


class ListenerQueue(collections.deque):
    """A listener's pending audio. Compared/hashed by identity, so it can live in a set."""
    __hash__ = object.__hash__

    def __init__(self):
        super().__init__()
        self.last_ok = time.time()      # last time audio was successfully handed to this listener
        self.client = id(self)          # who is listening (address + browser); set by the web server

    def __eq__(self, other):
        return self is other


def connected_next(a_row, b_row):
    """b_row continues a connected set started by a_row (never split by signing off)."""
    return bool(a_row and b_row and a_row.get("pair_next") is not None and a_row["pair_next"] == b_row.get("id"))


class Broadcaster:
    """Fan-out of encoded MP3 bytes to connected listeners."""

    def __init__(self, bitrate_kbps):
        self.lock = threading.Lock()
        self.listeners = set()
        self.burst = collections.deque()
        self.burst_bytes = 0
        self.burst_limit = int(bitrate_kbps * 1000 / 8 * 2.5)  # ~2.5 s for a fast start

    def push(self, data):
        with self.lock:
            self.burst.append(data)
            self.burst_bytes += len(data)
            while self.burst_bytes > self.burst_limit and len(self.burst) > 1:
                self.burst_bytes -= len(self.burst.popleft())
            dead = []
            for q in self.listeners:
                if len(q) > 400:            # listener can't keep up
                    dead.append(q)
                else:
                    q.append(data)
            for q in dead:
                self.listeners.discard(q)
                q.append(None)

    def subscribe(self):
        q = ListenerQueue()
        with self.lock:
            q.extend(self.burst)
            self.listeners.add(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.listeners.discard(q)

    def count(self):
        """Listeners actually receiving audio right now (paused or vanished players drop off within ~10 s)."""
        cutoff = time.time() - ACTIVE_SECONDS
        with self.lock:
            # one player that opened several connections (browsers sometimes reconnect) counts once
            return len({q.client for q in self.listeners if q.last_ok >= cutoff})

    def connections(self):
        with self.lock:
            return len(self.listeners)

    def disconnect_all(self):
        """Off the air: every listener's stream ends (players show it as stopped)."""
        with self.lock:
            for q in self.listeners:
                q.append(None)
            self.listeners.clear()
            self.burst.clear()
            self.burst_bytes = 0


# ----------------------------------------------------------------------------
# The engine
# ----------------------------------------------------------------------------
TRACK_COLS = ("id, path, artist, artist_key, album, album_key, title, year, duration, analyzed, loudness, "
              "cue_in, cue_out, start_type, end_type, fade_len, in_db, out_db")
LINEUP_SIZE = 5
INFO_KEYS = ("id", "artist", "artist_key", "album", "album_key", "title", "year", "duration", "reason", "is_new", "pair_next")


def _info(row):
    return {k: row.get(k) for k in INFO_KEYS}


AUDIO_EXTS = (".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wav", ".wma", ".aac")


def load_track(track_id, keep_connected=True):
    conn = db.connect()
    r = conn.execute("SELECT %s FROM tracks WHERE id=?" % TRACK_COLS, (track_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    if d["analyzed"] != 1:
        for k in ("cue_in", "cue_out", "start_type", "end_type", "fade_len", "in_db", "out_db", "loudness"):
            d[k] = None
    d["pair_next"] = None
    if keep_connected:
        p = conn.execute("SELECT second_id FROM pairs WHERE first_id=? AND enabled=1", (track_id,)).fetchone()
        if p:
            d["pair_next"] = p["second_id"]
            d["cue_out"] = None          # play right to the end of the file
    return d


_CLIP_CACHE = {}


def clip_row(path, artist, title, kind="id"):
    """A short clip (station ID or show clip) as a row the mixer can play. Always played whole."""
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return None
    info = _CLIP_CACHE.get(key)
    if info is None:
        info = {"cue_in": None, "cue_out": None, "loudness": None, "start_type": "build", "end_type": "decay",
                "fade_len": 1.0, "in_db": None, "out_db": None, "length": 10.0}
        try:
            from analyzer import analyze_array, decode_mono, SR as ASR
            x = decode_mono(path, ffmpeg_path())
            a = analyze_array(x)
            info.update({k: a[k] for k in info if k in a})
            info["length"] = len(x) / ASR
        except Exception as e:
            log.debug("Clip not analyzed (%s): %s", path, e)
        _CLIP_CACHE[key] = info
    row = dict(info, id=None, is_id=True, clip_kind=kind, path=path, artist=artist, title=title,
               album=None, year=None, duration=None, pair_next=None)
    row["cue_out"] = None          # play right to the end of the file (a clip's last note or echo is never trimmed)
    row["length"] = max(0.0, info["length"] - (info.get("cue_in") or 0))
    return row


def play_length(row):
    """Seconds a row plays on air (estimate)."""
    if row is None:
        return 0.0
    if row.get("length"):
        return float(row["length"])
    co, ci, du = row.get("cue_out"), row.get("cue_in") or 0, row.get("duration") or 0
    return float((co - ci) if co else du) or 210.0


class StationIDs:
    """Short clips played between songs every so often. Missing/empty folder = no IDs."""

    def __init__(self, settings):
        self.settings = settings
        self.last = None

    def files(self):
        folder = self.settings.path_setting("station_id_folder")
        try:
            return sorted(os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(AUDIO_EXTS))
        except OSError:
            return []

    def pick(self):
        files = self.files()
        if not files:
            return None
        choices = [f for f in files if f != self.last] or files
        path = random.choice(choices)
        self.last = path
        return clip_row(path, self.settings["station_name"], "Station ID")


class Mixer:
    def __init__(self, settings, picker, broadcaster, on_pick=None):
        self.settings = settings
        self.picker = picker
        self.bc = broadcaster
        self.on_pick = on_pick
        self.last_emit = None
        self.ids = StationIDs(settings)
        self.stop_event = threading.Event()
        self.skip_event = threading.Event()
        self.lock = threading.Lock()
        self.timeline = collections.deque(maxlen=200)  # (air_time, track dict)
        self.skip_ts = 0.0
        # Line-up: `locked` = the next song once it's being prepared (~20 s before it starts);
        # `lineup` = the planned songs after it, each chosen to segue from the one before.
        self.lineup_lock = threading.RLock()
        self.lineup = []
        self.locked = None
        self.current_id = None
        self.why = collections.OrderedDict()     # track id -> "Why this song?" details (line-up + last songs played)
        self.cur_row, self.cur_air, self.cur_show_id = None, None, None
        self.clip_on_air = None                  # (start, end, label) while a show clip plays
        self.hours = None                        # StationHours (set by the app)
        self.off_air = False
        self.skip_on_start = set()
        self.gen = 0                        # bumped on every re-plan, so stale background picks are discarded
        self.plan_event = threading.Event()
        self.planner = threading.Thread(target=self._plan_loop, name="planner", daemon=True)
        self.encoder = None
        self.frames_out = 0
        self.t_start = None
        self.thread = threading.Thread(target=self._run_forever, name="mixer", daemon=True)

    # --- public API
    def start(self):
        self.planner.start()
        self.thread.start()

    def skip(self):
        self.skip_ts = time.time()
        self.skip_event.set()

    def now_playing(self):
        now = time.time()
        with self.lock:
            items = list(self.timeline)
        aired = [(t, r) for t, r in items if t <= now]
        cur = aired[-1] if aired else None
        recent = [dict(r, started=t) for t, r in reversed(aired[:-1])]
        return (dict(cur[1], started=cur[0]) if cur else None), recent

    def next_up(self):
        """The song lined up after the current one (only known ~20 s before the switch)."""
        with self.lock:
            items = list(self.timeline)
        future = [r for t, r in items if t > time.time()]
        if future:
            return future[0]
        with self.lineup_lock:
            nxt = self.locked or (self.lineup[0] if self.lineup else None)
        return _info(nxt) if nxt and not nxt.get("is_id") else None

    # --- internals
    def _gain(self, row):
        s = self.settings
        if row.get("loudness") is None:
            return -3.0  # unanalyzed: modest trim so it doesn't stick out
        return max(-s["max_gain_db"] - 6, min(s["max_gain_db"], s["target_loudness_db"] - row["loudness"]))

    def _start_encoder(self):
        kbps = self.settings["bitrate_kbps"]
        cmd = [ffmpeg_path(), "-nostdin", "-hide_banner", "-loglevel", "error",
               "-f", "f32le", "-ar", str(SR), "-ac", str(CH), "-i", "pipe:0",
               "-c:a", "libmp3lame", "-b:a", "%dk" % kbps, "-flush_packets", "1", "-f", "mp3", "pipe:1"]
        self.encoder = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        creationflags=CREATE_NO_WINDOW, bufsize=0)

        def pump(proc):
            while True:
                b = proc.stdout.read(4096)
                if not b:
                    break
                self.bc.push(b)
            err = proc.stderr.read().decode("utf-8", "replace").strip()
            if err:
                log.error("Encoder stopped: %s", err[:500])

        threading.Thread(target=pump, args=(self.encoder,), name="encoder-pump", daemon=True).start()

    def _emit(self, pcm):
        """Send PCM to the encoder, pacing to real time."""
        if len(pcm) == 0:
            return
        pcm = _soft_limit(np.ascontiguousarray(pcm, dtype=np.float32))
        self.encoder.stdin.write(pcm.tobytes())
        self.last_emit = time.time()
        self.frames_out += len(pcm)
        ahead = self.frames_out / SR - (time.time() - self.t_start)
        if ahead > LEAD_SECONDS:
            time.sleep(ahead - LEAD_SECONDS)
        elif ahead < -5:
            # we fell behind (PC was busy/asleep): re-anchor the clock
            self.t_start = time.time() - self.frames_out / SR

    def _air_time(self, extra_frames=0):
        return self.t_start + (self.frames_out + extra_frames) / SR

    def _go_on_air(self, row, at):
        self.cur_row, self.cur_air = row, at
        if row.get("is_id"):
            if row.get("clip_kind") == "show":
                log.info("Show clip: %s (%s)", row["title"], os.path.basename(row["path"]))
                self.clip_on_air = (at, at + play_length(row), row["title"])
            else:
                log.info("Station ID: %s", os.path.basename(row["path"]))
            return
        self.clip_on_air = None
        self.cur_show_id = row.get("show_id")
        info = {k: row.get(k) for k in ("id", "artist", "title", "album", "year", "duration", "reason", "is_new")}
        info["length"] = round(play_length(row), 1)      # how long it plays on air (for the progress bar)
        track_id, akey, alkey = row["id"], row["artist_key"], row["album_key"]
        with self.lock:
            self.timeline.append((at, info))
        with self.lineup_lock:
            if self.locked and self.locked.get("id") == row["id"]:
                self.locked = None
            self.current_id = row["id"]
            if row["id"] in self.skip_on_start:
                # skipped from the line-up while it was already being prepared: fade it out right away
                self.skip_on_start.discard(row["id"])
                self.skip_ts = at + 0.5
                self.skip_event.set()
        self.picker.mark_started(row["id"])
        rid = row.get("request_id")
        if rid:
            db.writer().submit(lambda c: c.execute("UPDATE requests SET status='played', played_ts=? "
                                                   "WHERE id=? AND status IN ('lined_up','approved')",
                                                   (at, rid)), "request played")
        # The audio engine never waits on the database: the play is saved in the background.
        db.writer().submit(lambda c: c.execute("INSERT INTO plays (track_id, artist_key, album_key, started) "
                                               "VALUES (?,?,?,?)", (track_id, akey, alkey, at)), "play history")
        self.plan_event.set()

    # ------------------------------------------------------------------ line-up
    def _pick_row(self, prev_id, allow_pair=True, at=None, fit=None):
        """Ask the picker for a song to follow prev_id; returns a loaded row or None."""
        keep = self.settings["keep_connected"]
        for _ in range(20):
            tid = self.picker.pick(prev_id, allow_pair=allow_pair, at=at, fit=fit)
            if tid is None:
                return None
            reason, rid = self.picker.last_reason, self.picker.last_request_id
            row = load_track(tid, keep)
            if row and os.path.exists(row["path"]):
                row.update(reason=reason, is_new=self.picker.is_new(tid), request_id=rid,
                           queued=(reason == "queued by admin"), show_id=(self.picker.last_show or {}).get("id"),
                           planned_at=at)
                self._remember_why(tid, prev_id, row)
                if self.on_pick:
                    try:
                        self.on_pick(row)
                    except Exception:
                        log.exception("on_pick failed")
                return row
            log.warning("Picked track is missing on disk: %s", row["path"] if row else tid)
            self.picker.release([{"id": tid}])
            if row:
                db.writer().submit(lambda c, t=tid: c.execute("UPDATE tracks SET missing=1 WHERE id=?", (t,)), "missing file")
                self.picker.request_reload()
            allow_pair = False
        return None

    def _remember_why(self, tid, prev_id, row):
        try:
            d = dict(self.picker.last_detail or {"kind": "unknown"})
            prev = load_track(prev_id, False) if prev_id is not None else None
            if prev:
                d["join_kind"] = plan_transition(prev, row, self.settings).get("kind")
                d["prev"] = {"artist": prev.get("artist"), "title": prev.get("title")}
            d["reason"] = row.get("reason")
            self.why[tid] = d
            self.why.move_to_end(tid)
            while len(self.why) > 40:
                self.why.popitem(last=False)
        except Exception:
            log.exception("Couldn't keep the details for 'Why this song?'")

    # The line-up is planned by a background thread, so slow picks or song-list reloads never
    # touch the audio. The audio engine only ever takes the next song off the ready list.
    def _plan_prev(self):
        if self.lineup:
            return self.lineup[-1]["id"]
        if self.locked and not self.locked.get("is_id"):
            return self.locked["id"]
        return self.current_id

    def _plan_loop(self):
        while True:
            self.plan_event.wait(15)
            self.plan_event.clear()
            try:
                self._fill_lineup_now()
            except Exception:
                log.exception("Planning the line-up failed")

    # ---- timing: when each planned song will start, so shows start and end on the minute
    def _estimate(self):
        """[(row, expected start)] for the locked song and the line-up, plus when the next song would start
        and the row it would follow. Must be called with lineup_lock held."""
        s = self.settings
        cur = self.cur_row
        t = (self.cur_air or time.time()) + play_length(cur)
        t = max(t, time.time())
        prev, out = cur, []
        for r in list(getattr(self, "_after", [])) + ([self.locked] if self.locked else []) + list(self.lineup):
            if prev is not None and not prev.get("is_id"):
                t -= plan_transition(prev, r, s).get("overlap", 0) if not r.get("before_clips") else 0
            for c in r.get("before_clips") or []:
                t += play_length(c)
            out.append((r, t))
            t += play_length(r)
            prev = r
        if prev is not None and not prev.get("is_id"):
            t -= min(s["standard_overlap_seconds"], 4) * 0.5       # the next join's overlap, roughly
        return out, t, prev

    def _show_clip(self, show, which):
        name = (show or {}).get("open_clip" if which == "open" else "close_clip")
        if not name:
            return None
        path = os.path.join(self.settings.path_setting("show_clip_folder"), os.path.basename(name))
        if not os.path.isfile(path):
            log.warning("Show clip not found: %s", path)
            return None
        return clip_row(path, self.settings["station_name"], "%s · %s" % (show["name"], "opening" if which == "open" else "closing"),
                        kind="show")

    def _plan_next(self, prev_id):
        """Pick the next song for the line-up, knowing when it will play. Returns the row or None."""
        with self.lineup_lock:
            _, t_next, prev_row = self._estimate()
            prev_show = (prev_row or {}).get("show_id") if prev_row is not self.cur_row else self.cur_show_id
        p = self.picker
        at, fit, filler = t_next, None, None
        hours = self.hours
        if hours is not None:
            if hours.is_off(t_next) or self.off_air:
                return None                                   # off the air then: nothing more to plan
            off_b = hours.next_off_start(t_next, t_next + 15 * 60)
            show_b = p.show_changes(t_next - 1, t_next + 15 * 60)
            if off_b and (not show_b or off_b <= show_b[0][0]):
                sign_off = self._sign_clip("off")
                target = off_b - (play_length(sign_off) if sign_off else 0)
                left = target - t_next
                if left <= 90:
                    # a short song that ends right on the minute, if there is one; else that's the last song
                    row = self._pick_row(prev_id, at=t_next, fit=left) if left > 20 else None
                    if row is not None and left <= play_length(row) <= left + 55:
                        return row
                    if row is not None:
                        self.picker.release([row])
                    return None
                return self._pick_row(prev_id, at=t_next, fit=left)
        changes = p.show_changes(t_next - 1, t_next + 15 * 60)
        if changes:
            b, old, new = changes[0]
            close = self._show_clip(old, "close") if old else None
            target = b - (play_length(close) if close else 0)     # the old show's closing clip ends as the new one starts
            left = target - t_next
            if left <= 90:
                # only a short gap is left: a short song that ends right on the minute, if there is one
                row = self._pick_row(prev_id, at=t_next, fit=left) if left > 20 else None
                if row is not None and left <= play_length(row) <= left + 55:
                    return row
                if row is not None:
                    self.picker.release([row])
                # otherwise the next song belongs to the new show (a station ID may fill part of the gap)
                at = b
                if left > 3 and self.settings["station_ids_enabled"]:
                    filler = self.ids.pick()
            else:
                fit = left
        row = self._pick_row(prev_id, at=at, fit=fit)
        if row is None:
            return None
        if filler is not None:
            filler = dict(filler)
        # a show change between the previous song and this one: closing clip, then opening clip
        new_id = row.get("show_id")
        if new_id != prev_show:
            clips = []
            if prev_show:
                c = self._show_clip(p.show_by_id(prev_show), "close")
                if c:
                    clips.append(c)
            if new_id:
                c = self._show_clip(p.show_by_id(new_id), "open")
                if c:
                    clips.append(c)
            if filler is not None:
                clips.insert(0, filler)
            if clips:
                row["before_clips"] = clips
        elif filler is not None:
            row["before_clips"] = [filler]
        return row

    def _sign_clip(self, which):
        """The sign-off ('off') or sign-on ('on') clip chosen on the Shows tab, as a playable row (or None)."""
        try:
            name = db.get_meta(db.connect(), "signoff_clip" if which == "off" else "signon_clip")
        except Exception:
            name = None
        if not name:
            return None
        path = os.path.join(self.settings.path_setting("show_clip_folder"), os.path.basename(name))
        if not os.path.isfile(path):
            log.warning("Sign-%s clip not found: %s", which, path)
            return None
        return clip_row(path, self.settings["station_name"], "Signing off" if which == "off" else "Signing on", kind="show")

    def _play_whole(self, row):
        """Play a clip from start to end, nothing mixed in."""
        r = TrackReader(row, self._gain(row))
        self._go_on_air(row, self._air_time())
        try:
            while not self.stop_event.is_set():
                c = r.read(CHUNK)
                if len(c) == 0:
                    break
                self._emit(c)
        finally:
            r.close()

    def _off_air_break(self, tail, sign_off=True):
        """Sign off: the end of the last song, the sign-off clip, then quiet until the on time. Then sign on."""
        if sign_off:
            self._emit(tail)
            clip = self._sign_clip("off")
            if clip:
                log.info("Transition (song ends, then the sign-off clip)")
                self._play_whole(clip)
            self._emit(np.zeros((int(SR * 1.5), CH), np.float32))
        # let the last of the audio reach the listeners before hanging up
        wait = self._air_time() - time.time()
        if wait > 0:
            self.stop_event.wait(min(wait, LEAD_SECONDS + 2))
        self.off_air = True
        self.clip_on_air = None
        with self.lineup_lock:
            dropped, self.lineup, self.locked = list(self.lineup), [], None
            self.gen += 1
        self.picker.release(dropped)
        self.bc.disconnect_all()
        h = self.hours
        now = time.time()
        # signed off a little early (no song fitted the last minute): stay off from now until the on time
        off_start = h.next_off_start(now, now + 5 * 60) if h else None
        back = h.next_change(off_start, 9 * 86400) if h and off_start else None
        log.info("Off the air%s", (" until " + time.strftime("%a %H:%M", time.localtime(back))) if back else " (until it's put back on)")
        while not self.stop_event.is_set() and h is not None and \
                ((off_start and time.time() < off_start and not (h.override and h.override[0] == "on")) or h.is_off()):
            self.stop_event.wait(5)
        self.off_air = False
        if self.stop_event.is_set():
            return
        log.info("Back on the air")
        self.frames_out = 0
        self.t_start = time.time()
        self.cur_row, self.cur_air = None, time.time()
        clip = self._sign_clip("on")
        if clip:
            self._play_whole(clip)
        self.fill_lineup()

    def check_schedule(self):
        """Backup for drifting times: a planned song that now falls in a different show is planned again."""
        p = self.picker
        with self.lineup_lock:
            est, _, _ = self._estimate()
            est = est[len(est) - len(self.lineup):] if self.lineup else []
            bad = None
            for i, (r, t) in enumerate(est):
                # a little leeway: songs are fitted to land up to a minute either side of a show change
                ok = {(p.active_show(x) or {}).get("id") for x in (t - 30, t, t + 90)}
                if r.get("show_id") not in ok:
                    bad = i
                    break
        if bad is not None:
            log.info("Show times shifted: planning the line-up again from song %d", bad + 1)
            self.replan(bad)

    def _fill_lineup_now(self):
        for _ in range(LINEUP_SIZE * 3):
            with self.lineup_lock:
                if len(self.lineup) >= LINEUP_SIZE:
                    return
                gen, prev = self.gen, self._plan_prev()
            row = self._plan_next(prev)                  # slow part: no lock held
            if row is None:
                return
            with self.lineup_lock:
                if gen == self.gen and len(self.lineup) < LINEUP_SIZE and self._plan_prev() == prev:
                    self.lineup.append(row)
                    continue
            self.picker.release([row])                    # the line-up changed meanwhile: plan again

    def fill_lineup(self):
        self.plan_event.set()

    def replan(self, from_index=0):
        """Re-choose the line-up from this position on (after a skip, ban, request or settings change)."""
        with self.lineup_lock:
            self.gen += 1
            from_index = max(0, min(from_index, len(self.lineup)))
            dropped, self.lineup = self.lineup[from_index:], self.lineup[:from_index]
        self.picker.release(dropped)
        self.plan_event.set()

    def insert_at(self, track_id, position):
        """Put a song into the line-up. position = how many of the songs shown on the admin page come
        before it (the song that's already starting can't be moved, so it always stays first).
        The songs after it are planned again so the segues fit around it. Returns the song's place (1 = next)."""
        with self.lineup_lock:
            self.gen += 1
            starting = 1 if (self.locked and not self.locked.get("is_id")) else 0
            cut = max(0, min(int(position) - starting, len(self.lineup)))
            dropped, self.lineup = self.lineup[cut:], self.lineup[:cut]
            place = cut + starting + 1
        self.picker.release(dropped)
        with self.picker.lock:
            self.picker.queue.insert(0, int(track_id))
        self.plan_event.set()
        return place

    def take_next(self, current_id, allow_pair=True):
        """The audio engine needs the next song (~20 s before the current one ends): take it off the list."""
        dropped, gone = [], []
        with self.lineup_lock:
            if not allow_pair and self.lineup and self.lineup[0]["id"] == self._pair_next_of(current_id):
                # skipping a song also skips the rest of its connected set
                self.gen += 1
                dropped, self.lineup = self.lineup, []
            while self.lineup:
                row = self.lineup.pop(0)
                if os.path.exists(row["path"]):
                    self.locked = row
                    break
                gone.append(row)
            else:
                self.locked = None
            locked = self.locked
        if dropped or gone:
            self.picker.release(dropped + gone)
        for row in gone:
            log.warning("Lined-up track is missing on disk: %s", row["path"])
            tid = row["id"]
            db.writer().submit(lambda c, t=tid: c.execute("UPDATE tracks SET missing=1 WHERE id=?", (t,)), "missing file")
            self.picker.request_reload()
        if locked is None:
            # nothing planned yet (first song, or everything was skipped): pick right now
            locked = self._pick_row(current_id, allow_pair=allow_pair)
            if locked is not None:
                locked["unplanned"] = True
            with self.lineup_lock:
                self.locked = locked
        self.plan_event.set()
        return locked

    def _pair_next_of(self, track_id):
        if not self.settings["keep_connected"] or track_id is None:
            return None
        r = db.connect().execute("SELECT second_id FROM pairs WHERE first_id=? AND enabled=1", (track_id,)).fetchone()
        return r["second_id"] if r else None

    def get_lineup(self):
        """For the admin page: the locked next song (if any) followed by the planned ones."""
        with self.lineup_lock:
            eta = {id(r): t for r, t in self._estimate()[0]}
            extra = lambda r: {"eta": eta.get(id(r)), "clips": [c["title"] for c in r.get("before_clips") or []]}
            out = []
            if self.locked and not self.locked.get("is_id"):
                out.append(dict(_info(self.locked), locked=True, skip_pending=self.locked["id"] in self.skip_on_start,
                                **extra(self.locked)))
            out += [dict(_info(r), locked=False, **extra(r)) for r in self.lineup]
            return out

    def lineup_remove(self, track_id=None, artist_key=None, album_key=None):
        """Skip a planned song (or every planned song by an artist / from an album). Returns a short message."""
        def hit(r):
            return r and (r.get("id") == track_id or (artist_key and r.get("artist_key") == artist_key) or
                          (album_key and r.get("album_key") == album_key))
        with self.lineup_lock:
            msg = "Removed from the line-up."
            # a listener request taken out of the line-up counts as rejected: it won't come back
            rejected = [r["request_id"] for r in [self.locked] + self.lineup if hit(r) and r.get("request_id")]
            if rejected:
                db.writer().submit(lambda c: c.executemany(
                    "UPDATE requests SET status='rejected', note='removed from the line-up' WHERE id=?",
                    [(q,) for q in rejected]), "rejected request")
            if hit(self.locked):
                self.skip_on_start.add(self.locked["id"])
                msg = "That song is already starting; it will be skipped as soon as it begins."
                # the locked song's connected partner goes too
                partner = self.locked.get("pair_next")
                if partner and self.lineup and self.lineup[0]["id"] == partner:
                    self.picker.avoid(partner)
                    self.replan(0)
            idx = None
            for i, r in enumerate(self.lineup):
                if r["id"] == track_id or (artist_key and r.get("artist_key") == artist_key) or \
                        (album_key and r.get("album_key") == album_key):
                    idx = i
                    break
            if idx is not None:
                # removing the second half of connected tracks removes the whole set
                while idx > 0 and self.lineup[idx - 1].get("pair_next") == self.lineup[idx]["id"]:
                    idx -= 1
                for r in self.lineup[idx:]:
                    if r["id"] == track_id or (artist_key and r.get("artist_key") == artist_key) or \
                        (album_key and r.get("album_key") == album_key):
                        self.picker.avoid(r["id"])
                # every part of the removed connected set stays out of the re-plan
                j = idx
                self.picker.avoid(self.lineup[j]["id"])
                while j + 1 < len(self.lineup) and self.lineup[j].get("pair_next") == self.lineup[j + 1]["id"]:
                    j += 1
                    self.picker.avoid(self.lineup[j]["id"])
                self.replan(idx)
            elif msg == "Removed from the line-up.":
                msg = "That song is no longer in the line-up."
            return msg

    def _run_forever(self):
        while not self.stop_event.is_set():
            try:
                self._run()
            except Exception:
                log.exception("Mixer crashed; restarting in 5 s")
                time.sleep(5)

    def _id_interval(self):
        n = self.settings["station_id_every"]
        return random.randint(n, n + max(1, n // 2))

    def _run(self):
        self._start_encoder()
        self.frames_out = 0
        self.t_start = time.time()
        if self.hours is not None and self.hours.is_off():
            self._off_air_break(None, sign_off=False)        # started during off hours: wait for the on time
        a_row = None
        while a_row is None and not self.stop_event.is_set():
            a_row = self._pick_row(None)
            if a_row is None:
                log.info("Library is empty - waiting for the scan to find music")
                self._emit(np.zeros((SR, CH), np.float32))
        a_gain = self._gain(a_row)
        a = TrackReader(a_row, a_gain)
        a_air = self._air_time()
        self._go_on_air(a_row, a_air)
        self.fill_lineup()
        log.info("On air: %s - %s", a_row["artist"], a_row["title"])
        b_row = None
        self._after = after = []        # what plays after a station ID or show clip (seen by the timing estimate)
        a_fadein = None                 # (curve position, total frames) carried over from transition
        songs_since_id, id_due = 0, self._id_interval()

        while not self.stop_event.is_set():
            hold = collections.deque()
            held = 0
            hold_max = int(HOLD_SECONDS * SR)
            skipped = False
            # play A, keeping its last HOLD_SECONDS back
            while True:
                if self.encoder.poll() is not None:
                    raise RuntimeError("encoder exited")
                if self.skip_event.is_set():
                    # The audio we're preparing is a few seconds ahead of what listeners hear. A skip pressed
                    # before this song was audible was meant for the previous one (already ending): ignore it.
                    meant_for_this = self.skip_ts >= a_air - 1.0
                    if meant_for_this or time.time() > a_air + 30:
                        self.skip_event.clear()
                    if meant_for_this and not a_row.get("is_id"):   # a skip during a short station ID is ignored
                        skipped = True
                        break
                chunk = a.read(CHUNK)
                if len(chunk) == 0:
                    break
                if a_fadein is not None:
                    pos, total = a_fadein
                    n = min(len(chunk), total - pos)
                    if n > 0:
                        x = np.linspace(pos / total, (pos + n) / total, n, endpoint=False, dtype=np.float32)
                        chunk = chunk.copy()
                        chunk[:n] *= np.sin(x * np.pi / 2)[:, None]
                        pos += n
                    a_fadein = (pos, total) if pos < total else None
                hold.append(chunk)
                held += len(chunk)
                while held - len(hold[0]) >= hold_max:
                    c = hold.popleft()
                    held -= len(c)
                    self._emit(c)
                # choose the next song ~20 s before the end (or at the end)
                if b_row is None and a_row.get("cue_out") and \
                        a.frames_read / SR > (a_row["cue_out"] - (a_row["cue_in"] or 0)) - 20:
                    b_row = self.take_next(a_row["id"])
            tail = np.concatenate(list(hold)) if hold else np.zeros((0, CH), np.float32)
            if skipped:
                n = int(self.settings["skip_fade_seconds"] * SR)
                extra = [tail]
                while sum(len(e) for e in extra) < n:
                    c = a.read(CHUNK)
                    if len(c) == 0:
                        break
                    extra.append(c)
                tail = np.concatenate(extra)[:n]
                if b_row is not None and a_row.get("pair_next") == b_row.get("id"):
                    # skipping also skips the rest of a connected set
                    with self.lineup_lock:
                        self.picker.release([b_row])
                        self.locked = None
                    b_row = None
            a.close()
            # station hours: time to sign off?
            if self.hours is not None and not connected_next(a_row, b_row):
                t_end = self._air_time() + len(tail) / SR
                off_clip = self._sign_clip("off")
                clip_len = play_length(off_clip) if off_clip else 0
                planned = b_row is not None and not b_row.get("unplanned")
                # sign off at the off time; up to 90 s early only when no song was planned to fill that last stretch
                if self.hours.is_off(t_end + clip_len + 5) or (not planned and self.hours.is_off(t_end + clip_len + 90)):
                    if b_row is not None and b_row.get("id") is not None:
                        with self.lineup_lock:
                            self.picker.release([b_row])
                            self.locked = None
                    after.clear()
                    self._off_air_break(tail)
                    if self.stop_event.is_set():
                        return
                    a_row = None
                    while a_row is None and not self.stop_event.is_set():
                        a_row = self.take_next(None)
                    if a_row is None:
                        return
                    a_gain = self._gain(a_row)
                    a = TrackReader(a_row, a_gain)
                    a_air = self._air_time()
                    self._go_on_air(a_row, a_air)
                    b_row, a_fadein = None, None
                    continue
            if b_row is None:
                b_row = self.take_next(a_row["id"], allow_pair=not skipped)
            if b_row is None:
                raise RuntimeError("no next track available")

            connected = (not skipped and a_row.get("pair_next") is not None and a_row["pair_next"] == b_row.get("id"))

            # show clips (and a gap-filling station ID) planned before this song
            clips = b_row.pop("before_clips", None) if not connected else None
            if clips:
                after[:0] = clips[1:] + [b_row]
                b_row = clips[0]
                songs_since_id, id_due = 0, self._id_interval()
            # station ID between songs (never inside connected tracks)
            elif (not connected and not skipped and not a_row.get("is_id") and not b_row.get("is_id")
                    and self.settings["station_ids_enabled"] and songs_since_id >= id_due):
                id_row = self.ids.pick()
                if id_row:
                    after.insert(0, b_row)
                    b_row = id_row
                songs_since_id, id_due = 0, self._id_interval()

            if connected:
                plan = dict(overlap=0, a_fade=0, b_delay=0, b_fade=0, gap=0.0, kind="connected tracks, no gap")
                b_row["cue_in"] = 0
                b_gain = a_gain                     # keep one volume across the whole connected set
            elif skipped:
                ov = len(tail) / SR
                plan = dict(overlap=ov, a_fade=ov, b_delay=min(ov * 0.6, max(0, ov - 0.05)), b_fade=0.4, gap=0.0, kind="skip")
                b_gain = self._gain(b_row)
            else:
                plan = plan_transition(a_row, b_row, self.settings)
                b_gain = self._gain(b_row)
            log.info("Transition (%s): %s - %s  ->  %s - %s", plan["kind"], a_row["artist"], a_row["title"],
                     b_row["artist"], b_row["title"])

            b = TrackReader(b_row, b_gain)
            ov_frames = min(len(tail), int(plan["overlap"] * SR))
            pre, mix_a = tail[: len(tail) - ov_frames], tail[len(tail) - ov_frames:]
            fade_n = min(len(tail), int(plan["a_fade"] * SR))
            if fade_n > 0:
                env = np.ones(len(tail), np.float32)
                env[len(tail) - fade_n:] = _fade_curve(fade_n, False)
                pre = pre * env[: len(pre), None]
                mix_a = mix_a * env[len(pre):, None]
            self._emit(pre)
            if ov_frames == 0:
                self._emit(mix_a)
                gap = int(plan.get("gap", 0) * SR)
                if gap:
                    self._emit(np.zeros((gap, CH), np.float32))
                b_on_air = self._air_time()
                b_start_offset = 0
            else:
                delay = int(plan["b_delay"] * SR)
                need = ov_frames - delay
                bpart = b.read(need) if need > 0 else np.zeros((0, CH), np.float32)
                b_on_air = self._air_time(delay)
                mixed = mix_a.copy()
                mixed[delay:delay + len(bpart)] += bpart
                b_start_offset = len(bpart)
                b_fade_total = int(plan["b_fade"] * SR)
                if b_fade_total > 0 and len(bpart):
                    n = min(len(bpart), b_fade_total)
                    x = np.linspace(0, n / b_fade_total, n, endpoint=False, dtype=np.float32)
                    mixed[delay:delay + n] -= bpart[:n] * (1 - np.sin(x * np.pi / 2))[:, None]
                self._emit(mixed)
            b_fade_total = int(plan["b_fade"] * SR)
            a_fadein = (b_start_offset, b_fade_total) if b_fade_total > b_start_offset else None
            if ov_frames == 0 and b_fade_total > 0:
                a_fadein = (0, b_fade_total)
            self._go_on_air(b_row, b_on_air)
            if not b_row.get("is_id"):
                songs_since_id += 1
            a, a_row, a_gain, a_air = b, b_row, b_gain, b_on_air
            b_row = after.pop(0) if after else None
