# Vibe Radio

Vibe Radio turns a Windows PC and your own music library into a 24/7 internet radio station. It:

- plays each artist at most once every 3 hours (you can change this),
- mostly plays each artist's best-known songs, with deeper cuts mixed in,
- chooses each next song so the segue works, and keeps moving between genres and decades,
- can be heard by anyone who has your address, on a page that shows the current song, a progress bar and the recently played list.

## What it does

**The music**
- **Smart segues:** every song is analysed (loudness, tempo, key, brightness, how it starts and ends), and each next song is picked and mixed so the join sounds natural.
- **Genres and sub-genres:** songs are sorted into about 60 genres grouped in families (for example *rock* → indie/alternative, hard rock, new wave/power pop…), so the station can move gradually from one style to another.
- **Popularity:** each artist's best-known songs come up more often. Rankings come free from Deezer and ListenBrainz (no account needed), or from Plex's play counts if you use Plex.
- **New releases**, a **boost list** (artists and albums you want more of), **bans** (songs, artists or albums you never want), **likes** from listeners, and a **live albums** slider.
- **Connected tracks:** songs that run into each other on an album always play together, with no gap.
- **Duplicates** count as one song (the original-album version is preferred), **non-songs** (intros, skits, interviews) are skipped, and **holiday music** plays only in season.

**Programming**
- **Scheduled shows** (for example *"Jazz Hour, Sundays 8–9 PM"*) that play from a genre, a style, a decade, a year, an artist or a folder, with optional **opening and closing clips**. Shows start and end on time.
- **Station hours:** the station can go off the air by itself overnight and come back in the morning, with sign-off and sign-on clips.
- **Station ID clips** between songs, and optional **time-of-day moods** (calmer at night, livelier in the morning).
- **Listener requests** (optional, with your approval).

**Your controls**
- **Status tab:** what's on now, the next songs with their expected times, **+ Insert here** to put any song anywhere in the line-up, and **Why this song?** to see what got each song picked.
- **Library browser**, **Stats**, **nightly backups**, an optional **private station** link, and cover art fetched online when an album has none.
- **Optional Plex support:** if you run Plex Media Server, the station can use Plex's play counts, genres and sound fingerprints.

**For listeners:** a simple player page, "up next", a like button, lock-screen and car-display controls (such as CarPlay) with the song's cover, and "Add to Home Screen" so it works like an app.

Every feature can be switched on or off under **Settings** on the admin page, and the **Help** tab explains each one.

Everything runs on your Windows PC. It uses its own private copy of Python, so **any Python you already have installed is not touched**.

---

## Building the installer (one time)

You get Vibe Radio as source files. Turning them into `VibeRadio-Setup.exe` takes one step on any Windows 10/11 PC with internet:

1. Unzip the folder anywhere, for example your Downloads folder.
   If Windows blocks the files, right-click the zip, choose **Properties**, tick **Unblock**, and unzip again.
2. Double-click **Build-Setup.bat** and approve the administrator prompt.
   It downloads Python, ffmpeg and the free Inno Setup compiler, packs everything together, and creates
   **`dist\VibeRadio-Setup.exe`** (about 120 MB). It takes a few minutes and opens the folder when done.

The installer works offline, so you can copy it to another PC or keep it for reinstalls.

## Installing

1. Double-click **VibeRadio-Setup.exe**.
   Because it isn't digitally signed, Windows may say "Windows protected your PC". Click **More info → Run anyway**.
2. Follow the wizard. **`C:\Vibe Radio`** is the recommended folder. Folders inside "Program Files" are locked by Windows,
   which makes adding clips or editing the public page awkward.
3. On the last screen, leave **Open Vibe Radio now** ticked. The admin page opens on the welcome screen:
   **choose your music folders**, then click **Start scanning**. Nothing is scanned before that.
   If Plex Media Server is on the same PC, the welcome screen also offers **Use Plex's information** (see "Optional: Plex").

The station runs in the background and starts automatically with Windows, even before anyone logs in.

**Start menu → Vibe Radio** has:

| Shortcut | What it does |
|---|---|
| Vibe Radio | Opens the admin page |
| Listen to Vibe Radio | Opens the public player page |
| Start station / Stop station | Starts or stops the background station |
| Troubleshoot (run in a window) | Runs the station in a window with the live log |
| Vibe Radio folder | Opens the install folder (clips, backups, logs) |
| Uninstall Vibe Radio | Removes it (also available in Windows Settings → Apps) |

**Uninstalling:** you'll be asked whether to keep your data (settings, library analysis, history, backups).
Keeping it means a reinstall picks up where you left off. Your music files are never touched.

### What happens on first start

| Step | How long (for a large library of 100,000+ songs) |
|---|---|
| Music starts | within about 2 minutes of clicking Start scanning, from the songs found so far |
| Library scan (reading tags) | 20–60 minutes; the station widens to new songs every couple of minutes |
| Sound analysis (smart segues, volume leveling) | starts after the scan, one or two songs per artist first so the whole library benefits within hours; all of it takes a day or two at low priority |
| Popularity lookups (a few thousand artists) | an hour or two |

Smaller libraries are much quicker. Songs that aren't analysed yet still play, with plain crossfades.

Make sure the PC doesn't go to sleep: Settings → System → Power & sleep → set **Sleep** to **Never**. Turning the screen off is fine.

## Your two web pages

| Page | Address | Who can open it |
|---|---|---|
| **Public page** (player, now playing, recently played) | `http://<your-pc>:8000/` | Anyone who can reach the port |
| **Admin page** | `http://localhost:8001/`, or `http://<your-pc's-local-IP>:8001/` from another device at home | Your home network only |

Media players such as VLC, foobar2000 and Winamp can play the stream directly from `http://<address>:8000/stream`, and they show the song titles too.

On a phone, open the public page and choose **Share → Add to Home Screen** for an app-like icon.

---

## Letting people outside your home listen

**Just you, from anywhere:** install the free **Tailscale** app on the station PC and on your phone, signed in to the same account. Your phone can then reach both pages from anywhere, and nothing is opened on your router. In the Tailscale phone app, turn on **VPN On Demand** so it connects by itself.

**Friends and others:**
1. **Give the PC a fixed local address.** In your router's settings, use "DHCP reservation" (sometimes called "static lease") for this PC. The installer prints the PC's current address.
2. **Forward the port.** In the router's "Port forwarding" (or "Virtual server") page, forward **TCP 8000** to the PC's address.
   **Never forward 8001** (the admin port).
3. **Find your public IP.** Search "what is my IP" from any device on your home network. Listeners use `http://YOUR.PUBLIC.IP:8000/`.
4. **Optional:** most home IPs change from time to time. A free dynamic-DNS name (for example from duckdns.org) gives you a stable address like `http://myradio.duckdns.org:8000/`. Many routers have a built-in DDNS client for this.
5. **Optional:** to keep it to people you choose, turn on **Settings → Listeners → Private station**. The link then only works with your key in it.

You can test from your phone with Wi-Fi turned off.

**Bandwidth:** each listener uses about 192 kbps of your upload. A 10 Mbps upload comfortably handles 30 or more listeners.

**A note on music licensing:** streaming copyrighted music to the public generally requires licenses (in the US, through SoundExchange and the performing-rights organizations). Sharing the link with a few friends is low-key, but keep it in mind before you publicize a station widely. This is not legal advice.

---

## Music folders

Use the **Music folders** tab on the admin page to include or exclude folders at any time, then click **Save folders**. A rescan starts automatically.

- The library is rescanned every 6 hours by default (**Settings → Library**). A rescan notices files that were added, removed or changed, including edited tags.
- To pick up changes straight away, open the folder tree to the album's folder and click **Rescan** (checks just that folder) or **Re-read tags** (reads every file's tags again, for tag editors that keep the original file date).
- If your music is on an external USB drive, keep its drive letter the same. When it's unplugged, its songs are skipped, not forgotten.

## Changing the port

Go to **Settings → Stream** and change **Public port** and/or **Admin port**, click **Save settings**, then **Restart** (top of the Status tab, or the yellow banner). The Windows Firewall is updated automatically on every start; the Status tab shows the result.
If you changed the public port, update the port forward on your router to match. If you changed the admin port, the admin page moves there; you're redirected automatically.

## Settings

Every setting is on the admin page under **Settings**. Most changes take effect right away; ports, bitrate and the public page folder need a restart. The settings are also stored in `data\settings.json`.

Weightings are **sliders** with a plain label at each end. Under each slider a line says what the current position means (for example *"Live songs play 30% as often as studio songs"*), plus the default and a **reset** link. Settings with units (seconds, hours, dB, ports) are number boxes.

The main ones:

| Setting | Default | What it does |
|---|---|---|
| Artist cooldown | 3 hours | Minimum time before an artist plays again |
| Song cooldown | 3 days | Minimum time before the same song plays again |
| Album cooldown | off | Useful for compilations |
| Share of popular tracks | about 70% | The rest are deep cuts |
| What counts as a hit | balanced | Slide right to count only each artist's very biggest songs |
| Max songs in a row from one genre | 3 | Counts sub-genres: after this, the station is strongly pushed to another genre |
| Genre-change push / Era-change push | moves on after a few songs / gentle | How hard the station is pushed to keep moving between genres and decades |
| Genre jump size | prefers related genres | Left: anything can follow anything. Right: steps go to related genres, so big changes happen over a few songs |
| Sound-alike weight | light | Only with Plex's sound fingerprints: how much the next song has to *sound* like the current one |
| Live albums | 30% | How often songs from live albums play compared with studio songs (*Never* leaves them out) |
| Segue weights | – | How much energy, tempo, brightness, rhythm and key matter when matching songs |
| Randomness | a little variety | Slide right for less predictable choices |
| New-release boost | about 2× | How much more often this year's and last year's releases play (original-release year in your tags) |
| Crossfade lengths, gap, target loudness | – | Fine-tuning for how transitions sound |
| Station IDs | about every 5 songs | How often a station ID clip plays |
| Station hours | off | Lets the station go off the air at set times (set them on the Shows tab) |

---

## Using the admin page

### Status tab

- **On air:** the song playing now with a progress bar, how many people are listening (and today's peak), and any show, clip or off-air state.
- **Coming up:** the next 5 songs with roughly when each will play (*~8:04 PM*). Each has Skip, Never play this song/artist, and Boost. Skipping a planned song re-chooses the songs after it so the segues still fit.
- **Putting a song anywhere in the line-up:** click **+ Insert here** between two songs, search, and click the song. Or, in search results or the library browser, choose **Actions → Add to line-up…** and pick the spot. The songs after it are chosen again so the segues fit around it, and songs you add yourself skip the artist cooldown. **Play next** still works as before.
- **Why this song?** Click the *why:* tag on the song playing or any upcoming song. A panel shows a one-line summary, then each thing that counted (the join with the previous song, the genre step, shared styles, sound match, popularity, keeping genres and decades moving, fitting the schedule, chance) with a bar showing whether it helped or held the song back compared with the other songs it was chosen from. It also lists boosts, show and live-album effects, how many songs it was chosen from, and the runners-up. Details are kept for the line-up and the last songs played, not across a restart.

### Restart, Stop and going off the air

| Button | What happens | How it comes back |
|---|---|---|
| **Restart** (top of the On air box) | The station restarts; the stream drops for a few seconds | By itself |
| **Stop** (top of the On air box) | Everything turns off: music, stream **and the admin page** | **Start menu → Vibe Radio → Start station** on the station PC, or a PC restart |
| **Go off air now** (Status tab, with station hours) | After the current song the music and stream stop, but the admin page and background jobs keep running | At the next scheduled on time, or **Go on air now** |

### Library browser (Library & boosts tab)

Artists A–Z → albums → tracks, with a genre filter. Every level has an **Actions** menu: ban or unban, boost, play next, add to the line-up, set a genre, and for live albums **Always allow this live album**. Banned songs, artists and albums are listed separately with Undo.

### Stats tab

Songs played, hits vs deep cuts, most-played artists, the **genre mix** (by genre and by family), decades, listeners by hour, most-liked songs and requests, for a period you choose.

The admin page is never kept in your browser's cache, so after an update a normal reload shows the new version.

---

## Shows and station hours

### Scheduled shows (Shows tab)

A show is a recurring block, for example *"Jazz Hour, Sundays 8–9 PM"*. During a show, most songs (the share you choose, 80% by default) come from what the show plays from:

| Plays from | Example |
|---|---|
| a genre family, or one sub-genre | *all jazz*, or just *swing/big band* |
| a style (detailed tags, comma-separated) | *motown, northern soul* |
| a decade | *1980* |
| a year, or a range of years | *1999*, or *1995-1999* |
| an artist | *Ella Fitzgerald* |
| a folder | a folder of your music |

The size line under the choice says how many artists and songs match. Cooldowns still apply, so a narrow show (one artist, one year) mixes in other music once its songs need a break.

**Shows start and end on time.** The line-up is planned by when each song will actually play, so a show's songs are chosen ahead of time. In the last 15 minutes before a show starts or ends, the station prefers songs whose lengths land right on that minute. Songs are never cut short; usually a show starts within its scheduled minute.

**Opening and closing clips:** each show can have an opening and a closing clip (MP3/WAV in the `show_clips` folder, or uploaded with the button in the show editor, which works from a phone too). They play in full, like station IDs. Between back-to-back shows you hear the first show's closing clip, then the next one's opening clip. While a clip plays, the public page and lock screen show "*Show name* · opening" or "· closing".

Tip: change a show's times well before it starts (20 minutes or more). Changing them while its songs are already planned can make its closing clip play once at the wrong moment.

### Station hours (going off the air)

Turn on **Settings → Shows → Station hours**, then on the Shows tab add one or more off times, for example *off 1:00 AM, back on 7:00 AM, every day* (times past midnight are fine), and optionally pick a **sign-off clip** and a **sign-on clip**.

- Before the off time, the last songs are fitted to end on that minute (never cut), then the sign-off clip plays and the stream stops.
- Listeners are disconnected and see **"Off the air · back at 7:00 AM"** on the public page. A listener who was playing starts again by itself when the station comes back (on an iPhone, a tap on Listen may be needed).
- The admin page and background jobs (analysis, lookups, scans) keep running while it's off.
- At the on time, the sign-on clip plays and the music starts again.
- **Go on air now** keeps it on until the next off time; **Go off air now** takes it off after the current song, until the next scheduled on time.
- Requests made while it's off wait for the morning. Shows scheduled during off hours are skipped.

---

## Genres

Every song gets a genre. Genres are grouped in families, and each family also has a general genre (named like the family) for songs that can't be placed more precisely:

| Family | Sub-genres |
|---|---|
| rock | indie/alternative, hard rock, new wave/power pop, garage/psych, glam/proto-punk, rockabilly/surf, shoegaze/dream pop, math/post-rock, krautrock/art rock |
| pop | singer-songwriter, oldies/'60s pop |
| soul/funk | funk, disco, r&b, doo-wop, gospel |
| hip hop | – |
| electronic | synth-pop, techno/house, ambient, drum & bass, trip-hop |
| jazz | swing/big band |
| blues | – |
| country/folk | country, folk, americana/alt-country, bluegrass |
| reggae/ska | ska/rocksteady, 2 tone, dub |
| latin/world | – |
| classical | – |
| soundtrack | – |
| metal | thrash/speed, death/black, doom/stoner, grindcore, crossover |
| punk | hardcore, post-punk/goth, pop-punk/emo, anarcho/crust, oi/street punk, garage punk, ska-punk, post-hardcore |
| noise/industrial | noise rock, no wave, darkwave/coldwave, noise/experimental |

**Where a song's genre comes from**, first match wins:
1. a genre you set yourself for the album, then for the artist (**Actions → Set genre…** in the library browser),
2. the genre tags in your music files,
3. the artist's genre tags from ListenBrainz/MusicBrainz, or Plex's genres and styles,
4. the most common genre of the song's album.

A specific tag decides directly ("Shoegaze", "Delta Blues", "Bebop"). A vague one like "Rock" or "Electronic" is made more specific by the artist's Plex styles or ListenBrainz/MusicBrainz tags when they say more; otherwise the song stays the family's general genre. Hover an artist's genre in the library browser to see where it came from.

**How the station uses them:** the rules for songs in a row, genre changes and jump size work on sub-genres, so *indie/alternative → hard rock* is a change. Steps within a family, and between a few closely related sub-genres in different families (for example *synth-pop* and *new wave/power pop*), count as small. Neighbouring families are a medium step; anything else is a big jump. Shows and the library filter can use a whole family ("all rock") or one sub-genre.

---

## Optional: Plex

**This is optional.** Vibe Radio works fully without Plex. If you already run **Plex Media Server**, the station can read what Plex knows and skip most of the slow online lookups. Everything is read **read-only**: nothing in Plex is changed.

On a new install, the welcome screen shows **Use Plex's information** (ticked) when Plex is found on the PC; untick it to leave Plex out. Later, **Settings → Plex** has two separate switches:

- **Use Plex's information**, read from Plex's library database:
  - **Popularity:** Plex's play count for each song, ranked within each artist. Deezer and ListenBrainz only fill in songs Plex has no count for.
  - **MusicBrainz IDs** for artists, so those artists skip the slow MusicBrainz lookups. When Plex gives an artist a new or corrected ID, its ListenBrainz genres and ranking are looked up again.
  - **Genres and styles** for artists and albums. They fill in songs with no genre, make vague genres more specific (see "Genres"), help judge which artists are alike, and appear as suggestions for style shows. Plex's very broad genres (*Pop/Rock*, *Rap*, *Electronic*…) are only used for the family, so two artists don't count as alike just because both are "Pop/Rock".
  - **Similar artists:** moving to an artist Plex lists as similar counts as a natural next step.
  - **Album types:** albums Plex marks as *Compilation* or *Live* are treated as such.
  - On a new install, Plex's information is read once the first library scan is done. Artists that Plex no longer lists lose their old Plex data at the next read.
- **Use Plex's sound fingerprints** (needs **Plex Pass** with **sonic analysis** turned on for your music library): Plex has listened to every song and stored a fingerprint of how it sounds (instruments, distortion, vocals, production). Each next song then also has to *sound* like a natural follow-on, not just match in loudness, tempo and key. Adjust with **Settings → Flow → Sound-alike weight**; it's strong, so small moves go a long way.

**Where the station reads from** (Plex's data folder, usually `C:\Users\<you>\AppData\Local\Plex Media Server`, found automatically; otherwise set **Settings → Plex → Plex data folder**), all in `Plug-in Support\Databases`:
- `com.plexapp.plugins.library.db`: Plex's library (needed for both)
- `Music Analysis <n>\Track.tree` and `Mapping.db`: the sound fingerprints

**Plex on another computer:** copy those files from the Plex computer, upload them on the **Library & boosts** tab (Plex → "Plex is on another computer"; the library database alone is enough for the information), and turn on **Settings → Plex → Plex is on another computer**. Upload them again after Plex has added or analysed music.

**Matching:** songs are matched to Plex by file path, or by artist folder, album folder and file name when Plex sees the music through a different drive letter or network path; artists by name. Songs Plex doesn't know are handled as usual. The station checks Plex every hour for new sound fingerprints, re-reads Plex's information after a scan finds new songs and once a day, and **Read Plex's files now** on the Library tab reads everything straight away.

---

## Other features

- **Station IDs:** put short clips (MP3/WAV) in the `station_ids` folder; one plays about every 5 songs. Each clip plays in full, never faded or mixed under the next song. It may start over the very end of a song that fades out, like a DJ talking over an outro. If the folder is empty, songs just keep playing.
- **Likes:** listeners tap ♥ on the public page (once per song each; tap again to take it back). Likes show on the Status and Stats tabs and can give well-liked songs a small boost (**Settings → New music & favorites → Boost from likes**). New likes count within a few minutes.
- **Requests** (off by default): listeners can search and request a song, limited to one every 30 minutes each. By default requests wait for your approval on the Status tab.
- **Live albums:** an album counts as live when Plex marks it *Live* or its name clearly says so ("Live at…", "Live in…", "(Live)", "Live!", "in Concert", "Unplugged", "Bootleg"). A title that merely contains the word, like *Live Forever*, doesn't count. If an album is marked live by mistake, or it's a live album you like, choose **Actions → Always allow this live album** in the library browser.
- **Connected tracks:** songs that run into each other on an album play together with no gap. Connect them yourself, or turn on daily suggestions (**Settings → Connected tracks**) and approve the ones you want; nothing is connected without your say-so. They rely on correct track numbers in your tags.
- **Time-of-day moods** (off by default): calmer, lower-energy songs at night and livelier ones in the morning.
- **Holiday music:** songs with holiday words in the title or album (or in holiday folders you choose) only play in season, and come up a bit more often then.
- **Backups:** saved nightly to the `backups` folder (14 kept). To restore: Stop station, copy `station.db` and `settings.json` from a backup zip into `data`, delete `station.db-wal` and `station.db-shm` if present, then Start station. The steps are also inside each zip.
- **Popularity lookups** run in the background: Deezer (fast, every artist), MusicBrainz (about one request a second; only artists with at least 3 songs, adjustable) and ListenBrainz genre tags. They carry on by themselves after network trouble.
- **Import MusicBrainz IDs** (Library & boosts tab): if another program has already matched your artists to MusicBrainz and keeps them in a SQLite database, the station can take those confirmed IDs and skip the slow lookups. Only the artist list is read.
- **Admin page away from home:** use Tailscale (see "Letting people outside your home listen"). Never forward the admin port. You can also set an **admin password** in Settings → Stream.
- **Fast startup:** the station keeps a copy of its song list (`data\songlist.cache`), so after a restart music is back within seconds.
- **Hang reports:** if the station stops answering or the audio stops for about 30 seconds, a "HANG REPORT" showing what every part was doing is written to `data\logs\station.log`.

---

## Updating

Most updates come as a small **patch zip**, named like `VibeRadio-Patch-1.0.1-to-1.0.2.zip`:

1. Unzip it.
2. Right-click **Apply-Patch.bat** → **Run as administrator**.

It stops the station, checks the installed version (the `VERSION` file in the Vibe Radio folder), backs up the files it replaces into the `patch-backup` folder, copies the new ones in and starts the station again. Apply patches in order: a patch only applies to the version it was made for.

**Full update:** build a newer `VibeRadio-Setup.exe` from the source (Build-Setup.bat) and run it. Your settings, library analysis and history are kept.

If you've redesigned the public page, keep your copy in its own folder (see below), because updates replace `web\public`.

## Redesigning the public page

The public page is just `web\public\index.html`, `style.css` and `app.js`. Edit them freely; changes show up on the next refresh.
`web\public\THEMING.md` describes the data the page can use (`/api/nowplaying`, `/stream`, `/api/art/<id>`).
To keep the original, copy the folder (for example to `web\mytheme`), edit the copy, and set **Settings → Stream → Public page folder** to `web/mytheme`.

---

## How it picks songs

1. **Hard rules first:** anything that breaks the artist, song or album cooldowns is filtered out, along with banned songs, artists and albums, and very short or very long tracks. Songs on live albums get fewer chances (**Live albums** slider).
2. **Hit or deep cut:** about 70% of the time it picks from each artist's best-known songs, otherwise from the rest. Boosts, likes, new releases and in-season holiday songs come up more often.
3. **Segue score:** it compares how the current song *ends* with how each candidate *begins*: loudness after leveling, tempo (half or double time counts as close), brightness, how busy it is, and musical key.
4. **Sounds alike (optional, with Plex):** if Plex's sound fingerprints are available, candidates that sound like the current song overall score higher. Artists Plex lists as similar count as a close step too.
5. **Keep moving:** candidates in the same sub-genre as the last few songs lose points, and after 3 in a row they lose a lot. The same applies, more gently, to staying in one decade. Steps go preferably to related genres and between artists that share detailed tags, so big changes of style happen over two or three songs. That's how it can go from a jazz standard to a soul ballad to a blues number without a jarring jump: each step is close in feel, while the genre keeps changing.
6. **Fitting the schedule:** shortly before a show starts or ends, or the station goes off the air, songs whose lengths land on that minute are preferred.
7. It picks randomly among the top few, so the station doesn't get predictable.

**Why this song?** on the Status tab shows all of this for any song in the line-up.

**Transitions** depend on how the songs actually end and start:

| Current song ends with… | Next song starts with… | What happens |
|---|---|---|
| a fade-out | a cold (sudden) start | The fade plays out and the next song hits as it's nearly gone |
| a fade-out | a gradual build | Long blend |
| a sudden stop | a sudden start | Clean, short gap (0.3 s) |
| a sudden stop | a gradual build | The build-up starts under the last notes |
| a ringing decay | anything | Medium blend |

Station IDs and show clips always play in full, never mixed under a song. All tracks are leveled to the same loudness, and silence at the start and end is trimmed. Hidden tracks after long silences are skipped.

---

## Troubleshooting

- **The log** is at `data\logs\station.log`.
- **The admin page shows 0 tracks:** check the **Music folders** tab and that the drive is connected.
- **Some songs show as "failed to analyze":** they're usually damaged files or unusual formats. They still play, with plain crossfades. **Retry failed analyses** on the Status tab tries them again.
- **A tag change doesn't show up:** use **Rescan** or **Re-read tags** on that folder in the Music folders tab.
- **Popularity lookups say "network problem":** the station retries by itself every 15 minutes.
- **The phone's player is a few seconds behind the admin page:** that's normal. Players keep a few seconds of the stream buffered (more on mobile data). The public page's progress bar allows for it.
- **Outside listeners can't connect, but it works at home:** check the router's port forward, and test with your phone off Wi-Fi. Some internet providers (CGNAT) don't allow incoming connections; if so, ask them for a public IP, or use Tailscale.
- **A patch seems stuck on "Stopping the station":** click in its window and press Esc (clicking in a PowerShell window pauses it). If it's still stuck after a minute, close it, use **Start menu → Vibe Radio → Stop station**, and run Apply-Patch.bat again; that's safe.
- **Firewall "could not update"** on the Status tab: run VibeRadio-Setup.exe again (it keeps everything).
- **Starting over:** Stop station, delete the `data` folder in the Vibe Radio folder, then Start station. Your settings are lost, everything is rescanned and reanalysed, and you'll see the folder setup screen again.

## Folder layout

Source folder (what you build from):
```
Build-Setup.bat        builds dist\VibeRadio-Setup.exe
installer\             installer script, icon, build script
station\               the program (Python)
web\public\            the public page (redesign freely)
web\admin\             the admin page
setup\service.ps1      starts/stops the background station (used by the shortcuts)
tools\                 optional helper scripts
patch\                 tools for making patch zips (not needed to build or run the station)
```

Installed (C:\Vibe Radio):
```
station\, web\, setup\  the program
runtime\              private Python and ffmpeg
data\                 database, settings, logs, cached cover art
station_ids\          your station ID clips (optional)
show_clips\           show opening/closing clips and sign-off/sign-on clips (optional)
backups\              nightly backups
patch-backup\         files replaced by patches (safe to delete once an update works)
VERSION               the installed version
```
