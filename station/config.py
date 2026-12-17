"""Settings: schema, defaults, loading and saving.

Every setting the admin page shows is defined in SCHEMA below, so adding a
setting here makes it appear on the admin page automatically.
"""
import json
import os
import re
import threading

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
LOG_DIR = os.path.join(DATA_DIR, "logs")
DB_PATH = os.path.join(DATA_DIR, "station.db")
SETTINGS_PATH = os.path.join(DATA_DIR, "settings.json")
RUNTIME_DIR = os.path.join(BASE_DIR, "runtime")

# Each entry: key, group, label, type, default, help, extra options.
# types: int, float, bool, str, list (list of strings, one per line), password
SCHEMA = [
    # ---- Library
    dict(key="setup_complete", group="Library", label="First-run setup finished", type="bool", default=False, hidden=True),
    dict(key="music_folders", group="Library", label="Music folders", type="list", default=[], custom=True,
         help="Chosen on the Music folders tab. Subfolders are included."),
    dict(key="exclude_folders", group="Library", label="Excluded folders", type="list", default=[], custom=True,
         help="Chosen on the Music folders tab. Anything inside these is skipped."),
    dict(key="file_extensions", group="Library", label="File types", type="str",
         default=".mp3,.flac,.m4a,.ogg,.opus,.wma,.wav",
         help="Comma-separated list of file extensions to include."),
    dict(key="rescan_hours", group="Library", label="Rescan every (hours)", type="float", default=6, min=0.5, max=168,
         help="How often to look for new, changed or deleted files."),
    dict(key="min_track_seconds", group="Library", label="Shortest track allowed (seconds)", type="int", default=60, min=0, max=600,
         help="Skips intros, skits and other very short tracks."),
    dict(key="max_track_seconds", group="Library", label="Longest track allowed (seconds)", type="int", default=1200, min=60, max=7200),
    dict(key="skip_nonsongs", group="Library", label="Skip non-songs (intros, skits, interviews…)", type="bool", default=True,
         help="Skips tracks whose title contains one of the words below."),
    dict(key="nonsong_words", group="Library", label="Non-song title words", type="list",
         default=["intro", "outro", "interlude", "skit", "interview", "hidden track", "silence", "untitled", "commentary",
                  "spoken", "dialogue", "segue", "reprise (spoken)", "radio spot", "voicemail"],
         help="One per line. Matched as whole words in the song title, ignoring case."),
    dict(key="treat_duplicates_as_same", group="Library", label="Treat duplicates as the same song", type="bool", default=True,
         help="The same song on an album, a best-of and a compilation counts as one song for the song cooldown."),
    dict(key="prefer_original_versions", group="Library", label="Prefer the original-album version", type="bool", default=True,
         help="When a song exists on its original album and on compilations, usually play the original."),

    # ---- Rotation
    dict(key="artist_cooldown_hours", group="Rotation", label="Artist cooldown (hours)", type="float", default=3, min=0, max=168,
         help="An artist will not play again until this much time has passed."),
    dict(key="song_cooldown_days", group="Rotation", label="Song cooldown (days)", type="float", default=3, min=0, max=365),
    dict(key="album_cooldown_hours", group="Rotation", label="Album cooldown (hours)", type="float", default=0, min=0, max=720,
         help="0 = off. Useful for compilations with many artists."),

    # ---- Popularity
    dict(key="hits_ratio", group="Popularity", label="Share of popular tracks", type="float", default=0.7, min=0, max=1, step=0.05,
         help="How many songs are an artist's well-known ones; the rest are deeper cuts."),
    dict(key="hit_threshold", group="Popularity", label="What counts as a hit (0-1)", type="float", default=0.5, min=0.05, max=0.95, step=0.05,
         help="Higher = only an artist's very biggest songs count as hits."),
    dict(key="use_deezer", group="Popularity", label="Use Deezer rankings", type="bool", default=True),
    dict(key="use_listenbrainz", group="Popularity", label="Use ListenBrainz rankings", type="bool", default=True),
    dict(key="plex_enabled", group="Plex", label="Use Plex's sound fingerprints (sonic analysis)", type="bool", default=True,
         help="Plex Media Server with Plex Pass can analyse how every track sounds. Vibe Radio reads that, read-only, "
              "so segues also sound alike. Nothing in Plex is changed."),
    dict(key="plex_info_enabled", group="Plex", label="Use Plex's information (popularity, genres, styles, similar artists, album types)",
         type="bool", default=True,
         help="Read from Plex, read-only: how popular each song is, artist and album genres and styles, similar artists and "
              "which albums are live or compilations. Online lookups then only fill what Plex doesn't know."),
    dict(key="plex_data_folder", group="Plex", label="Plex data folder (leave empty to find it automatically)", type="str", default="",
         help="Usually C:\\Users\\<you>\\AppData\\Local\\Plex Media Server"),
    dict(key="plex_use_uploaded", group="Plex", label="Plex is on another computer: use the files uploaded on the Library tab",
         type="bool", default=False),
    dict(key="mb_min_songs", group="Popularity", label="Look up on MusicBrainz only artists with at least this many songs", type="int",
         default=3, min=1, max=50,
         help="Artists with fewer songs (mostly one-offs on compilations) still get a Deezer popularity score; their genre "
              "comes from the song's own genre tag or the rest of the album. Lower = more lookups, which MusicBrainz allows only about one a second."),
    dict(key="popularity_refresh_days", group="Popularity", label="Refresh popularity every (days)", type="float", default=30, min=1, max=365),
    dict(key="contact_email", group="Popularity", label="Contact email for MusicBrainz (optional)", type="str", default="",
         help="MusicBrainz asks apps to identify themselves. Only sent to MusicBrainz."),

    # ---- Flow
    dict(key="genre_run_limit", group="Flow", label="Max songs in a row from one genre", type="int", default=3, min=1, max=20,
         help="After this many, the station is strongly pushed into another genre."),
    dict(key="genre_drift_strength", group="Flow", label="Genre-change push (0-1)", type="float", default=0.6, min=0, max=1, step=0.05),
    dict(key="sonic_weight", group="Flow", label="Sound-alike weight (0-1)", type="float", default=0.2, min=0, max=1, step=0.05,
         help="How much Plex's sound fingerprints count: the next song should sound like a natural follow-on overall (instruments, distortion, vocals). Needs Plex's sonic analysis (Settings → Plex)."),
    dict(key="live_share", group="Flow", label="Live albums", type="float", default=0.3, min=0, max=1, step=0.05,
         help="How often songs from live albums play compared with studio songs. An album counts as live if Plex says so or its "
              "name clearly says so (Live at…, (Live), Unplugged, in Concert). Live albums you like, or albums marked live by mistake, can be set to 'Always allow' in the library browser."),
    dict(key="genre_jump", group="Flow", label="Genre jump size (0-1)", type="float", default=0.6, min=0, max=1, step=0.05,
         help="Whether the station moves to a neighbouring genre (punk → rock → blues) so big changes happen over a few songs, or can jump anywhere."),
    dict(key="era_drift_strength", group="Flow", label="Era-change push (0-1)", type="float", default=0.3, min=0, max=1, step=0.05),
    dict(key="smoothness_importance", group="Flow", label="Importance of smooth segues (0-2)", type="float", default=1.0, min=0, max=2, step=0.05),
    dict(key="weight_energy", group="Flow", label="Segue weight: energy/loudness", type="float", default=1.0, min=0, max=3, step=0.1),
    dict(key="weight_tempo", group="Flow", label="Segue weight: tempo", type="float", default=0.7, min=0, max=3, step=0.1),
    dict(key="weight_brightness", group="Flow", label="Segue weight: brightness/tone", type="float", default=0.5, min=0, max=3, step=0.1),
    dict(key="weight_rhythm", group="Flow", label="Segue weight: busyness/rhythm", type="float", default=0.5, min=0, max=3, step=0.1),
    dict(key="weight_key", group="Flow", label="Segue weight: musical key", type="float", default=0.4, min=0, max=3, step=0.1),
    dict(key="randomness", group="Flow", label="Randomness (0-1)", type="float", default=0.15, min=0, max=1, step=0.05,
         help="How often the station picks something other than the best-scoring next song."),
    dict(key="candidates_considered", group="Flow", label="Songs considered per pick", type="int", default=400, min=20, max=5000),
    dict(key="pick_from_top", group="Flow", label="Pick randomly from the best N", type="int", default=5, min=1, max=50),

    # ---- Transitions
    dict(key="max_overlap_seconds", group="Transitions", label="Longest crossfade (seconds)", type="float", default=8, min=0.5, max=10, step=0.5),
    dict(key="standard_overlap_seconds", group="Transitions", label="Standard crossfade (seconds)", type="float", default=3, min=0, max=10, step=0.5),
    dict(key="cold_gap_seconds", group="Transitions", label="Gap between abrupt ending and abrupt start (seconds)", type="float", default=0.3, min=0, max=3, step=0.05),
    dict(key="skip_fade_seconds", group="Transitions", label="Fade-out when skipping (seconds)", type="float", default=1.5, min=0.1, max=5, step=0.1),
    dict(key="target_loudness_db", group="Transitions", label="Target loudness (dB)", type="float", default=-16, min=-30, max=-8, step=0.5,
         help="All tracks are leveled to this. Lower = quieter but more headroom."),
    dict(key="max_gain_db", group="Transitions", label="Max volume boost (dB)", type="float", default=10, min=0, max=20, step=0.5),

    # ---- Stream
    dict(key="station_name", group="Stream", label="Station name", type="str", default="Vibe Radio"),
    dict(key="public_port", group="Stream", label="Public port", type="int", default=8000, min=1024, max=65535, restart=True,
         help="The port listeners connect to. If you change it, also change the port forward on your router (see Help)."),
    dict(key="admin_port", group="Stream", label="Admin port", type="int", default=8001, min=1024, max=65535, restart=True,
         help="Do NOT forward this port. After a restart the admin page moves to this port."),
    dict(key="bitrate_kbps", group="Stream", label="Bitrate (kbps)", type="int", default=192, min=64, max=320, restart=True),
    dict(key="max_listeners", group="Stream", label="Max listeners", type="int", default=20, min=1, max=500),
    dict(key="recent_tracks_shown", group="Stream", label="Recently played tracks shown", type="int", default=20, min=0, max=100),
    dict(key="theme_folder", group="Stream", label="Public page folder", type="str", default="web/public", restart=True,
         help="Folder with the public page's HTML/CSS/JS. Relative to the station folder, or a full path."),
    dict(key="admin_password", group="Stream", label="Admin password (optional)", type="password", default="",
         help="Extra protection for the admin page. Leave blank for none."),

    # ---- New music & favorites
    dict(key="new_boost", group="New music & favorites", label="New-release boost (0-1)", type="float", default=0.5, min=0, max=1, step=0.05,
         help="Extra plays for this year's releases (uses the original-release year in your tags)."),
    dict(key="new_years", group="New music & favorites", label="Counts as new for (years)", type="int", default=2, min=1, max=10,
         help="2 = this year and last year. The boost fades out over this many years."),
    dict(key="boosts_enabled", group="New music & favorites", label="Use the boost list", type="bool", default=True,
         help="Artists and albums you've boosted on the Library tab come up more often."),
    dict(key="likes_enabled", group="New music & favorites", label="Listener like button", type="bool", default=True),
    dict(key="like_boost", group="New music & favorites", label="Boost from likes (0-1)", type="float", default=0.1, min=0, max=1, step=0.05,
         help="Extra plays for songs listeners liked (counts up to 10 likes)."),

    # ---- Connected tracks
    dict(key="keep_connected", group="Connected tracks", label="Keep connected tracks together", type="bool", default=True,
         help="Songs that run straight into the next track on the album (e.g. Eruption → You Really Got Me) always play together, with no gap."),
    dict(key="suggest_connected", group="Connected tracks", label="Look for connected-track suggestions once a day", type="bool", default=False,
         help="Suggestions are never used until you approve them (Library & boosts tab). You can also run the search yourself there, or connect tracks by hand."),
    dict(key="suggest_skip_live", group="Connected tracks", label="Leave live albums out of suggestions", type="bool", default=True,
         help="Live albums usually run together through crowd noise; this keeps them out of the suggestion list."),

    # ---- Time of day
    dict(key="moods_enabled", group="Time of day", label="Time-of-day moods", type="bool", default=False),
    dict(key="night_start", group="Time of day", label="Calmer from (HH:MM)", type="str", default="22:00"),
    dict(key="night_end", group="Time of day", label="Calmer until (HH:MM)", type="str", default="06:00"),
    dict(key="night_strength", group="Time of day", label="How much calmer (0-1)", type="float", default=0.5, min=0, max=1, step=0.05),
    dict(key="morning_start", group="Time of day", label="Livelier from (HH:MM)", type="str", default="06:00"),
    dict(key="morning_end", group="Time of day", label="Livelier until (HH:MM)", type="str", default="10:00"),
    dict(key="morning_strength", group="Time of day", label="How much livelier (0-1)", type="float", default=0.3, min=0, max=1, step=0.05),

    # ---- Holiday music
    dict(key="holiday_enabled", group="Holiday music", label="Holiday music only in season", type="bool", default=True,
         help="Off = holiday music is treated like everything else."),
    dict(key="holiday_start", group="Holiday music", label="Season starts (MM-DD)", type="str", default="11-25"),
    dict(key="holiday_end", group="Holiday music", label="Season ends (MM-DD)", type="str", default="12-31"),
    dict(key="holiday_words", group="Holiday music", label="Holiday words", type="list",
         default=["christmas", "xmas", "x-mas", "holiday", "noel", "navidad", "hanukkah", "santa", "jingle bell", "sleigh",
                  "rudolph", "mistletoe", "silent night", "deck the halls", "o holy night", "winter wonderland", "frosty"],
         help="A song counts as holiday music if its title, album, genre or folder contains one of these."),
    dict(key="holiday_folders", group="Holiday music", label="Holiday folders (optional)", type="list", default=[],
         help="Everything in these folders counts as holiday music. One full path per line."),
    dict(key="holiday_boost", group="Holiday music", label="In-season boost", type="float", default=2.0, min=1, max=10, step=0.5,
         help="During the season, how much more often holiday songs come up."),

    # ---- Shows
    dict(key="shows_enabled", group="Shows", label="Scheduled shows", type="bool", default=True,
         help="Shows are set up on the Shows tab."),
    dict(key="station_hours_enabled", group="Shows", label="Station hours", type="bool", default=False,
         help="Go off the air by itself at set times (set them up on the Shows tab). The admin page keeps working while it's off."),
    dict(key="show_clip_folder", group="Shows", label="Show clip folder", type="str", default="show_clips",
         help="Opening and closing clips for shows. Relative to the station folder, or a full path. "
              "Clips can also be uploaded from the show editor."),

    # ---- Station IDs
    dict(key="station_ids_enabled", group="Station IDs", label="Play station ID clips", type="bool", default=True,
         help="If the folder below is empty or missing, songs just keep playing."),
    dict(key="station_id_folder", group="Station IDs", label="Station ID folder", type="str", default="station_ids",
         help="Relative to the station folder, or a full path."),
    dict(key="station_id_every", group="Station IDs", label="Play one about every N songs", type="int", default=5, min=1, max=100),

    # ---- Listeners
    dict(key="show_up_next", group="Listeners", label="Show 'Up next' on the public page", type="bool", default=True),
    dict(key="requests_enabled", group="Listeners", label="Listener requests", type="bool", default=False),
    dict(key="requests_need_approval", group="Listeners", label="Requests wait for my approval", type="bool", default=True,
         help="Off = requests play automatically (cooldown rules still apply)."),
    dict(key="request_limit_minutes", group="Listeners", label="One request per listener every (minutes)", type="int", default=30, min=1, max=1440),
    dict(key="private_link", group="Listeners", label="Private station (link with a key)", type="bool", default=False,
         help="Only people with your private link can listen. The link is shown on the Status tab."),
    dict(key="private_key", group="Listeners", label="Private key", type="str", default="",
         help="Part of the private link. Change it to cut off old links. Leave blank to generate one."),
    dict(key="fetch_missing_art", group="Listeners", label="Fetch missing cover art online", type="bool", default=True,
         help="For albums without embedded art or a cover.jpg, download the cover once from the Cover Art Archive."),

    # ---- Backups
    dict(key="backups_enabled", group="Backups", label="Nightly backups", type="bool", default=True),
    dict(key="backup_folder", group="Backups", label="Backup folder", type="str", default="backups",
         help="Relative to the station folder, or a full path (another drive is safest)."),
    dict(key="backup_hour", group="Backups", label="Backup time (hour, 0-23)", type="int", default=4, min=0, max=23),
    dict(key="backup_keep", group="Backups", label="Backups to keep", type="int", default=14, min=1, max=365),

    # ---- Analysis
    dict(key="analysis_workers", group="Analysis", label="CPU cores for analysis", type="int", default=0, min=0, max=64,
         help="0 = automatic (all cores but one). Analysis runs at low priority."),
]

DEFAULTS = {s["key"]: s["default"] for s in SCHEMA}
BY_KEY = {s["key"]: s for s in SCHEMA}


def _coerce(spec, value):
    t = spec["type"]
    if t == "bool":
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    if t == "int":
        v = int(float(value))
    elif t == "float":
        v = float(value)
    elif t == "list":
        if isinstance(value, str):
            value = value.splitlines()
        return [str(x).strip() for x in value if str(x).strip()]
    else:
        return "" if value is None else str(value)
    if "min" in spec:
        v = max(spec["min"], v)
    if "max" in spec:
        v = min(spec["max"], v)
    return v



# Settings shown as sliders on the admin page: (left label, right label, descriptions).
# Descriptions: a list of (up to this fraction of the range, text), or a template using {pct} (value as %) or {x} (value).
SLIDERS = {
    "hits_ratio": ("Mostly deep cuts", "Only the hits", "About {pct}% of songs are an artist's best-known songs"),
    "hit_threshold": ("Most songs count as hits", "Only the biggest hits",
                      [(0.3, "Generous: many songs count as hits"), (0.6, "Balanced"), (1, "Strict: only the best-known few")]),
    "genre_drift_strength": ("Stay in a genre", "Change genre often",
                             [(0.01, "Off: genres can run on as long as they like"), (0.35, "Gentle push to move on"),
                              (0.7, "Moves on after a few songs"), (1, "Changes genre very often")]),
    "sonic_weight": ("Ignore", "Very strong",
                     [(0.01, "Off: Plex's sound fingerprints are ignored"), (0.15, "Light: avoids only the worst mismatches"),
                      (0.35, "Moderate: clearly mismatched sounds are avoided"), (0.6, "Strong: songs mostly sound alike"),
                      (1, "Very strong: songs sound very much alike (may feel samey)")]),
    "genre_jump": ("Anything can follow anything", "Neighbouring genres only",
                   [(0.01, "Any genre can follow any other"), (0.4, "Mostly free, prefers neighbours a little"),
                    (0.75, "Prefers neighbouring genres; big jumps happen over a few songs"), (0.98, "Almost always a neighbouring genre"),
                    (1, "Neighbouring genres only, whenever possible")]),
    "era_drift_strength": ("Stay in an era", "Change era often",
                           [(0.01, "Off"), (0.35, "Gentle push to change decade"), (0.7, "Changes decade fairly often"), (1, "Changes decade very often")]),
    "smoothness_importance": ("Segues don't matter", "Smooth segues above all",
                              [(0.01, "Off: songs are picked without regard to how they join"), (0.35, "Light"), (0.65, "Balanced"),
                               (1, "Smooth segues come first")]),
    "weight_energy": ("Ignore", "Matters a lot", [(0.01, "Ignored"), (0.34, "Normal"), (0.67, "Important"), (1, "Very important")]),
    "weight_tempo": ("Ignore", "Matters a lot", [(0.01, "Ignored"), (0.34, "Normal"), (0.67, "Important"), (1, "Very important")]),
    "weight_brightness": ("Ignore", "Matters a lot", [(0.01, "Ignored"), (0.34, "Normal"), (0.67, "Important"), (1, "Very important")]),
    "weight_rhythm": ("Ignore", "Matters a lot", [(0.01, "Ignored"), (0.34, "Normal"), (0.67, "Important"), (1, "Very important")]),
    "weight_key": ("Ignore", "Matters a lot", [(0.01, "Ignored"), (0.34, "Normal"), (0.67, "Important"), (1, "Very important")]),
    "randomness": ("Always the best match", "Very unpredictable",
                   [(0.01, "Always the best-scoring song"), (0.25, "A little variety"), (0.5, "Plenty of variety"), (1, "Very unpredictable")]),
    "new_boost": ("No extra", "Much more often", {"tpl": "This year's releases come up about {n}× as often", "a": 1, "b": 2}),
    "like_boost": ("No extra", "Much more often", "Each like makes a song {pct}% more likely"),
    "night_strength": ("No change", "Much calmer", [(0.01, "Nights sound like the rest of the day"), (0.5, "Somewhat calmer"), (1, "Much calmer")]),
    "morning_strength": ("No change", "Much livelier", [(0.01, "Mornings sound like the rest of the day"), (0.5, "Somewhat livelier"), (1, "Much livelier")]),
    "holiday_boost": ("Normal", "Very often", "In season: {x}× as often as other songs"),
    "live_share": ("Never", "As often as studio songs", "Live songs play {pct}% as often as studio songs"),
}
for _d in SCHEMA:
    sl = SLIDERS.get(_d["key"])
    if sl:
        _d["slider"] = {"left": sl[0], "right": sl[1], "describe": sl[2]}
        _d["label"] = re.sub(r"\s*\(0-[12]\)$", "", _d["label"])

class Settings:
    """Thread-safe settings store backed by data/settings.json."""

    def __init__(self, path=SETTINGS_PATH):
        self.path = path
        self._lock = threading.Lock()
        self._values = dict(DEFAULTS)
        self._loaded_restart_values = {}
        self.load()
        self._loaded_restart_values = {k: self._values[k] for k, s in BY_KEY.items() if s.get("restart")}

    def load(self):
        if os.path.exists(self.path):
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            with self._lock:
                for k, v in raw.items():
                    if k in BY_KEY:
                        try:
                            self._values[k] = _coerce(BY_KEY[k], v)
                        except (TypeError, ValueError):
                            pass

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with self._lock:
            data = dict(self._values)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, self.path)

    def get(self, key):
        with self._lock:
            return self._values[key]

    def __getitem__(self, key):
        return self.get(key)

    def all(self):
        with self._lock:
            return dict(self._values)

    def update(self, changes):
        """Validate and apply a dict of changes. Returns list of errors."""
        errors = []
        clean = {}
        for k, v in changes.items():
            spec = BY_KEY.get(k)
            if spec is None:
                errors.append("Unknown setting: %s" % k)
                continue
            try:
                clean[k] = _coerce(spec, v)
            except (TypeError, ValueError):
                errors.append("Bad value for %s" % spec["label"])
        if not errors:
            with self._lock:
                self._values.update(clean)
            self.save()
        return errors

    def restart_needed(self):
        with self._lock:
            return any(self._values[k] != v for k, v in self._loaded_restart_values.items())

    def extensions(self):
        exts = [e.strip().lower() for e in self.get("file_extensions").split(",") if e.strip()]
        return tuple(e if e.startswith(".") else "." + e for e in exts)

    def path_setting(self, key):
        p = self.get(key)
        if not os.path.isabs(p):
            p = os.path.join(BASE_DIR, p)
        return os.path.abspath(p)

    def theme_dir(self):
        p = self.get("theme_folder")
        if not os.path.isabs(p):
            p = os.path.join(BASE_DIR, p)
        return os.path.abspath(p)


def ffmpeg_path():
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    local = os.path.join(RUNTIME_DIR, "ffmpeg", exe)
    if os.path.exists(local):
        return local
    return exe  # fall back to PATH
