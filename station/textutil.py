"""Name normalization and genre families."""
import re
import unicodedata

_FEAT = re.compile(r"\s*[\(\[]?\s*\b(feat\.?|ft\.?|featuring|with|vs\.?|versus)\s+.*$", re.I)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
# Separators that join several artists, but are also used inside real band names
# ("Simon & Garfunkel", "Earth, Wind & Fire"): only split when the first name exists on its own.
_JOINERS = re.compile(r"\s*(?:&|\+|/|,|\band\b|\bx\b)\s*", re.I)


def clean_mbid(value):
    """First valid MusicBrainz ID in a tag (tags can hold several, e.g. for duets), or ''."""
    m = _UUID.search(value or "")
    return m.group(0).lower() if m else ""


def first_credited(name):
    """'Muddy Waters & Johnny Winter' -> 'Muddy Waters' (None if there's nothing to split)."""
    if not name:
        return None
    base = _FEAT.sub("", name).strip()
    parts = [p for p in _JOINERS.split(base) if p.strip()]
    return parts[0].strip() if len(parts) > 1 else None
_PAREN = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")
_DASH_SUFFIX = re.compile(r"\s+-\s+(.*(remaster|version|mix|edit|live|mono|stereo|demo|take|single).*)$", re.I)
_NONWORD = re.compile(r"[^0-9a-z]+")


def strip_accents(s):
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def artist_key(name):
    if not name:
        return ""
    s = strip_accents(name).lower().strip()
    s = _FEAT.sub("", s)
    s = s.replace("&", " and ")
    if s.startswith("the "):
        s = s[4:]
    return _NONWORD.sub(" ", s).strip()


def title_key(title, loose=False):
    if not title:
        return ""
    s = strip_accents(title).lower().strip()
    s = _FEAT.sub("", s)
    if loose:
        s = _PAREN.sub("", s)
        s = _DASH_SUFFIX.sub("", s)
    s = s.replace("&", " and ")
    return _NONWORD.sub(" ", s).strip()


# Ordered: first match wins. Checked against lowercased genre text / tags.
GENRE_FAMILIES = [
    ("metal", ["metal", "grindcore", "thrash", "doom", "sludge", "djent", "metalcore", "nwobhm", "deathcore"]),
    ("noise/industrial", ["noise", "industrial", "no wave", "power electronics", "ebm", "pigfuck", "harsh"]),
    ("punk", ["punk", "hardcore", "emo", "oi!", "riot grrrl", "screamo", "goth", "deathrock", "death rock", "crust", "d-beat"]),
    ("blues", ["blues", "boogie"]),
    ("jazz", ["jazz", "bebop", "bop", "swing", "big band", "fusion", "dixieland"]),
    ("hip hop", ["hip hop", "hip-hop", "hiphop", "rap", "trap", "grime", "boom bap"]),
    ("soul/funk", ["soul", "r&b", "rnb", "rhythm and blues", "funk", "motown", "disco", "gospel", "doo wop", "doo-wop"]),
    ("electronic", ["electronic", "electronica", "techno", "house", "ambient", "idm", "trance", "drum and bass", "dnb",
                    "jungle", "dubstep", "synth", "electro", "trip hop", "trip-hop", "downtempo", "breakbeat", "edm", "krautrock",
                    "darkwave", "coldwave", "minimal wave", "new beat"]),
    ("reggae/ska", ["reggae", "ska", "dub", "dancehall", "rocksteady"]),
    ("country/folk", ["country", "folk", "bluegrass", "americana", "singer-songwriter", "singer/songwriter", "honky", "outlaw", "cajun"]),
    ("classical", ["classical", "opera", "baroque", "orchestral", "symphon", "chamber", "romantic era", "contemporary classical"]),
    ("soundtrack", ["soundtrack", "score", "musical", "show tunes"]),
    ("latin/world", ["latin", "world", "afro", "bossa", "samba", "salsa", "cumbia", "flamenco", "celtic", "k-pop", "j-pop", "highlife"]),
    ("pop", ["pop", "easy listening", "adult contemporary", "schlager", "lounge"]),
    ("rock", ["rock", "alternative", "indie", "grunge", "new wave", "psychedel", "shoegaze", "post-punk", "garage", "britpop",
              "surf", "rockabilly", "glam", "prog", "math"]),
]

FAMILY_NAMES = [f for f, _ in GENRE_FAMILIES] + ["other"]

# Which genre groups sit next to each other. Moving to a neighbour sounds natural; a jump to a far
# group happens over two or three songs instead of one (how strictly: the "Genre jump size" setting).
_NEAR = {
    "rock": ["punk", "metal", "pop", "blues", "country/folk", "noise/industrial"],
    "punk": ["rock", "metal", "noise/industrial"],
    "metal": ["rock", "punk", "noise/industrial"],
    "noise/industrial": ["punk", "metal", "rock", "electronic"],
    "blues": ["rock", "soul/funk", "jazz", "country/folk"],
    "jazz": ["blues", "soul/funk", "latin/world", "classical", "soundtrack"],
    "soul/funk": ["blues", "jazz", "hip hop", "pop", "reggae/ska"],
    "hip hop": ["soul/funk", "electronic", "reggae/ska"],
    "electronic": ["noise/industrial", "hip hop", "pop", "soundtrack", "reggae/ska"],
    "reggae/ska": ["soul/funk", "hip hop", "latin/world", "electronic"],   # ska-punk bands connect through shared tags
    "country/folk": ["rock", "blues", "pop", "latin/world"],
    "classical": ["soundtrack", "jazz"],
    "soundtrack": ["classical", "electronic", "jazz", "pop"],
    "latin/world": ["jazz", "reggae/ska", "country/folk", "pop"],
    "pop": ["rock", "soul/funk", "electronic", "country/folk", "soundtrack", "latin/world"],
}
GENRE_NEIGHBOURS = {f: set() for f in FAMILY_NAMES}
for _f, _ns in _NEAR.items():
    for _n in _ns:
        GENRE_NEIGHBOURS[_f].add(_n)
        GENRE_NEIGHBOURS[_n].add(_f)      # always both ways

# ID3v1 numeric genres sometimes appear as "(17)" etc.
_ID3V1 = {0: "blues", 1: "classic rock", 2: "country", 3: "dance", 4: "disco", 5: "funk", 6: "grunge", 7: "hip-hop",
          8: "jazz", 9: "metal", 10: "new age", 11: "oldies", 12: "other", 13: "pop", 14: "r&b", 15: "rap", 16: "reggae",
          17: "rock", 18: "techno", 19: "industrial", 20: "alternative", 21: "ska", 22: "death metal", 24: "soundtrack",
          26: "ambient", 32: "classical", 43: "punk", 52: "electronic", 79: "hard rock", 80: "folk"}


def genre_family(text):
    """Map free-form genre text (or several tags joined by commas) to a broad family, or ''."""
    if not text:
        return ""
    t = text.lower()
    m = re.fullmatch(r"\(?(\d+)\)?", t.strip())
    if m:
        t = _ID3V1.get(int(m.group(1)), "")
    if t.strip() in ("", "other", "unknown", "misc", "genre"):
        return ""
    # several tags (most-voted first): the first one that maps decides.
    # Names like "Pop/Rock" or "Punk/New Wave" (Plex / AllMusic) are looked up whole first.
    for whole in [x.strip() for x in re.split(r"[,;|]", t) if x.strip()] or [t]:
        if whole in _SPECIAL:
            return _SPECIAL[whole]
        for tag in [x.strip() for x in whole.split("/") if x.strip()] or [whole]:
            if tag in _SPECIAL:
                return _SPECIAL[tag]
            for fam, words in GENRE_FAMILIES:
                for w in words:
                    if w in tag:
                        return fam
    return "other"


# tags whose words would otherwise land in the wrong group
_SPECIAL = {"noise pop": "rock", "post-rock": "rock", "post rock": "rock", "math rock": "rock", "dream pop": "pop",
            "art punk": "punk", "garage punk": "punk", "egg punk": "punk", "synth-punk": "punk", "synthpunk": "punk",
            "new wave": "rock", "power pop": "rock", "jangle pop": "rock", "industrial metal": "metal", "noise rock": "noise/industrial",
            "western swing": "country/folk", "jazz-funk": "soul/funk", "acid jazz": "jazz", "ska punk": "punk", "dub techno": "electronic",
            # Plex / AllMusic genre names
            "pop/rock": "rock", "punk/new wave": "punk", "alternative/indie rock": "rock", "alternative pop/rock": "rock",
            "r&b": "soul/funk", "rap": "hip hop", "stage & screen": "soundtrack", "international": "latin/world",
            "vocal": "pop", "easy listening": "pop", "new age": "electronic", "avant-garde": "noise/industrial",
            "religious": "soul/funk", "comedy/spoken": "other", "holiday": "other", "children's": "pop",
            "heavy metal": "metal", "hard rock": "rock", "american punk": "punk", "british punk": "punk",
            "hardcore punk": "punk", "post-hardcore": "punk", "american underground": "rock", "indie rock": "rock",
            "college rock": "rock", "noise-rock": "noise/industrial", "no wave": "noise/industrial"}

# Plex / AllMusic top-level genres: fine for the broad groups, too broad to count as a shared detailed tag
UMBRELLA_GENRES = {"pop/rock", "rap", "r&b", "electronic", "jazz", "blues", "country", "folk", "classical", "latin",
                   "reggae", "international", "vocal", "easy listening", "new age", "avant-garde", "stage & screen",
                   "religious", "comedy/spoken", "holiday", "children's", "rock", "pop", "soundtrack", "world"}

# Live albums: Plex's "Live" label, or album names that clearly say so. A plain "live" anywhere isn't enough:
# "Live Through This", "Long Live Rock 'n' Roll" and "Live Forever" are studio albums.
_LIVE_NAME = re.compile(
    r"[(\[\-–—:/,]\s*live\b"                       # "(Live)", "- Live at…", "[Live]"
    r"|\blive\s+(at|in|from|on|@|and\s+in\s+concert)\b"  # "Live at the Roxy", "Live in Tokyo"
    r"|\blive\s*!|^live$|^live\b\W*\d"                # "Live!", "Live", "Live 1975-85"
    r"|(?<!long )(?<!god save the )\blive\s*,?\s*(\d{2,4}([-–/]\d{2,4})?)?\s*$"   # "Big Time Live, 1979", "Seconds Out Live"
    r"|\blive\s+(recordings?|sessions?|album|tracks?|set|broadcast|performances?)\b"
    r"|\bin\s+concert\b|\bconcert\b|\bunplugged\b|\bbootleg\b", re.I)


def album_is_live(name, types="", use_plex=True):
    if use_plex and "live" in [x.strip() for x in (types or "").lower().split(";")]:
        return True
    return bool(_LIVE_NAME.search((name or "").strip()))


_TAG_JUNK = {"seen live", "favorites", "favourite", "albums i own", "under 2000 listeners", "spotify", "usa", "uk", "american",
             "british", "male vocalists", "female vocalists", "other", "unknown", "misc", "genre", "music"}


def tag_items(text, keep_slash=False):
    """Detailed genre tags from free text ('Post-Punk, noise rock;Garage'): [(normalized, label), ...].
    keep_slash: names like 'Punk/New Wave' (Plex / AllMusic) are one tag, not two."""
    out = []
    for raw in re.split(r"[,;|]" if keep_slash else r"[,;/|]", (text or "").lower()):
        label = raw.strip()
        x = re.sub(r"[^a-z0-9&!]+", " ", label).strip()
        if len(x) < 2 or x in _TAG_JUNK or x.isdigit():
            continue
        out.append((x.replace(" ", ""), label))   # 'post punk' and 'post-punk' are the same tag
    return out


def tag_tokens(text):
    return {n for n, _ in tag_items(text)}


def parse_year(s):
    if not s:
        return None
    m = re.search(r"(1[89]\d\d|20\d\d)", str(s))
    return int(m.group(1)) if m else None
