# -*- coding: utf-8 -*-
# Opens the Jarvis admin panel as an app window. Starts the panel server hidden if it is not running yet.
import os, sys, time, subprocess, urllib.request
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
URL = "http://127.0.0.1:8741/"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
def up():
    try:
        urllib.request.urlopen(URL + "api/state", timeout=2).read(); return True
    except Exception:
        return False
if not up():
    subprocess.Popen([os.path.join(ROOT, r"venv\Scripts\pythonw.exe"), os.path.join(HERE, "server.py")], cwd=ROOT, creationflags=NOWIN, close_fds=True)
    for _ in range(40):
        if up(): break
        time.sleep(0.25)
browsers = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"]
prof = os.path.join(HERE, "browser-profile")
for b in browsers:
    if os.path.exists(b):
        subprocess.Popen([b, "--app=" + URL, "--window-size=1420,900", "--user-data-dir=" + prof, "--no-first-run",
                          "--no-default-browser-check", "--disable-features=Translate"], close_fds=True)
        break
else:
    os.startfile(URL)
