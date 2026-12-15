"""Build a Vibe Radio patch zip: only the files that changed since a previous source zip.

    python patch/make_patch.py <previous source zip> <from version> <output zip>

The new version is read from VERSION. Only files that the installer copies into the install folder
are considered (station, web, setup\\service.ps1, station_ids\\README.txt, README.md, requirements.txt,
VERSION); anything else needs the full installer.
"""
import hashlib
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALLED = ("station/", "web/", "setup/service.ps1", "station_ids/README.txt", "README.md", "requirements.txt", "VERSION")
RUNTIME = ("requirements.txt", "installer/build.ps1")     # a change here means new downloads: no patch possible


def wanted(rel):
    if "__pycache__" in rel or rel.endswith(".pyc"):
        return False
    if rel.startswith("station/") and not rel.endswith(".py"):
        return False
    return any(rel == p or (p.endswith("/") and rel.startswith(p)) for p in INSTALLED)


def main(prev_zip, from_ver, out_zip):
    to_ver = open(os.path.join(ROOT, "VERSION")).read().strip()
    old = {}
    with zipfile.ZipFile(prev_zip) as z:
        for n in z.namelist():
            if n.endswith("/"):
                continue
            rel = n.split("/", 1)[1] if "/" in n else n
            old[rel] = hashlib.sha256(z.read(n)).hexdigest()
    changed = []
    for dirpath, _, files in os.walk(ROOT):
        for fn in files:
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
            if rel in RUNTIME and old.get(rel) != hashlib.sha256(open(full, "rb").read()).hexdigest():
                sys.exit("%s changed: this update needs the full installer, not a patch." % rel)
            if not wanted(rel):
                continue
            if old.get(rel) != hashlib.sha256(open(full, "rb").read()).hexdigest():
                changed.append(rel)
    changed.sort()
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in changed:
            z.write(os.path.join(ROOT, rel), "files/" + rel)
        for helper in ("Apply-Patch.bat", "apply-patch.ps1"):
            z.write(os.path.join(ROOT, "patch", helper), helper)
        z.writestr("patch-info.txt", "from=%s\r\nto=%s\r\n" % (from_ver, to_ver))
        z.writestr("READ-ME-FIRST.txt",
                   "Vibe Radio patch %s -> %s\r\n\r\n"
                   "1. Unzip this file anywhere (for example your Desktop).\r\n"
                   "2. Right-click Apply-Patch.bat and choose 'Run as administrator'.\r\n"
                   "   It stops the station, backs up the files it replaces into the 'patch-backup' folder\r\n"
                   "   inside your Vibe Radio folder, copies the new files in and starts the station again.\r\n"
                   "3. When it says Done, you can delete the unzipped folder.\r\n\r\n"
                   "It only works on version %s; on any other version it stops without changing anything.\r\n\r\n"
                   "Files in this patch:\r\n%s\r\n" % (from_ver, to_ver, from_ver, "\r\n".join("  " + c for c in changed)))
    print("%d changed files -> %s" % (len(changed), out_zip))
    for c in changed:
        print("  " + c)


if __name__ == "__main__":
    main(*sys.argv[1:4])
