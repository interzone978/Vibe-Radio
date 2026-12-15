"""Supervisor: keeps the station running. Restarts it if it crashes or when the
admin page asks for a restart. This is what Windows starts at boot."""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def main():
    extra = sys.argv[1:]
    fast_failures = 0
    while True:
        t0 = time.time()
        code = subprocess.call([sys.executable, os.path.join(HERE, "main.py"), "--parent-pid", str(os.getpid())] + extra, cwd=HERE,
                               creationflags=CREATE_NO_WINDOW)
        if code == 3:          # restart requested
            fast_failures = 0
            continue
        if code == 4:          # stop requested from the admin page: don't start again
            return
        if time.time() - t0 < 60:
            fast_failures += 1
        else:
            fast_failures = 0
        time.sleep(min(300, 5 * (2 ** min(fast_failures, 6))))


if __name__ == "__main__":
    main()
