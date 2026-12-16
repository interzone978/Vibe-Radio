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
- **For listeners:** "up next", a like button, optional song requests, phone lock-screen and CarPlay / car display controls with the song's cover (the station logo when a song has none), and "Add to Home Screen".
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

Go to **Settings → Stream** and change **Public port** and/or **Admin port**, click **Save settings**, then **Restart** (top of the Status tab, or the yellow banner). The Windows Firewall is updated automatically on every start; the Status tab shows the result.
If you changed the public port, update the port forward on your router to match. If you changed the admin port, the admin page moves there; you're redirected automatically.

## Settings

Every setting is on the admin page under **Settings**. Most changes take effect right away; ports, bitrate and the public page folder need a restart (there's a button for that). The settings are also stored in `data\settings.json`.

Weightings are **sliders** with a plain label at each end. Under each slider a line says what the current position means (for example *"Live songs play 30% as often as studio songs"*), plus the default and a **reset** link. Settings with units (seconds, hours, dB, ports) stay number boxes.

These are the main ones:

| Setting | Default | What it does |
|---|---|---|
| Artist cooldown | 3 hours | Minimum time before an artist plays again |
| Song cooldown | 3 days | Minimum time before the same song plays again |
| Album cooldown | off | Useful for compilations |
| Share of popular tracks | about 70% | The rest are deep cuts |
| What counts as a hit | balanced | Slide right to count only each artist's very biggest songs |
| Max songs in a row from one genre | 3 | After this, the station is strongly pushed into another genre |
| Genre-change / era-change push | moves on after a few songs / gentle | How hard it pushes the station to keep moving |
| Live albums | 30% | How often songs from live albums play compared with studio songs (slide to *Never* to leave them out) |
| Segue weights | – | How much energy, tempo, brightness, rhythm and key matter when matching songs |
| Randomness | a little variety | Slide right for less predictable choices |
| Crossfade lengths, gap, target loudness | – | Fine-tuning for how transitions sound |

**Live albums:** an album counts as live when Plex marks it *Live* or its name clearly says so ("Live at…", "Live in…", "(Live)", "Live!", "in Concert", "Unplugged", "Bootleg"). A name that merely contains the word, like *Live Through This* or *Long Live Rock 'n' Roll*, doesn't count. If an album is marked live by mistake, or is a live album you like, open it in the library browser and choose **Actions → Always allow this live album**: it then plays like a studio album (undo with *Treat as a live album again*).

The Status tab shows **Listening now** (players actually receiving audio) with today's peak, and **Coming up**: the next 5 songs, each with Skip, Never play this song/artist and Boost. Skipping a planned song re-chooses the ones after it so the segues still fit.

**Why this song?** Click the *why:* tag on the song playing now or on any upcoming song. A panel shows a one-line summary, then each thing that counted (the join with the previous song, genre step, shared styles, sound match, popularity, keeping genres and decades moving, chance) with a bar showing whether it helped or held the song back compared with the other songs it was chosen from. It also lists boosts, live-album and show effects, how many songs it was chosen from, and the runners-up. Details are kept for the line-up and the last songs played, not across a restart.

**Restart** and **Stop** are at the top right of the *On air* box. Restart drops the stream for a few seconds. Stop turns the station off completely (music, stream and the admin page) until you choose **Start menu → Vibe Radio → Start station** on the station PC, or the PC restarts; it asks first.

**Putting a song anywhere in the line-up:**
- On the Status tab, click **+ Insert here** between two songs, search, and click the song.
- In search results or the library browser, choose **Actions → Add to line-up…** and pick the spot (next, after song 2, 3, 4…, or at the end).

The songs after it are chosen again so the segues fit around it. Songs you add yourself skip the artist cooldown. **Play next** still works as before.

The admin page also lets you **skip** the current song, **ban** a song or an artist (and undo bans), search your library, rescan the library, and see the progress of analysis and popularity lookups. The admin page is never kept in your browser's cache, so after an update a normal reload shows the new version.

---

## Feature notes

- **Station IDs:** put short clips (MP3/WAV) in the `station_ids` folder. Each clip always plays in full: never faded or mixed under the next song. It may start over the very end of a song that fades out, like a DJ talking over an outro.
- **Backups:** saved nightly to the `backups` folder (14 kept). To restore: Stop station, copy `station.db` and `settings.json` from a backup zip into `data`, delete `station.db-wal`/`station.db-shm` if present, then Start station. Steps are also inside each zip.
- **Admin page away from home:** use Tailscale (free). See the Help tab. Never forward the admin port.
- **Connected tracks** rely on correct track numbers in your tags.
- **Startup:** the station keeps a copy of its song list (`data\songlist.cache`), so after a restart music is back within seconds. Scanning, analysis and lookups start once music is playing.
- **Hang reports:** if the station stops answering or the audio stops for ~30 seconds, a "HANG REPORT" showing what every part was doing is written to `data\logs\station.log`. Anything that holds the database for more than 10 seconds is logged as "SLOW DATABASE WRITE".
- **Popularity lookups** run in lanes: Deezer (fast, every artist), MusicBrainz (about one request a second; only artists with at least 3 songs, adjustable) and ListenBrainz genre tags (25 artists per request). They carry on by themselves after network or database trouble.
- **Import MusicBrainz IDs** (Library & boosts tab): another program's database of confirmed artist IDs, such as `musictracker.db`, saves the slow MusicBrainz lookups. Only its artist list is read.
- **Style shows:** a scheduled show can play from detailed tags ("post-punk, goth rock") instead of a broad genre.
- **Year shows:** a scheduled show can play from one year (`1979`) or a few years (`1977-1982`) instead of a whole decade. It uses the original release year in your tags; the size line in the show editor says how many songs match.

## Optional: Plex

**This is optional.** Vibe Radio works fully without Plex; if you already run **Plex Media Server**, the station can read what Plex knows and skip most of the slow online lookups. Everything is read **read-only**: nothing in Plex is changed.

On a new install, the first-run screen shows **Use Plex's information** (ticked) when Plex is found on the PC; untick it to leave Plex out. Later, **Settings → Plex** has two separate switches:

- **Use Plex's information**, read from Plex's library database:
  - **Popularity:** Plex's play count for each song, ranked within each artist (for artists with only one or two songs, the count itself). Deezer and ListenBrainz only fill songs Plex has no count for.
  - **MusicBrainz IDs** for artists. Artists with an ID and genres from Plex skip the slow MusicBrainz lookups. When Plex gives an artist a new or corrected ID, its ListenBrainz genres and ranking are looked up again with it.
  - **Genres and styles** for artists and albums (for example *Punk/New Wave*, *Hardcore Punk*). They steer the flow, fill songs with no genre, and appear in the **style** suggestions for scheduled shows. Plex's very broad genres (*Pop/Rock*, *Rap*, *Electronic*…) only decide the broad genre group; two artists don't count as alike just because both are "Pop/Rock". Styles come before genres, so *Hardcore Punk* decides the group rather than *Pop/Rock*.
  - **Similar artists:** moving to an artist Plex lists as similar counts as a natural next step.
  - **Album types:** albums Plex marks as *Compilation* or *Live* are treated as such (compilation copies of songs, and no connected-track suggestions on live albums).
  - On a new install, Plex's information is read once the first library scan is done (there's nothing to match before that), and the online lookups wait for it so they only do what's left. Later rescans don't hold it up.
  - Artists that Plex no longer lists, or that no longer match, lose their old Plex genres and similar artists at the next read.
- **Use Plex's sound fingerprints** (needs **Plex Pass** with **sonic analysis** turned on for your music library): Plex has listened to every song and stored a fingerprint of how it sounds (about 50 numbers: instruments, distortion, vocals, production). Each next song then also has to *sound* like a natural follow-on, not just match in loudness, tempo and key. **Settings → Flow → Sound-alike weight** (a slider from *Ignore* to *Very strong*; the default is fairly low because it is strong, so small moves go a long way).

**Where the station reads from** (in Plex's data folder, usually `C:\Users\<you>\AppData\Local\Plex Media Server`, found automatically; otherwise set **Settings → Plex → Plex data folder**), all in `Plug-in Support\Databases`:
- `com.plexapp.plugins.library.db`: Plex's library (needed for both)
- `Music Analysis <n>\Track.tree` and `Mapping.db`: the sound fingerprints

**Plex on another computer:** copy those files from the Plex computer, upload them on the **Library & boosts** tab (Plex → "Plex is on another computer"; the library database alone is enough for the information), and turn on **Settings → Plex → Plex is on another computer**. Upload them again after Plex has added or analysed music.

**Matching:** songs are matched to Plex by file path, or by artist folder, album folder and file name when Plex sees the music through a different drive letter or network path; artists by name. Songs Plex doesn't know are handled as before. The station checks Plex every hour for new sound fingerprints, re-reads Plex's information after a scan finds new songs and once a day, and **Read Plex's files now** on the Library tab reads everything straight away. The Status tab shows what was found.

## Updating

Most updates come as a small **patch zip** (for example `VibeRadio-Patch-1.0.10-to-1.0.11.zip`): unzip it, right-click **Apply-Patch.bat** → **Run as administrator**. It stops the station, checks the installed version (the `VERSION` file in the Vibe Radio folder), backs up the files it replaces into `patch-backup`, copies the new ones in and starts the station again. A patch only applies to the version it was made for; otherwise use the full installer (Build-Setup.bat), which also keeps all your data.

## Redesigning the public page

The public page is just `web\public\index.html`, `style.css` and `app.js`. Edit them freely; changes show up on the next refresh.
`web\public\THEMING.md` describes the data the page can use (`/api/nowplaying`, `/stream`, `/api/art/<id>`).
To keep the original, copy the folder (e.g. to `web\mytheme`), edit the copy, and set **Public page folder** to `web/mytheme`.

---

## How it picks songs

1. **Hard rules first:** it filters out anything that breaks the artist, song or album cooldowns, plus banned songs and artists, and very short or very long tracks. Songs on live albums get fewer chances (Settings → Flow → Live albums).
2. **Hit or deep cut:** about 70% of the time it picks from each artist's best-known songs and otherwise from the rest. Popularity comes from Plex's play counts if you use Plex, otherwise (and for anything Plex doesn't know) from Deezer and ListenBrainz rankings, both free with no account needed. Artists neither service knows are treated as fair game for either slot.
3. **Segue score:** it compares how the current song *ends* with how each candidate *begins*: loudness after leveling, tempo (half/double time counts as close), brightness, how busy it is, and musical key.
4. **Sounds alike (optional, with Plex):** if Plex's sound fingerprints are available, candidates that sound like the current song overall score higher and ones that sound nothing like it score lower. Artists Plex lists as similar to the current one count as a close step too.
5. **Keep moving:** candidates in the same genre as the last few songs lose points, and after 3 in a row they lose a lot. The same applies, more gently, to staying in one decade. Moves go preferably to a neighbouring genre (punk ↔ rock ↔ blues…) and between artists that share detailed tags (post-punk, noise rock…), so big changes of style happen over two or three songs. That's how it can go Van Halen → Big Black → Muddy Waters without a jarring jump: each step is close in feel, while the genre keeps changing.
6. It picks randomly among the top few, so the station doesn't get predictable.

**Transitions** depend on how the songs actually end and start:

| Current song ends with… | Next song starts with… | What happens |
|---|---|---|
| a fade-out | a cold (sudden) start | The fade plays out and the next song hits as it's nearly gone |
| a fade-out | a gradual build | Long blend |
| a sudden stop | a sudden start | Clean, short gap (0.3 s) |
| a sudden stop | a gradual build | The build-up starts under the last notes |
| a ringing decay | anything | Medium blend |

All tracks are leveled to the same loudness, and silence at the start and end is trimmed. Hidden tracks after long silences are skipped.

Genres come from your tags. Where a tag is missing or unhelpful, the artist's genre tags from ListenBrainz/MusicBrainz are used, and a song with no genre at all takes the most common genre of its album. You can also set an artist's or album's genre yourself in the library browser.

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
