"""Windows Firewall sync, local IP lookup, and folder browsing for the admin page."""
import logging
import os
import socket
import string
import subprocess

log = logging.getLogger("net")

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
RULE_PUBLIC = "Vibe Radio - public stream"
RULE_ADMIN = "Vibe Radio - admin (home network only)"


def _netsh(*args):
    return subprocess.run(["netsh", "advfirewall", "firewall"] + list(args), capture_output=True, text=True,
                          creationflags=CREATE_NO_WINDOW, timeout=30)


def sync_firewall(public_port, admin_port):
    """Make the firewall rules match the current ports. Returns a short status string."""
    if os.name != "nt":
        return "not Windows - firewall not managed"
    try:
        _netsh("delete", "rule", "name=%s" % RULE_PUBLIC)
        _netsh("delete", "rule", "name=%s" % RULE_ADMIN)
        a = _netsh("add", "rule", "name=%s" % RULE_PUBLIC, "dir=in", "action=allow", "protocol=TCP",
                   "localport=%d" % public_port, "profile=any")
        b = _netsh("add", "rule", "name=%s" % RULE_ADMIN, "dir=in", "action=allow", "protocol=TCP",
                   "localport=%d" % admin_port, "remoteip=localsubnet,100.64.0.0/10", "profile=any")
        if a.returncode == 0 and b.returncode == 0:
            msg = "open: TCP %d (public), TCP %d (home network only)" % (public_port, admin_port)
            log.info("Firewall %s", msg)
            return msg
        err = (a.stdout + a.stderr + b.stdout + b.stderr).strip().splitlines()
        log.warning("Could not update firewall: %s", err[-1] if err else "unknown error")
        return "could not update (run Install.bat again to fix)"
    except Exception as e:
        log.warning("Could not update firewall: %s", e)
        return "could not update (run Install.bat again to fix)"


def lan_ip():
    """This PC's address on the home network (no traffic is actually sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


_SKIP = {"$recycle.bin", "system volume information", "windows", "program files", "program files (x86)",
         "programdata", "$windows.~bt", "$windows.~ws", "recovery", "msocache", "config.msi", "perflogs",
         "proc", "sys", "dev", "run", "boot"}


def drives():
    if os.name == "nt":
        if hasattr(os, "listdrives"):
            try:
                return sorted(os.listdrives())
            except OSError:
                pass
        return ["%s:\\" % c for c in string.ascii_uppercase if os.path.exists("%s:\\" % c)]
    return ["/"]


def _label(drive):
    if os.name != "nt":
        return ""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(261)
        if ctypes.windll.kernel32.GetVolumeInformationW(drive, buf, 261, None, None, None, None, 0):
            return buf.value
    except Exception:
        pass
    return ""


def browse(path):
    """List subfolders of path ('' = list drives)."""
    if not path:
        return {"path": "", "parent": None,
                "dirs": [{"name": (d + ("  " + _label(d) if _label(d) else "")).strip(), "path": d} for d in drives()]}
    path = os.path.abspath(path)
    out = []
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if e.name.startswith(".") or e.name.lower() in _SKIP:
                    continue
                out.append({"name": e.name, "path": e.path})
    except OSError as e:
        return {"path": path, "parent": _parent(path), "dirs": [], "error": str(e)}
    out.sort(key=lambda d: d["name"].lower())
    return {"path": path, "parent": _parent(path), "dirs": out}


def _parent(path):
    p = os.path.dirname(path.rstrip("\\/")) if len(path) > 3 else ""
    if os.name != "nt" and path == "/":
        return ""
    if os.name == "nt" and len(p) == 2 and p.endswith(":"):
        p += "\\"
    return p or ""
