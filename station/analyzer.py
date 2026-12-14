"""Audio analysis.

For each track we decode a mono 22 kHz copy with ffmpeg and measure, with
plain numpy:
  * where the music really starts and ends (trims silence, drops hidden tracks)
  * overall loudness -> the gain needed to level it
  * musical key
  * for the first and last 20 seconds: loudness, tempo, brightness, busyness
  * how it starts (cold / build) and how it ends (cold / fade / decay)
"""
import logging
import os
import subprocess
import threading
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np

import db
from config import ffmpeg_path

log = logging.getLogger("analyzer")

SR = 22050
HOP = 512
NFFT = 1024
FPS = SR / HOP
SEG = 20.0  # seconds analyzed at each end
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Krumhansl-Kessler key profiles
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


def decode_mono(path, ffmpeg, max_seconds=1500):
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", path, "-map", "0:a:0",
           "-t", str(max_seconds), "-ac", "1", "-ar", str(SR), "-f", "f32le", "pipe:1"]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300,
                       creationflags=CREATE_NO_WINDOW)
    x = np.frombuffer(p.stdout, dtype=np.float32)
    if x.size < SR * 2:
        raise ValueError("could not decode audio: %s" % p.stderr.decode("utf-8", "replace")[:200])
    return x


def _frame_features(x):
    """Per-frame dB, spectral centroid, spectral flux; plus a 12-bin chroma sum."""
    n = 1 + (len(x) - NFFT) // HOP
    hop_blocks = x[: n * HOP].reshape(n, HOP).astype(np.float64)
    db = 10 * np.log10(np.mean(hop_blocks ** 2, axis=1) + 1e-12)

    win = np.hanning(NFFT).astype(np.float32)
    freqs = np.fft.rfftfreq(NFFT, 1.0 / SR)
    # chroma mapping for 55 Hz .. 4 kHz
    band = (freqs >= 55) & (freqs <= 4000)
    pcs = np.zeros(len(freqs), dtype=np.int64)
    pcs[band] = (np.round(69 + 12 * np.log2(freqs[band] / 440.0)).astype(np.int64)) % 12
    centroid = np.zeros(n)
    flux = np.zeros(n)
    chroma = np.zeros(12)
    frames = np.lib.stride_tricks.sliding_window_view(x, NFFT)[::HOP][:n]
    prev = None
    gate = np.max(db) - 35
    block = 2048
    for s in range(0, n, block):
        fr = frames[s:s + block] * win
        mag = np.abs(np.fft.rfft(fr, axis=1)).astype(np.float32)
        tot = mag.sum(axis=1) + 1e-9
        centroid[s:s + block] = (mag * freqs).sum(axis=1) / tot
        lm = np.log1p(100.0 * mag)
        d = np.diff(lm, axis=0, prepend=lm[:1] if prev is None else prev[None, :])
        flux[s:s + block] = np.maximum(d, 0).sum(axis=1)
        prev = lm[-1]
        loud = db[s:s + block] > gate
        if loud.any():
            m = mag[loud][:, band]
            chroma += np.bincount(pcs[band], weights=m.sum(axis=0), minlength=12)
    return db, centroid, flux, chroma


def _key(chroma):
    if chroma.sum() <= 0:
        return None, None, 0.0
    c = (chroma - chroma.mean()) / (chroma.std() + 1e-9)
    best = (-2, 0, 1)
    scores = []
    for mode, prof in ((1, _MAJOR), (0, _MINOR)):
        p = (prof - prof.mean()) / prof.std()
        for k in range(12):
            r = float(np.dot(c, np.roll(p, k)) / 12)
            scores.append(r)
            if r > best[0]:
                best = (r, k, mode)
    scores.sort(reverse=True)
    conf = max(0.0, min(1.0, (scores[0] - scores[1]) * 5 + scores[0] * 0.5))
    return best[1], best[2], round(conf, 3)


def _tempo(flux):
    """Tempo (BPM) from an onset envelope via autocorrelation with a 120 BPM prior."""
    if len(flux) < FPS * 4:
        return None
    o = flux - np.convolve(flux, np.ones(16) / 16, mode="same")
    o = np.maximum(o, 0)
    if o.std() < 1e-6:
        return None
    o = o - o.mean()
    nfft = 1 << int(np.ceil(np.log2(2 * len(o))))
    f = np.fft.rfft(o, nfft)
    ac = np.fft.irfft(f * np.conj(f), nfft)[: len(o)]
    ac /= ac[0] + 1e-9
    lags = np.arange(len(ac))
    lo, hi = int(60 * FPS / 200), int(60 * FPS / 60)
    if hi >= len(ac):
        return None
    l = lags[lo:hi + 1]
    bpm = 60 * FPS / l
    prior = np.exp(-0.5 * (np.log2(bpm / 120.0) / 0.9) ** 2)
    w = ac[lo:hi + 1] * prior
    i = int(np.argmax(w))
    if ac[lo + i] <= 0.02:
        return None
    # parabolic refinement
    if 0 < i < len(w) - 1:
        a, b, c = w[i - 1], w[i], w[i + 1]
        den = a - 2 * b + c
        shift = 0.5 * (a - c) / den if den != 0 else 0
    else:
        shift = 0
    return round(float(60 * FPS / (l[i] + shift)), 1)


def _seg_stats(db, centroid, flux, a, b):
    a, b = max(0, a), min(len(db), b)
    if b - a < FPS * 2:
        a, b = 0, len(db)
    p = 10 ** (db[a:b] / 10)
    return {
        "db": round(float(10 * np.log10(p.mean() + 1e-12)), 2),
        "bpm": _tempo(flux[a:b]),
        "bright": round(float(np.median(centroid[a:b])), 1),
        "flux": round(float(np.mean(flux[a:b])), 3),
    }


def _smooth(v, n):
    if n <= 1:
        return v
    return np.convolve(v, np.ones(n) / n, mode="same")


def analyze_array(x, target_db=-16.0, max_gain=10.0):
    dur = len(x) / SR
    db, centroid, flux, chroma = _frame_features(x)
    nf = len(db)
    power = 10 ** (db / 10)
    gated = db > -60
    loud = float(10 * np.log10(power[gated].mean() + 1e-12)) if gated.any() else -60.0

    # cue points
    thr_in = max(-60.0, loud - 30)
    thr_out = max(-65.0, loud - 40)
    above_in = np.nonzero(db > thr_in)[0]
    above_out = np.nonzero(db > thr_out)[0]
    if len(above_in) == 0:
        raise ValueError("silent track")
    f_in = max(0, above_in[0] - int(0.05 * FPS))
    f_out = min(nf, above_out[-1] + int(0.25 * FPS))
    # hidden-track detection: a long silence inside the song -> cut there
    quiet = db < thr_out
    run_start, longest = None, (0, 0)
    for i in range(f_in, f_out):
        if quiet[i]:
            if run_start is None:
                run_start = i
        elif run_start is not None:
            if i - run_start > longest[1] - longest[0]:
                longest = (run_start, i)
            run_start = None
    if (longest[1] - longest[0]) > 15 * FPS and (longest[0] - f_in) > 0.4 * (f_out - f_in):
        f_out = longest[0] + int(0.25 * FPS)

    seg = int(SEG * FPS)
    intro = _seg_stats(db, centroid, flux, f_in, f_in + seg)
    outro = _seg_stats(db, centroid, flux, f_out - seg, f_out)
    whole_bpm = _tempo(flux[f_in:f_out][: int(120 * FPS)])

    # how it starts
    sdb = _smooth(db, max(1, int(0.1 * FPS)))
    first = sdb[f_in:f_in + int(0.4 * FPS)]
    start_type = "cold" if len(first) and first.max() >= intro["db"] - 6 else "build"

    # how it ends
    edb = _smooth(db, max(1, int(0.5 * FPS)))
    tail = edb[max(f_in, f_out - int(12 * FPS)):f_out]
    end_type, fade_len = "decay", 3.0
    if len(tail) > FPS * 4:
        ref = float(np.median(tail[: int(3 * FPS)]))
        endl = float(np.mean(db[max(f_in, f_out - int(1.0 * FPS)):max(f_in + 1, f_out - int(0.25 * FPS))]))
        drop = ref - endl
        t = np.arange(len(tail))
        corr = float(np.corrcoef(t, tail)[0, 1]) if np.std(tail) > 1e-6 else 0.0
        if drop > 12 and corr < -0.7:
            end_type = "fade"
            below = np.nonzero(tail < ref - 3)[0]
            fade_len = (len(tail) - below[0]) / FPS if len(below) else 6.0
            fade_len = float(min(12.0, max(2.0, fade_len)))
        elif drop < 6:
            end_type, fade_len = "cold", 0.5

    # For detecting tracks that run straight into the next one
    n_edge = max(1, int(0.12 * FPS))
    head_db = float(10 * np.log10(np.mean(power[:n_edge]) + 1e-12))
    tail_db = float(10 * np.log10(np.mean(power[-n_edge:]) + 1e-12))
    lead_silence = above_in[0] / FPS
    trail_silence = max(0.0, (nf - 1 - above_out[-1]) / FPS)

    key_pc, key_mode, key_conf = _key(chroma)
    gain = float(np.clip(target_db - loud, -max_gain - 6, max_gain))
    return {
        "duration": round(dur, 2),
        "cue_in": round(float(f_in / FPS), 2), "cue_out": round(float(min(dur, f_out / FPS)), 2),
        "loudness": round(loud, 2), "gain_db": round(gain, 2),
        "key_pc": None if key_pc is None else int(key_pc), "key_mode": None if key_mode is None else int(key_mode), "key_conf": key_conf, "bpm": whole_bpm,
        "in_db": intro["db"], "in_bpm": intro["bpm"], "in_bright": intro["bright"], "in_flux": intro["flux"],
        "out_db": outro["db"], "out_bpm": outro["bpm"], "out_bright": outro["bright"], "out_flux": outro["flux"],
        "start_type": start_type, "end_type": end_type, "fade_len": round(fade_len, 2),
        "head_db": round(head_db, 2), "tail_db": round(tail_db, 2),
        "lead_silence": round(float(lead_silence), 2), "trail_silence": round(float(trail_silence), 2),
    }


def _set_low_priority():
    try:
        if os.name == "nt":
            import ctypes
            BELOW_NORMAL = 0x00004000
            h = ctypes.windll.kernel32.GetCurrentProcess()
            ctypes.windll.kernel32.SetPriorityClass(h, BELOW_NORMAL)
        else:
            os.nice(10)
    except Exception:
        pass


def analyze_file(args):
    """Worker entry point (runs in a separate process)."""
    track_id, path, ffmpeg = args
    try:
        x = decode_mono(path, ffmpeg)
        return track_id, analyze_array(x), None
    except Exception as e:
        return track_id, None, str(e)[:300]


class AnalysisManager:
    """Background thread that analyzes every track that hasn't been analyzed yet."""

    def __init__(self, settings, should_pause=None):
        self.settings = settings
        self.should_pause = should_pause or (lambda: False)
        self.stop_event = threading.Event()
        self.wake = threading.Event()
        self.state = {"running": False, "done": 0, "failed": 0, "pending": 0, "rate_per_min": 0}
        self.thread = threading.Thread(target=self._run, name="analyzer", daemon=True)

    def start(self):
        self.thread.start()

    def poke(self):
        self.wake.set()

    def _workers(self):
        n = self.settings["analysis_workers"]
        if n <= 0:
            n = max(1, (os.cpu_count() or 2) - 1)
        return n

    def _run(self):
        ffmpeg = ffmpeg_path()
        while not self.stop_event.is_set():
            if self.should_pause():
                # a full library scan is reading the same disk: let it finish first
                self.state["running"] = False
                self.state["paused"] = True
                time.sleep(15)
                continue
            self.state["paused"] = False
            conn = db.connect()
            todo = [(r["id"], r["path"], ffmpeg) for r in conn.execute(
                """SELECT id, path FROM (
                       SELECT id, path, ROW_NUMBER() OVER (PARTITION BY artist_key
                              ORDER BY (popularity IS NULL), popularity DESC, random()) AS rn
                       FROM tracks WHERE analyzed=0 AND missing=0)
                   ORDER BY rn, random() LIMIT 1000""")]
            # ^ round-robin across artists (best-known songs first), so smart segues cover the
            #   whole library early instead of working through it alphabetically
            self.state["pending"] = conn.execute(
                "SELECT COUNT(*) FROM tracks WHERE analyzed=0 AND missing=0").fetchone()[0]
            if not todo:
                self.state["running"] = False
                self.wake.wait(600)
                self.wake.clear()
                continue
            self.state["running"] = True
            t0, n0 = time.time(), 0
            try:
                cols = [c for c, _ in db.ANALYSIS_COLUMNS]
                sets = ", ".join("%s=?" % c for c in cols)
                done_rows, failed_rows = [], []
                last_save = [time.time()]

                def save():
                    # results are kept in memory and saved in one quick burst
                    if not done_rows and not failed_rows:
                        return
                    ok, bad = list(done_rows), list(failed_rows)

                    def apply(c):
                        if ok:
                            c.executemany("UPDATE tracks SET %s, duration=COALESCE(NULLIF(duration,0), ?), analyzed=1 "
                                          "WHERE id=?" % sets, ok)
                        if bad:
                            c.executemany("UPDATE tracks SET analyzed=-1 WHERE id=?", bad)
                    db.write(apply)
                    done_rows.clear()
                    failed_rows.clear()
                    last_save[0] = time.time()

                with ProcessPoolExecutor(max_workers=self._workers(), initializer=_set_low_priority) as ex:
                    futs = [ex.submit(analyze_file, t) for t in todo]
                    for fut in as_completed(futs):
                        if self.stop_event.is_set() or self.should_pause():
                            for f in futs:
                                f.cancel()
                            break
                        tid, res, err = fut.result()
                        if res is None:
                            failed_rows.append((tid,))
                            self.state["failed"] += 1
                            log.debug("Analysis failed for %s: %s", tid, err)
                        else:
                            done_rows.append([res[c] for c in cols] + [res.get("duration") or 0, tid])
                            self.state["done"] += 1
                        n0 += 1
                        self.state["pending"] = max(0, self.state["pending"] - 1)
                        if len(done_rows) + len(failed_rows) >= 50 or time.time() - last_save[0] > 5:
                            save()
                            self.state["rate_per_min"] = round(n0 / max(1e-6, time.time() - t0) * 60, 1)
                    save()
            except Exception:
                log.exception("Analysis batch error")
                time.sleep(30)
