# Vibe Radio

Vibe Radio is a 24/7 internet radio station that plays from your own music library. It:

- never plays the same artist twice within 3 hours (you can change this),
- mostly plays each artist's best-known songs, with deeper cuts mixed in,
- chooses each next song so the segue works, and keeps moving between genres and eras,
- can be heard by anyone who has your address, and shows the current song and the recently played list.

It also has:

- **Folder rescans:** rescan just one folder after adding an album, or re-read its tags.
- **New-release boost:** this year's and last year's releases come up more often, going by the original-release year in your tags.
- **Boost list:** artists and albums you want to hear more often. **Bans** (songs, artists or whole albums) do the opposite, with Undo.
- **Library browser:** Artists A–Z → albums → tracks, with ban and boost actions at every level.
- **Connected tracks:** songs that run into each other on the album (like "Eruption" → "You Really Got Me") always play together, with no gap. You connect them yourself, or approve suggestions the station finds by listening to each join; nothing is connected without your say-so.
- **Duplicates** count as one song, and the original-album version is preferred. **Non-songs** (intros, skits, interviews) are skipped.
- **Holiday music** plays only in season.
- **Scheduled shows** (e.g. "Blues Hour, Sundays 8–9 pm") and optional **time-of-day moods**.
- **Station ID clips** between songs. If the folder is empty, songs just keep playing.
- **For listeners:** "up next", a like button, optional song requests, phone lock-screen controls, and "Add to Home Screen".
- An optional **private station** link, a **Stats** tab, **nightly backups**, and cover art fetched online when an album has none.

Every feature can be switched on or off in the admin page's **Settings**. The **Help** tab explains each one.

Everything runs on your Windows PC. It uses its own private copy of Python, so **your existing Python 3.8 is not touched**.

---

## Building the installer (one time)

You get this folder as source files. Turning it into `VibeRadio-Setup.exe` takes one step on any Windows 10/11 PC with internet:

1. Unzip this folder anywhere, for example your Downloads folder.
   If Windows blocks the files, right-click the zip, choose **Properties**, tick **Unblock**, and unzip again.
2. Double-click **Build-Setup.bat** and approve the administrator prompt.
   It downloads Python, ffmpeg and the free Inno Setup compiler, packs everything together, and creates
   **`dist\VibeRadio-Setup.exe`** (about 120 MB). It takes a few minutes and opens the folder when done.

The installer works offline, so you can copy it to another PC or keep it for reinstalls.

## Installing

1. Double-click **VibeRadio-Setup.exe**.
   Because it isn't digitally signed, Windows may say "Windows protected your PC". Click **More info → Run anyway**.
2. Follow the wizard. **`C:\Vibe Radio`** is the recommended folder. Folders inside "Program Files" are locked by Windows,
   which makes adding station ID clips or editing the public page awkward.
3. On the last screen, leave **Open Vibe Radio now** ticked. The admin page opens on the welcome screen:
   **choose your music folders**, then click **Start scanning**. Nothing is scanned before that.

The station runs in the background and starts automatically with Windows, even before anyone logs in.

**Start menu → Vibe Radio** has:

| Shortcut | What it does |
|---|---|
| Vibe Radio | Opens the admin page |
| Listen to Vibe Radio | Opens the public player page |
| Start station / Stop station | Starts or stops the background station |
| Troubleshoot (run in a window) | Runs the station in a window with the live log |
| Vibe Radio folder | Opens the install folder (station IDs, backups, logs) |
| Uninstall Vibe Radio | Removes it (also available in Windows Settings → Apps) |

**Updating:** build or get a newer `VibeRadio-Setup.exe` and run it. Your settings, library analysis and history are kept.
If you've edited the public page, keep your edited copy in its own folder (see "Redesigning the public page"), because an update replaces `web\public`.

**Uninstalling:** you'll be asked whether to keep your data (settings, library analysis, history, backups).
Keeping it means a reinstall picks up where you left off. Your music files are never touched.

### What happens on first start

| Step | How long (about 145,000 tracks) |
|---|---|
| Music starts | within about 2 minutes of clicking Start scanning, from the songs found so far |
| Library scan (reading tags) | 20–60 minutes; the station widens to new songs every couple of minutes |
| Audio analysis (smart segues, volume leveling) | starts after the scan, one or two songs per artist first, so the whole library benefits within hours; all of it takes a day or two at low priority |
| Popularity lookups (3,400 artists) | about 1–2 hours |

Songs that aren't analyzed yet still play, with plain crossfades; analyzed songs with a good segue are preferred.

Make sure the PC doesn't go to sleep: Settings → System → Power & sleep → set **Sleep** to **Never**. Turning the screen off is fine.

## Your two web pages

| Page | Address | Who can open it |
|---|---|---|
| **Public page** (player, now playing, recently played) | `http://<your-pc>:8000/` | Anyone who can reach the port |
| **Admin page** | `http://localhost:8001/`, or `http://<your-pc's-local-IP>:8001/` from another device at home | Your home network only |

Media players such as VLC, foobar2000 and Winamp can play the stream directly from `http://<address>:8000/stream`, and they show the song titles too.

---

## Letting people outside your home listen

1. **Give the PC a fixed local address.** In your router's settings, use "DHCP reservation" (sometimes called "static lease") for this PC. The installer prints the PC's current address.
2. **Forward the port.** In the router's "Port forwarding" (or "Virtual server") page, forward **TCP 8000** to the PC's address.
   **Do not forward 8001** (the admin port).
3. **Find your public IP.** Search "what is my IP" from any device on your home network. Listeners use
   `http://YOUR.PUBLIC.IP:8000/`.
4. **Optional:** most home IPs change from time to time. A free dynamic-DNS name (e.g. from duckdns.org) gives you a stable address like `http://myradio.duckdns.org:8000/`. Many routers have a built-in DDNS client for this.

You can test from your phone with Wi-Fi turned off.

**Bandwidth:** each listener uses about 192 kbps of your upload. A 10 Mbps upload comfortably handles 30 or more listeners.

**A note on music licensing:** streaming copyrighted music to the public generally requires licenses (in the US, through SoundExchange and the performing-rights organizations). Sharing the link with friends is low-key, but keep it in mind before you publicize the station widely. This is not legal advice.

---

## Music folders

Use the **Music folders** tab on the admin page to include or exclude folders at any time, then click **Save folders**. A rescan starts automatically.
If your music is on an external USB drive, keep its drive letter the same. When it's unplugged, its songs are skipped, not forgotten.

## Changing the port

Go to **Settings → Stream** and change **Public port** and/or **Admin port**, click **Save settings**, then **Restart station**. The Windows Firewall is updated automatically on every start; the Status tab shows the result.
If you changed the public port, update the port forward on your router to match. If you changed the admin port, the admin page moves there; you're redirected automatically.

## Settings

Every setting is on the admin page under **Settings**. Most changes take effect right away; ports, bitrate and the public page folder need a restart (there's a button for that). The settings are also stored in `data\settings.json`.

These are the main ones:

| Setting | Default | What it does |
|---|---|---|
| Artist cooldown | 3 hours | Minimum time before an artist plays again |
| Song cooldown | 3 days | Minimum time before the same song plays again |
| Album cooldown | off | Useful for compilations |
| Share of popular tracks | 0.7 | About 70% hits, 30% deep cuts |
| What counts as a hit | 0.5 | Raise it to count only each artist's very biggest songs |
| Max songs in a row from one genre | 3 | After this, the station is strongly pushed into another genre |
| Genre-change / era-change push | 0.6 / 0.3 | How hard it pushes the station to keep moving |
| Segue weights | – | How much energy, tempo, brightness, rhythm and key matter when matching songs |
| Randomness | 0.15 | Raise it for less predictable choices |
| Crossfade lengths, gap, target loudness | – | Fine-tuning for how transitions sound |

The Status tab shows **Listening now** (players actually receiving audio) with today's peak, and **Coming up**: the next 5 songs, each with Skip, Never play this song/artist and Boost. Skipping a planned song re-chooses the ones after it so the segues still fit.

The admin page also lets you **skip** the current song, **ban** a song or an artist (and undo bans), search your library and queue a song with **Play next**, rescan the library, and see the progress of analysis and popularity lookups.

---

## Feature notes

- **Station IDs:** put short clips (MP3/WAV) in the `station_ids` folder.
- **Backups:** saved nightly to the `backups` folder (14 kept). To restore: Stop station, copy `station.db` and `settings.json` from a backup zip into `data`, delete `station.db-wal`/`station.db-shm` if present, then Start station. Steps are also inside each zip.
- **Admin page away from home:** use Tailscale (free). See the Help tab. Never forward the admin port.
- **Connected tracks** rely on correct track numbers in your tags.
- **Startup:** the station keeps a copy of its song list (`data\songlist.cache`), so after a restart music is back within seconds. Scanning, analysis and lookups start once music is playing.
- **Hang reports:** if the station stops answering or the audio stops for ~30 seconds, a "HANG REPORT" showing what every part was doing is written to `data\logs\station.log`.

## Redesigning the public page

The public page is just `web\public\index.html`, `style.css` and `app.js`. Edit them freely; changes show up on the next refresh.
`web\public\THEMING.md` describes the data the page can use (`/api/nowplaying`, `/stream`, `/api/art/<id>`).
To keep the original, copy the folder (e.g. to `web\mytheme`), edit the copy, and set **Public page folder** to `web/mytheme`.

---

## How it picks songs

1. **Hard rules first:** it filters out anything that breaks the artist, song or album cooldowns, plus banned songs and artists, and very short or very long tracks.
2. **Hit or deep cut:** about 70% of the time it picks from each artist's best-known songs and otherwise from the rest. Popularity comes from Deezer and ListenBrainz rankings, both free with no account needed. Artists neither service knows are treated as fair game for either slot.
3. **Segue score:** it compares how the current song *ends* with how each candidate *begins*: loudness after leveling, tempo (half/double time counts as close), brightness, how busy it is, and musical key.
4. **Keep moving:** candidates in the same genre as the last few songs lose points, and after 3 in a row they lose a lot. The same applies, more gently, to staying in one decade. That's how it can go Van Halen → Big Black → Muddy Waters without a jarring jump: each step is close in feel, while the genre keeps changing.
5. It picks randomly among the top few, so the station doesn't get predictable.

**Transitions** depend on how the songs actually end and start:

| Current song ends with… | Next song starts with… | What happens |
|---|---|---|
| a fade-out | a cold (sudden) start | The fade plays out and the next song hits as it's nearly gone |
| a fade-out | a gradual build | Long blend |
| a sudden stop | a sudden start | Clean, short gap (0.3 s) |
| a sudden stop | a gradual build | The build-up starts under the last notes |
| a ringing decay | anything | Medium blend |

All tracks are leveled to the same loudness, and silence at the start and end is trimmed. Hidden tracks after long silences are skipped.

Genres come from your tags. Where a tag is missing or unhelpful, the artist's genre from MusicBrainz is used.

---

## Troubleshooting

- **The log** is at `data\logs\station.log`.
- **The admin page shows 0 tracks:** check the **Music folders** tab and that the drive is connected.
- **Some tracks show as "failed to analyze":** they're usually damaged files. They're skipped. "Retry failed analyses" on the admin page tries them again.
- **Popularity lookups say "network problem":** the station retries by itself every 15 minutes.
- **Outside listeners can't connect, but it works at home:** check the router's port forward, and test with your phone off Wi-Fi. Some internet providers (CGNAT) don't allow incoming connections; if so, ask them for a public IP.
- **Firewall "could not update"** on the Status tab: run VibeRadio-Setup.exe again (it keeps everything).
- **Starting over:** Stop station, delete the `data` folder in the Vibe Radio folder, then Start station. Your settings are lost, everything is rescanned and reanalyzed, and you'll see the folder setup screen again.

## Folder layout

Source folder (what you build from):
```
Build-Setup.bat        builds dist\VibeRadio-Setup.exe
installer\             installer script, icon, build script
station\               the program (Python)
web\public\            the public page (redesign freely)
web\admin\             the admin page
setup\service.ps1      starts/stops the background station (used by the shortcuts)
```

Installed (C:\Vibe Radio):
```
station\, web\, setup\  the program
runtime\              private Python and ffmpeg
data\                 database, settings, logs, cached cover art
station_ids\          your station ID clips (optional)
backups\              nightly backups
```
