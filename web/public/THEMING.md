# Redesigning the public page

The public page is just the files in this folder: `index.html`, `style.css` and `app.js`.
You can change them freely, or make a new folder and point the **Public page folder**
setting (Admin → Stream) at it, then restart the station from the admin page.
Keep a copy of this folder as a fallback.

Changes to files in the active folder show up on the next page refresh, with no restart needed.

## What the station provides

| URL | What it is |
|---|---|
| `/stream` | The live MP3 stream. Use it as the `src` of an `<audio>` element. |
| `/api/nowplaying` | JSON with the current song and recently played songs. Poll every few seconds. |
| `/api/art/<id>` | Cover art for the current or a recently played song (404 if none). |

Example `/api/nowplaying` response:

```json
{
  "station": "Vibe Radio",
  "now": {
    "id": 1234, "artist": "Muddy Waters", "title": "Mannish Boy",
    "album": "Hard Again", "year": 1977, "duration": 321,
    "started": 1765650000.5, "art": "/api/art/1234", "is_new": false,
    "likes": 3, "liked": false
  },
  "next": { "...same fields, or null if not known yet / turned off..." },
  "recent": [ { "...same fields as now..." } ],
  "show": "Blues Hour",
  "features": { "likes": true, "requests": false, "requests_need_approval": true },
  "listeners": 2,
  "server_time": 1765650100.0
}
```

`started` and `server_time` are Unix timestamps in seconds. Use `server_time` rather than
the visitor's clock when showing things like "3 min ago". `show` is null when no show is on.

## Interactive features

| Call | What it does |
|---|---|
| `POST /api/like` with `{"id": 1234}` | Like (or un-like) the current or a recent song. Returns `{"ok", "liked", "likes"}`. |
| `GET /api/request/search?q=text` | Search for requestable songs (when requests are on). Returns `{"ok", "results": [{id, artist, title, album, year}]}`. |
| `POST /api/request` with `{"id": 1234, "name": "Sam"}` | Request a song. Returns `{"ok", "message"}`. Show the message to the listener. |

The page also uses `manifest.webmanifest` and `icon-192.png` / `icon-512.png` for "Add to Home Screen",
and the browser's Media Session API in `app.js` for lock-screen controls. Keep those if you redesign.

Only files inside the active folder are served, and subfolders such as `img/` work.
