// Public page logic. Data comes from /api/nowplaying (see THEMING.md).
(function () {
  const $ = (id) => document.getElementById(id);
  const audio = $("audio");
  let playing = false;
  let lastId = null;
  let current = null;

  // ---------- player
  function setPlaying(on) {
    playing = on;
    $("icon-play").hidden = on;
    $("icon-stop").hidden = !on;
    $("play-label").textContent = on ? "Stop" : "Listen";
    if ("mediaSession" in navigator) navigator.mediaSession.playbackState = on ? "playing" : "paused";
  }
  function start() {
    audio.src = "/stream?t=" + Date.now();      // always join the live stream
    audio.volume = parseFloat($("volume").value);
    audio.play().then(() => setPlaying(true)).catch(() => setPlaying(false));
  }
  function stop() {
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
    setPlaying(false);
  }
  $("play").addEventListener("click", () => (playing ? stop() : start()));
  // Volume: iPhones and iPads ignore a web page's volume (only the phone's buttons work), so the slider is hidden there.
  // Elsewhere it remembers the listener's level.
  const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  if (isIOS) $("volume").hidden = true;
  try { const v = localStorage.getItem("vr-volume"); if (v !== null && !isNaN(parseFloat(v))) $("volume").value = v; } catch (e) {}
  $("volume").addEventListener("input", (e) => {
    audio.volume = parseFloat(e.target.value);
    try { localStorage.setItem("vr-volume", e.target.value); } catch (err) {}
  });
  audio.addEventListener("error", () => { if (playing) { resumeOnAir = offAir; setPlaying(false); } });
  audio.addEventListener("ended", () => { if (playing) { resumeOnAir = true; setPlaying(false); } });

  // Off the air (station hours): the button waits, and playing starts again by itself when it's back on
  let offAir = false, resumeOnAir = false;
  function showOffAir(info) {
    const was = offAir;
    offAir = !!info;
    $("play").disabled = offAir;
    if (offAir) {
      if (playing) { resumeOnAir = true; stop(); }
      $("play-label").textContent = "Off the air";
      const back = info.back ? new Date(info.back * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : null;
      $("title").textContent = "Off the air";
      $("artist").textContent = back ? "Back at " + back : "Back soon";
      $("album").innerHTML = "&nbsp;";
      $("prog").hidden = true;
      lastId = null;                    // show the song again when it's back on
    } else if (was) {
      $("play-label").textContent = "Listen";
      if (resumeOnAir) { resumeOnAir = false; setTimeout(start, 1500); }
    }
  }

  // Lock-screen / car display controls
  if ("mediaSession" in navigator) {
    navigator.mediaSession.setActionHandler("play", start);
    navigator.mediaSession.setActionHandler("pause", stop);
    navigator.mediaSession.setActionHandler("stop", stop);
  }
  // The phone (lock screen, CarPlay) gets ONE picture per song: the cover, with its real size and type,
  // or the station logo when the song has none. (Offering both made iPhones always pick the bigger logo.)
  const LOGO = { src: new URL("icon-512.png", location.href).href, sizes: "512x512", type: "image/png" };
  let artFor = null, lastClip = null;
  function setMeta(n, station, art) {
    navigator.mediaSession.metadata = new MediaMetadata({
      title: n.title || "", artist: n.artist || "", album: n.album || station, artwork: [art],
    });
  }
  async function imageSize(blob) {
    try {
      if (window.createImageBitmap) { const b = await createImageBitmap(blob); const s = [b.width, b.height]; b.close && b.close(); return s; }
    } catch (e) { /* fall back to an <img> */ }
    return await new Promise((ok) => {
      const u = URL.createObjectURL(blob), im = new Image();
      im.onload = () => { ok([im.naturalWidth, im.naturalHeight]); URL.revokeObjectURL(u); };
      im.onerror = () => { ok(null); URL.revokeObjectURL(u); };
      im.src = u;
    });
  }
  async function updateMediaSession(d) {
    if (!("mediaSession" in navigator) || !d.now) return;
    const n = d.now, id = n.id;
    artFor = id;
    let art = LOGO;
    try {
      const abs = new URL(n.art, location.href).href;
      const r = await fetch(abs);                       // download it first (then the phone gets it from the cache)
      if (r.ok) {
        const blob = await r.blob();
        const size = blob.size ? await imageSize(blob) : null;
        if (size && size[0] && size[1]) art = { src: abs, sizes: size[0] + "x" + size[1], type: blob.type || "image/jpeg" };
      }
    } catch (e) { /* no cover: the logo */ }
    if (artFor !== id) return;                          // the song changed meanwhile
    setMeta(n, d.station, art);
  }

  // iOS slows the page down when the phone is locked; the audio keeps playing, so check for a new song as it plays
  let lastPoll = 0;
  audio.addEventListener("timeupdate", () => { if (playing && Date.now() - lastPoll > 5000) poll(); });
  audio.addEventListener("playing", () => poll());
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });

  // ---------- likes
  $("like").addEventListener("click", async () => {
    if (!current) return;
    const r = await fetch("/api/like", { method: "POST", headers: { "Content-Type": "application/json" },
                                         body: JSON.stringify({ id: current.id }) }).then((x) => x.json()).catch(() => null);
    if (r && r.ok) showLike(r.liked, r.likes);
  });
  function showLike(liked, n) {
    $("like").classList.toggle("on", !!liked);
    $("likeCount").textContent = n ? n : "";
  }

  // ---------- requests
  $("reqToggle").addEventListener("click", () => { $("reqPanel").hidden = !$("reqPanel").hidden; if (!$("reqPanel").hidden) $("reqQ").focus(); });
  let searchTimer = null;
  $("reqQ").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(async () => {
      const q = $("reqQ").value.trim();
      const ul = $("reqResults");
      if (q.length < 3) { ul.innerHTML = ""; return; }
      const r = await fetch("/api/request/search?q=" + encodeURIComponent(q)).then((x) => x.json()).catch(() => null);
      ul.innerHTML = "";
      if (!r || !r.ok) { $("reqMsg").textContent = (r && r.message) || "Search isn't available right now."; return; }
      if (!r.results.length) { $("reqMsg").textContent = "No matches."; return; }
      $("reqMsg").textContent = "";
      for (const t of r.results) {
        const li = document.createElement("li");
        const span = document.createElement("span");
        span.textContent = `${t.artist} – ${t.title}`;
        const b = document.createElement("button");
        b.textContent = "Request";
        b.onclick = async () => {
          const res = await fetch("/api/request", { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: t.id, name: $("reqName").value }) }).then((x) => x.json()).catch(() => null);
          $("reqMsg").textContent = (res && res.message) || "Something went wrong.";
          if (res && res.ok) { ul.innerHTML = ""; $("reqQ").value = ""; }
        };
        li.append(span, b);
        ul.append(li);
      }
    }, 350);
  });

  // ---------- rendering
  function timeAgo(ts, now) {
    const m = Math.max(0, Math.round((now - ts) / 60));
    if (m < 1) return "just now";
    if (m < 60) return m + " min ago";
    return Math.floor(m / 60) + " hr ago";
  }

  // ---------- progress bar: time played / time left of the current song
  let clockOffset = 0, prog = null;          // prog = {started, length} of the song on air
  const mmss = (s) => { s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); };
  function playerLag() {
    // a player keeps a few seconds of the stream buffered: what you hear is that far behind the station
    try {
      if (playing && audio.buffered.length) return Math.max(0, Math.min(30, audio.buffered.end(audio.buffered.length - 1) - audio.currentTime));
    } catch (e) {}
    return 0;
  }
  function tickProgress() {
    if (!prog || !prog.length) { $("prog").hidden = true; return; }
    const now = Date.now() / 1000 + clockOffset - playerLag();
    const el = Math.min(prog.length, Math.max(0, now - prog.started));
    $("prog").hidden = false;
    $("progFill").style.width = (el / prog.length) * 100 + "%";
    $("progEl").textContent = mmss(el);
    $("progLeft").textContent = "-" + mmss(prog.length - el);
  }
  setInterval(tickProgress, 1000);

  function render(d) {
    showOffAir(d.off_air);
    if (d.off_air) { prog = null; return; }
    if (d.server_time) clockOffset = d.server_time - Date.now() / 1000;
    prog = d.clip || !d.now ? null : { started: d.now.started, length: d.now.length || d.now.duration };
    tickProgress();
    document.title = d.now ? `${d.now.artist} – ${d.now.title} | ${d.station}` : d.station;
    $("station").textContent = d.station;
    $("show").hidden = !d.show && !d.clip;
    $("show").textContent = d.clip ? "Now: " + d.clip : d.show ? "On now: " + d.show : "";
    // a show's opening/closing clip: shown on the lock screen / car display too
    if (d.clip && d.clip !== lastClip && "mediaSession" in navigator) {
      artFor = "clip";
      setMeta({ title: d.clip, artist: d.station }, d.station, LOGO);
    } else if (!d.clip && lastClip && d.now) {
      updateMediaSession(d);
    }
    lastClip = d.clip || null;
    const n = d.now;
    current = n;
    if (n) {
      $("title").textContent = n.title || "";
      $("artist").textContent = n.artist || "";
      $("album").textContent = [n.album, n.year].filter(Boolean).join(" · ");
      $("newBadge").hidden = !n.is_new;
      if (n.id !== lastId) {
        lastId = n.id;
        const img = $("art");
        img.hidden = true;
        img.onload = () => { img.hidden = false; };
        img.onerror = () => { img.hidden = true; };
        img.src = n.art;
        updateMediaSession(d);
      }
      $("like").hidden = !d.features.likes;
      if (d.features.likes) showLike(n.liked, n.likes);
    }
    $("nextBox").hidden = !d.next;
    if (d.next) $("nextText").textContent = `${d.next.artist} – ${d.next.title}`;
    $("requestBox").hidden = !d.features.requests;

    const ol = $("recent");
    ol.innerHTML = "";
    for (const t of d.recent) {
      const li = document.createElement("li");
      const img = document.createElement("img");
      img.loading = "lazy";
      img.alt = "";
      img.src = t.art;
      img.onerror = () => { img.replaceWith(Object.assign(document.createElement("div"), { className: "ph" })); };
      const txt = document.createElement("div");
      const tt = document.createElement("div"); tt.className = "t"; tt.textContent = t.title;
      const aa = document.createElement("div"); aa.className = "a"; aa.textContent = t.artist;
      txt.append(tt, aa);
      const time = document.createElement("time");
      time.textContent = timeAgo(t.started, d.server_time);
      li.append(img, txt, time);
      ol.append(li);
    }
    $("listeners").textContent = d.listeners === 1 ? "1 listener" : `${d.listeners} listeners`;
  }

  async function poll() {
    lastPoll = Date.now();
    try {
      const r = await fetch("/api/nowplaying", { cache: "no-store" });
      if (r.ok) render(await r.json());
    } catch (e) { /* try again next tick */ }
  }
  poll();
  setInterval(poll, 5000);
})();
