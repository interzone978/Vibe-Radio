"""Opens Vibe Radio pages in the default browser (used by the Start menu shortcuts).
    pythonw launch.py admin     -> admin page
    pythonw launch.py listen    -> public page

If the station isn't answering yet (it was just installed, or the PC just booted), a small
"Starting Vibe Radio..." page opens instead and switches to the real page as soon as it's ready.
"""
import json
import os
import socket
import sys
import tempfile
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = os.path.join(os.path.dirname(HERE), "data", "settings.json")

WAIT_PAGE = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Starting Vibe Radio…</title>
<style>
 body{margin:0;height:100vh;display:grid;place-items:center;background:#121214;color:#ececec;
      font:17px system-ui,-apple-system,"Segoe UI",sans-serif;text-align:center}
 .dot{display:inline-block;width:10px;height:10px;border-radius:50%;background:#e4572e;margin:0 4px;animation:b 1.2s infinite}
 .dot:nth-child(2){animation-delay:.2s}.dot:nth-child(3){animation-delay:.4s}
 @keyframes b{0%,80%,100%{opacity:.2}40%{opacity:1}}
 .muted{color:#9a9aa2;font-size:15px;max-width:34em;margin:14px auto 0}
</style></head>
<body><div>
 <h1 style="font-size:24px">Starting Vibe Radio</h1>
 <div><span class="dot"></span><span class="dot"></span><span class="dot"></span></div>
 <p class="muted" id="msg">This takes a few seconds after installing or restarting the PC. This page will switch over automatically.</p>
</div>
<script>
 const target = __URL__;
 const started = Date.now();
 async function check() {
   try {
     await fetch(target, { mode: "no-cors", cache: "no-store" });   // succeeds as soon as the station answers
     location.replace(target);
     return;
   } catch (e) { /* not up yet */ }
   if (Date.now() - started > 90000) {
     document.getElementById("msg").innerHTML =
       "Vibe Radio still isn't answering.<br><br>Try <b>Start menu &rarr; Vibe Radio &rarr; Start station</b>, " +
       "or <b>Troubleshoot (run in a window)</b> to see what's wrong. This page keeps checking.";
   }
   setTimeout(check, 1500);
 }
 check();
</script></body></html>
"""


def _is_up(port, timeout=0.7):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def main():
    which = sys.argv[1] if len(sys.argv) > 1 else "admin"
    ports = {"public_port": 8000, "admin_port": 8001}
    data = {}
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            data = json.load(f)
        for k in ports:
            if data.get(k):
                ports[k] = int(data[k])
    except (OSError, ValueError):
        pass
    if which == "listen":
        port = ports["public_port"]
        url = "http://localhost:%d/" % port
        if data.get("private_link") and data.get("private_key"):
            url += "?key=" + data["private_key"]
    else:
        port = ports["admin_port"]
        url = "http://localhost:%d/" % port

    if _is_up(port):
        webbrowser.open(url)
        return
    page = os.path.join(tempfile.gettempdir(), "vibe-radio-starting.html")
    with open(page, "w", encoding="utf-8") as f:
        f.write(WAIT_PAGE.replace("__URL__", json.dumps(url)))
    webbrowser.open("file:///" + page.replace("\\", "/").lstrip("/"))


if __name__ == "__main__":
    main()
