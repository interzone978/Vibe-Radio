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
    ("noise/industrial", ["noise", "industrial", "no wave", "power electronics", "ebm", "pigfuck", "harsh", "darkwave", "dark wave",
                          "coldwave", "cold wave", "minimal wave", "minimal synth", "experimental", "avant", "japanoise"]),
    ("punk", ["punk", "hardcore", "emo", "oi!", "riot grrrl", "screamo", "goth", "deathrock", "death rock", "crust", "d-beat"]),
    ("blues", ["blues", "boogie"]),
    ("jazz", ["jazz", "bebop", "bop", "swing", "big band", "fusion", "dixieland"]),
    ("hip hop", ["hip hop", "hip-hop", "hiphop", "rap", "trap", "grime", "boom bap"]),
    ("soul/funk", ["soul", "r&b", "rnb", "rhythm and blues", "funk", "motown", "disco", "gospel", "doo wop", "doo-wop"]),
    ("electronic", ["electronic", "electronica", "techno", "house", "ambient", "idm", "trance", "drum and bass", "dnb",
                    "jungle", "dubstep", "synth", "electro", "trip hop", "trip-hop", "downtempo", "breakbeat", "edm", "new beat"]),
    ("reggae/ska", ["reggae", "ska", "dub", "dancehall", "rocksteady"]),
    ("country/folk", ["country", "folk", "bluegrass", "americana", "honky", "outlaw", "cajun"]),
    ("classical", ["classical", "opera", "baroque", "orchestral", "symphon", "chamber", "romantic era", "contemporary classical"]),
    ("soundtrack", ["soundtrack", "score", "musical", "show tunes"]),
    ("latin/world", ["latin", "world", "afro", "bossa", "samba", "salsa", "cumbia", "flamenco", "celtic", "k-pop", "j-pop", "highlife"]),
    ("pop", ["pop", "easy listening", "adult contemporary", "schlager", "lounge", "singer-songwriter", "singer/songwriter",
             "oldies", "girl group", "bubblegum"]),
    ("rock", ["rock", "alternative", "indie", "grunge", "new wave", "psychedel", "shoegaze", "post-punk", "garage", "britpop",
              "surf", "rockabilly", "psychobilly", "glam", "prog", "math", "kosmische", "freakbeat", "lo-fi"]),
]

FAMILY_NAMES = [f for f, _ in GENRE_FAMILIES] + ["other"]

# Sub-genres of each family: (genre, words in a tag that mean it), most specific first. A tag of the family
# that matches none of these gets the family's general genre (named like the family: "punk", "rock"…).
_EXACT_WORDS = {"oi"}          # words matched as the whole tag only
SUBGENRES = {
    "punk": [("post-hardcore", ["post-hardcore", "post hardcore"]),
             ("pop-punk/emo", ["melodic hardcore", "pop punk", "pop-punk", "skate punk", "emo", "screamo"]),
             ("ska-punk", ["ska punk", "ska-punk", "skacore"]),
             ("anarcho/crust", ["crust", "d-beat", "anarcho"]),
             ("hardcore", ["hardcore", "powerviolence", "nyhc", "youth crew", "straight edge", "thrashcore"]),
             ("post-punk/goth", ["post-punk", "post punk", "goth", "deathrock", "death rock", "positive punk"]),
             ("oi/street punk", ["oi!", "oi", "street punk"]),
             ("garage punk", ["garage punk", "egg punk", "synth punk", "synth-punk", "synthpunk", "killed by death", "kbd"])],
    "rock": [("new wave/power pop", ["new wave", "power pop", "jangle", "new romantic", "mod revival"]),
             ("shoegaze/dream pop", ["shoegaze", "dream pop", "noise pop"]),
             ("math/post-rock", ["post-rock", "post rock", "math"]),
             ("krautrock/art rock", ["krautrock", "kosmische", "art rock", "prog"]),
             ("glam/proto-punk", ["glam", "proto"]),
             ("rockabilly/surf", ["rockabilly", "psychobilly", "surf"]),
             ("garage/psych", ["garage", "psych", "freakbeat", "acid rock"]),
             ("hard rock", ["hard rock", "stoner", "boogie rock", "arena rock", "aor", "heavy rock"]),
             ("indie/alternative", ["indie", "alternative", "college", "grunge", "britpop", "lo-fi", "lofi", "slowcore",
                                    "sadcore", "american underground"])],
    "noise/industrial": [("noise rock", ["noise rock", "noise-rock", "pigfuck"]),
                         ("no wave", ["no wave"]),
                         ("darkwave/coldwave", ["darkwave", "dark wave", "coldwave", "cold wave", "minimal wave", "minimal synth",
                                                "ebm", "electro-industrial"]),
                         ("noise/experimental", ["experimental", "avant", "power electronics", "harsh", "japanoise", "noise"])],
    "metal": [("grindcore", ["grind"]),
              ("crossover", ["crossover"]),
              ("thrash/speed", ["thrash", "speed metal"]),
              ("death/black", ["death", "black"]),
              ("doom/stoner", ["doom", "sludge", "stoner", "drone"])],
    "electronic": [("synth-pop", ["synth", "electropop", "italo"]),
                   ("trip-hop", ["trip hop", "trip-hop"]),
                   ("drum & bass", ["drum and bass", "drum & bass", "dnb", "jungle", "breakbeat", "dubstep"]),
                   ("techno/house", ["techno", "house", "trance", "edm", "dance", "gabber", "hardcore"]),
                   ("ambient", ["ambient", "downtempo", "chill"])],
    "pop": [("singer-songwriter", ["singer-songwriter", "singer/songwriter", "songwriter"]),
            ("oldies/'60s pop", ["oldies", "girl group", "60s", "sixties", "brill building", "bubblegum"])],
    "soul/funk": [("funk", ["funk"]), ("disco", ["disco"]),
                  ("doo-wop", ["doo wop", "doo-wop"]),
                  ("r&b", ["r&b", "rnb", "rhythm and blues", "new jack"]),
                  ("gospel", ["gospel"])],
    "country/folk": [("americana/alt-country", ["americana", "alt-country", "alt country", "cowpunk", "roots"]),
                     ("bluegrass", ["bluegrass"]),
                     ("folk", ["folk"]),
                     ("country", ["country", "honky", "outlaw", "western", "cajun"])],
    "reggae/ska": [("2 tone", ["2 tone", "two tone", "2-tone", "two-tone"]),
                   ("ska/rocksteady", ["ska", "rocksteady"]),
                   ("dub", ["dub"])],
    "jazz": [("swing/big band", ["swing", "big band"])],
}
FAMILY_DEFAULTS = {f for f in FAMILY_NAMES if f != "other"}
PARENT = {}
GENRE_TREE = []          # for menus: [{"family": f, "genres": [f, sub-genres…]}]
for _f in FAMILY_NAMES:
    if _f == "other":
        continue
    PARENT[_f] = _f
    _subs = [g for g, _ in SUBGENRES.get(_f, [])]
    for _g in _subs:
        PARENT[_g] = _f
    GENRE_TREE.append({"family": _f, "genres": [_f] + _subs})
PARENT["other"] = "other"
GENRE_NAMES = [g for fam in GENRE_TREE for g in fam["genres"]] + ["other"]

# Sub-genres of different families that sit right next to each other (a small step, like two of one family)
GENRE_LINKS = [("garage punk", "garage/psych"), ("garage punk", "glam/proto-punk"), ("punk", "glam/proto-punk"),
               ("post-punk/goth", "darkwave/coldwave"), ("post-punk/goth", "new wave/power pop"), ("post-punk/goth", "no wave"),
               ("hardcore", "crossover"), ("hardcore", "grindcore"), ("anarcho/crust", "crossover"), ("anarcho/crust", "grindcore"),
               ("ska-punk", "2 tone"), ("ska-punk", "ska/rocksteady"), ("noise rock", "post-hardcore"), ("noise rock", "math/post-rock"),
               ("noise rock", "garage punk"), ("no wave", "krautrock/art rock"), ("pop-punk/emo", "indie/alternative"),
               ("pop-punk/emo", "new wave/power pop"), ("new wave/power pop", "synth-pop"), ("synth-pop", "darkwave/coldwave"),
               ("shoegaze/dream pop", "ambient"), ("americana/alt-country", "indie/alternative"), ("rockabilly/surf", "country"),
               ("rockabilly/surf", "doo-wop"), ("doo-wop", "oldies/'60s pop"), ("trip-hop", "hip hop"), ("trip-hop", "dub"),
               ("disco", "techno/house"), ("r&b", "hip hop"), ("hard rock", "metal"), ("hard rock", "doom/stoner"),
               ("glam/proto-punk", "hard rock"), ("krautrock/art rock", "techno/house"), ("noise/experimental", "ambient"),
               ("singer-songwriter", "folk"), ("gospel", "blues"), ("funk", "hip hop"), ("post-hardcore", "indie/alternative")]


def genre_distance(a, b):
    """0 = the same genre, 1 = the same family or linked sub-genres, 2 = neighbouring families, 3 = far apart."""
    if a == b:
        return 0
    fa, fb = PARENT.get(a, "other"), PARENT.get(b, "other")
    if "other" in (fa, fb):
        return 2
    if fa == fb or (a, b) in _LINKS:
        return 1
    if fb in GENRE_NEIGHBOURS.get(fa, ()):
        return 2
    return 3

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
_LINKS = set(GENRE_LINKS) | {(b, a) for a, b in GENRE_LINKS}

# ID3v1 numeric genres sometimes appear as "(17)" etc.
_ID3V1 = {0: "blues", 1: "classic rock", 2: "country", 3: "dance", 4: "disco", 5: "funk", 6: "grunge", 7: "hip-hop",
          8: "jazz", 9: "metal", 10: "new age", 11: "oldies", 12: "other", 13: "pop", 14: "r&b", 15: "rap", 16: "reggae",
          17: "rock", 18: "techno", 19: "industrial", 20: "alternative", 21: "ska", 22: "death metal", 24: "soundtrack",
          26: "ambient", 32: "classical", 43: "punk", 52: "electronic", 79: "hard rock", 80: "folk"}


def _family_of_tag(tag):
    if tag in _SPECIAL:
        return _SPECIAL[tag]
    for fam, words in GENRE_FAMILIES:
        for w in words:
            if w in tag:
                return fam
    return ""


def _leaf_of_tag(tag):
    """One tag -> a genre (sub-genre where the tag says which), or ''."""
    tag = tag.strip()
    fam = _SPECIAL.get(tag) or ""
    if not fam:
        for part in [x.strip() for x in tag.split("/") if x.strip()] or [tag]:
            fam = _family_of_tag(part)
            if fam:
                break
    if not fam or fam == "other":
        return fam
    for leaf, words in SUBGENRES.get(fam, []):
        for w in words:
            if (w == tag) if w in _EXACT_WORDS else (w in tag):
                return leaf
    return fam


def genre_family(text):
    """Map free-form genre text (or several tags joined by commas) to a genre: a sub-genre like "hardcore" or
    "post-punk/goth" where the tags say which, otherwise the family's general genre ("punk"). '' if none.
    The first tag that maps decides the family (tags are most-voted first); a more specific tag of the same
    family further along then picks the sub-genre ("Punk, Hardcore" -> hardcore)."""
    if not text:
        return ""
    t = text.lower()
    m = re.fullmatch(r"\(?(\d+)\)?", t.strip())
    if m:
        t = _ID3V1.get(int(m.group(1)), "")
    if t.strip() in ("", "other", "unknown", "misc", "genre"):
        return ""
    leaves = [_leaf_of_tag(x) for x in [x.strip() for x in re.split(r"[,;|]", t) if x.strip()] or [t]]
    leaves = [x for x in leaves if x]
    if not leaves:
        return "other"
    first = leaves[0]
    if first in FAMILY_DEFAULTS:
        for x in leaves[1:]:
            if PARENT.get(x) == first and x != first:
                return x
    return first


def refine_genre(genre, *texts):
    """A general genre ("punk") made specific from other tags (Plex styles, MusicBrainz / ListenBrainz tags),
    when they name a sub-genre of the same family. Anything else is returned unchanged."""
    if genre not in FAMILY_DEFAULTS:
        return genre
    for text in texts:
        if not text:
            continue
        for x in re.split(r"[,;|]", text.lower()):
            leaf = _leaf_of_tag(x) if x.strip() else ""
            if leaf and leaf != genre and PARENT.get(leaf) == genre:
                return leaf
    return genre


# tags whose words would otherwise land in the wrong group
_SPECIAL = {"noise pop": "rock", "post-rock": "rock", "post rock": "rock", "math rock": "rock",
            "art punk": "punk", "garage punk": "punk", "egg punk": "punk", "synth-punk": "punk", "synthpunk": "punk",
            "new wave": "rock", "power pop": "rock", "jangle pop": "rock", "industrial metal": "metal", "noise rock": "noise/industrial",
            "western swing": "country/folk", "jazz-funk": "soul/funk", "acid jazz": "jazz", "ska punk": "punk", "dub techno": "electronic",
            "proto-punk": "rock", "proto punk": "rock", "protopunk": "rock", "cowpunk": "country/folk", "thrashcore": "punk",
            "2 tone": "reggae/ska", "two tone": "reggae/ska", "2-tone": "reggae/ska", "two-tone": "reggae/ska",
            "dream pop": "rock", "hardcore techno": "electronic", "happy hardcore": "electronic", "gabber": "electronic",
            "electro-industrial": "noise/industrial", "synth punk": "punk", "deathrock": "punk", "death rock": "punk",
            "oi": "punk", "oi!": "punk",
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
