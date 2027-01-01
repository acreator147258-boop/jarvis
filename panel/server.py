# -*- coding: utf-8 -*-
"""JARVIS admin panel (Iron Man HUD). Stdlib only, no dependencies.
Run:  venv\\Scripts\\pythonw.exe panel\\server.py     ->  http://127.0.0.1:8741
Edits real Irene config files: apps.json, options\\*.json, Startup\\Jarvis.lnk. Reads jarvis.log."""
import os, sys, json, re, time, shutil, socket, subprocess, threading, mimetypes, datetime
import urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                    # ...\Irene
STATIC = os.path.join(HERE, "static")
OPTIONS = os.path.join(ROOT, "options")
PLUGINS = os.path.join(ROOT, "plugins")
BACKUPS = os.path.join(ROOT, "options_backups")
APPS = os.path.join(ROOT, "apps.json")
LOG = os.path.join(ROOT, "jarvis.log")
HOST, PORT = "127.0.0.1", 8741
STARTUP = os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup")
LNK = os.path.join(STARTUP, "Jarvis.lnk")
LNK_OFF = os.path.join(BACKUPS, "Jarvis.lnk.disabled")
PYTHON = os.path.join(ROOT, r"venv\Scripts\python.exe")
PYTHONW = os.path.join(ROOT, r"venv\Scripts\pythonw.exe")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
START = datetime.datetime.now()

def rj(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return {} if default is None else default

def wj(path, data):
    os.makedirs(BACKUPS, exist_ok=True)
    if os.path.exists(path):
        shutil.copy2(path, os.path.join(BACKUPS, os.path.basename(path) + ".panel.bak"))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)

def safe_name(name, folder, ext):
    name = os.path.basename(unquote(name))
    p = os.path.abspath(os.path.join(folder, name))
    if os.path.dirname(p) != os.path.abspath(folder) or not name.endswith(ext):
        raise ValueError("bad name")
    return p

# ---------- status helpers ----------
def jarvis_running():
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", 47651))      # jarvis_run.py holds this port as its single-instance lock
        return False
    except OSError:
        return True
    finally:
        s.close()

def tail(path, nbytes=200000):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); size = f.tell()
            f.seek(max(0, size - nbytes))
            return f.read().decode("utf-8", "replace"), size
    except Exception:
        return "", 0

def voices():
    import winreg
    out = []
    for base in (r"SOFTWARE\Microsoft\Speech_OneCore\Voices\Tokens", r"SOFTWARE\Microsoft\Speech\Voices\Tokens"):
        try:
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
        except OSError:
            continue
        i = 0
        while True:
            try:
                n = winreg.EnumKey(k, i); i += 1
            except OSError:
                break
            try:
                sk = winreg.OpenKey(k, n)
                try: label = winreg.QueryValueEx(sk, "")[0]
                except OSError: label = n
                lang = ""
                try:
                    ak = winreg.OpenKey(sk, "Attributes")
                    lang = winreg.QueryValueEx(ak, "Language")[0]
                    gender = winreg.QueryValueEx(ak, "Gender")[0]
                except OSError:
                    gender = ""
                out.append({"id": "HKEY_LOCAL_MACHINE\\" + base + "\\" + n, "name": label or n, "lang": lang, "gender": gender, "short": n})
            except OSError:
                pass
    return out

def short_voice(opts):
    tid = str(opts.get("voiceTokenId", ""))
    if tid:
        n = tid.split("\\")[-1]
        m = re.search(r"_([A-Za-z]+?)M?$", n)
        return (m.group(1) if m else n)
    return opts.get("voiceContains", "?")

CLOUD_MODELS = ["google/gemini-2.5-flash-lite", "google/gemini-3.1-flash-lite", "google/gemini-3.5-flash-lite",
                "google/gemini-3.5-flash", "openai/gpt-4.1-mini"]

def brain_cfg():
    return rj(os.path.join(OPTIONS, "plugin_brain.json"))

def cloud_key_set():
    if (os.environ.get("OPENROUTER_API_KEY") or "").strip():
        return True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            if str(winreg.QueryValueEx(k, "OPENROUTER_API_KEY")[0]).strip():
                return True
    except Exception:
        pass
    p = brain_cfg().get("api_key_file") or os.path.join("options", "openrouter_key.txt")
    if not os.path.isabs(p):
        p = os.path.join(ROOT, p)
    try:
        with open(p, encoding="utf-8") as f:
            return bool(f.read().strip())
    except Exception:
        return False

def ollama_models():
    try:
        base = brain_cfg().get("ollama_base_url", "http://127.0.0.1:11434")
        with urllib.request.urlopen(base + "/api/tags", timeout=2) as r:
            d = json.loads(r.read().decode("utf-8"))
        return [m["name"] for m in d.get("models", [])], True
    except Exception:
        return [], False

def state():
    sapi = rj(os.path.join(OPTIONS, "plugin_tts_sapi.json"))
    brain = rj(os.path.join(OPTIONS, "plugin_brain.json"))
    apps = rj(APPS)
    txt, size = tail(LOG, 60000)
    mic = ""
    for line in reversed(txt.splitlines()):
        if "microphone opened:" in line:
            mic = line.split("microphone opened:", 1)[1].strip(); break
    running = jarvis_running()
    models, ollama_up = ollama_models()
    provider = brain.get("provider", "openrouter")
    key_ok = cloud_key_set()
    return {
        "running": running,
        "mic": mic,
        "voice": short_voice(sapi),
        "voiceTokenId": sapi.get("voiceTokenId", ""),
        "rate": sapi.get("rate", 0), "volume": sapi.get("volume", 100),
        "model": brain.get("model", ""), "brainEnabled": brain.get("enabled", True),
        "ollamaUp": ollama_up, "models": models,
        "provider": provider, "cloudKeySet": key_ok, "cloudModels": CLOUD_MODELS,
        "brainUp": key_ok if provider != "ollama" else ollama_up,
        "autostart": os.path.exists(LNK),
        "greeting": apps.get("greeting", {}),
        "commands": len(apps.get("apps", {})) + len(apps.get("sites", {})),
        "names": rj(os.path.join(OPTIONS, "core.json")).get("voiceAssNames", ""),
        "panelUptime": int((datetime.datetime.now() - START).total_seconds()),
        "now": datetime.datetime.now().strftime("%H:%M:%S"),
    }

def set_autostart(on):
    os.makedirs(BACKUPS, exist_ok=True)
    if on:
        if os.path.exists(LNK):
            return True
        if os.path.exists(LNK_OFF):
            shutil.move(LNK_OFF, LNK); return True
        ps = ("$s=New-Object -ComObject WScript.Shell;$l=$s.CreateShortcut('%s');$l.TargetPath='%s';"
              "$l.Arguments='jarvis_run.py';$l.WorkingDirectory='%s';$l.WindowStyle=7;$l.Save()" % (LNK, PYTHONW, ROOT))
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], creationflags=NOWIN, timeout=20)
        return os.path.exists(LNK)
    else:
        if os.path.exists(LNK):
            if os.path.exists(LNK_OFF): os.remove(LNK_OFF)
            shutil.move(LNK, LNK_OFF)
        return not os.path.exists(LNK)

SPEAK = r'''
import sys, re, json, pythoncom, win32com.client
pythoncom.CoInitialize()
o = json.loads(sys.argv[1])
sp = win32com.client.Dispatch("SAPI.SpVoice")
try:
    t = win32com.client.Dispatch("SAPI.SpObjectToken"); t.SetId(o["voiceTokenId"]); sp.Voice = t
except Exception:
    pass
sp.Volume = int(o.get("volume", 100)); sp.Rate = int(o.get("rate", 0))
txt = re.sub(r"(дж)(а)(рвис\w*)", "\\1\\2\u0301\\3", o["text"], flags=re.I)
sp.Speak(txt, 0)
'''

def test_voice(o):
    o.setdefault("text", "Здравствуйте, Амир! Я Джарвис. Голос работает.")
    r = subprocess.run([PYTHON, "-c", SPEAK, json.dumps(o, ensure_ascii=False)], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", creationflags=NOWIN, timeout=60)
    return r.returncode == 0, (r.stderr or "")[-400:]

RUNCMD = ("import sys,json; sys.path.insert(0,'.'); from vacore import VACore; core=VACore(); core.init_with_plugins(); "
          "core.execute_next(sys.argv[1], core.context); print('LAST_SAY:', getattr(core,'lastSay',''))")

def run_command(cmd):
    r = subprocess.run([PYTHON, "-c", RUNCMD, cmd], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", creationflags=NOWIN, timeout=60)
    raw = (r.stdout or "") + (("\n" + r.stderr) if r.stderr else "")
    reply = ""
    for line in raw.splitlines():
        if line.startswith("LAST_SAY:"):
            reply = line.split(":", 1)[1].strip()
    return {"ok": r.returncode == 0, "reply": reply or "Команда принята.", "raw": raw[-1500:]}

# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    server_version = "JarvisPanel/1.0"
    def log_message(self, *a): pass
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)
    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
    def do_GET(self):
        u = urlparse(self.path); p = u.path; q = parse_qs(u.query)
        try:
            if p in ("/", "/index.html"):
                with open(os.path.join(STATIC, "index.html"), "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if p.startswith("/static/"):
                fp = os.path.abspath(os.path.join(STATIC, unquote(p[8:])))
                if os.path.dirname(fp) != os.path.abspath(STATIC) or not os.path.exists(fp):
                    return self._send(404, {"error": "not found"})
                with open(fp, "rb") as f:
                    return self._send(200, f.read(), mimetypes.guess_type(fp)[0] or "application/octet-stream")
            if p == "/api/state": return self._send(200, state())
            if p == "/api/apps": return self._send(200, rj(APPS))
            if p == "/api/voices": return self._send(200, voices())
            if p == "/api/brain":
                b = rj(os.path.join(OPTIONS, "plugin_brain.json")); b.pop("api_key", None)
                return self._send(200, b)
            if p == "/api/log":
                if "from" in q:
                    txt, size = tail(LOG, 400000)
                    frm = int(q["from"][0])
                    if 0 <= frm <= size:
                        with open(LOG, "rb") as f:
                            f.seek(frm); txt = f.read(400000).decode("utf-8", "replace")
                else:
                    txt, size = tail(LOG, int(q.get("bytes", ["80000"])[0]))
                lines = txt.splitlines()[-int(q.get("lines", ["300"])[0]):]
                return self._send(200, {"lines": lines, "size": size})
            if p == "/api/options":
                return self._send(200, sorted(f for f in os.listdir(OPTIONS) if f.endswith(".json")))
            if p.startswith("/api/options/"):
                fp = safe_name(p[13:], OPTIONS, ".json")
                return self._send(200, {"name": os.path.basename(fp), "content": rj(fp)})
            if p == "/api/plugins":
                return self._send(200, sorted(f for f in os.listdir(PLUGINS) if f.endswith(".py")))
            if p.startswith("/api/plugins/"):
                fp = safe_name(p[13:], PLUGINS, ".py")
                with open(fp, encoding="utf-8", errors="replace") as f:
                    return self._send(200, {"name": os.path.basename(fp), "code": f.read()})
            return self._send(404, {"error": "not found"})
        except Exception as e:
            return self._send(500, {"ok": False, "error": str(e)})
    def do_POST(self):
        p = urlparse(self.path).path
        try:
            d = self._body()
            if p == "/api/apps":
                if not isinstance(d, dict) or "apps" not in d: raise ValueError("bad apps.json")
                wj(APPS, d); return self._send(200, {"ok": True, "message": "apps.json сохранён"})
            if p == "/api/voice":
                f = os.path.join(OPTIONS, "plugin_tts_sapi.json"); o = rj(f)
                for k in ("voiceTokenId", "rate", "volume"):
                    if k in d: o[k] = d[k]
                o["rate"] = int(o.get("rate", 0)); o["volume"] = int(o.get("volume", 100))
                wj(f, o); return self._send(200, {"ok": True, "message": "Голос сохранён"})
            if p == "/api/voice/test":
                ok, err = test_voice(d); return self._send(200, {"ok": ok, "error": err})
            if p == "/api/brain":
                f = os.path.join(OPTIONS, "plugin_brain.json"); o = rj(f); d = dict(d); d.pop("api_key", None)
                if d.get("provider") in ("openrouter", "ollama") and d["provider"] != o.get("provider", "openrouter"):
                    # provider switched in the panel: swap the endpoint, keep the other one for later
                    if d["provider"] == "ollama":
                        if "openrouter" in str(o.get("base_url", "")): o["cloud_base_url"] = o["base_url"]
                        o["base_url"] = o.get("ollama_base_url", "http://127.0.0.1:11434")
                    else:
                        if "127.0.0.1" in str(o.get("base_url", "")): o["ollama_base_url"] = o["base_url"]
                        o["base_url"] = o.get("cloud_base_url", "https://openrouter.ai/api/v1")
                o.update(d); wj(f, o)
                return self._send(200, {"ok": True, "message": "Мозг сохранён"})
            if p == "/api/autostart":
                ok = set_autostart(bool(d.get("on")))
                return self._send(200, {"ok": ok, "autostart": os.path.exists(LNK)})
            if p == "/api/names":
                f = os.path.join(OPTIONS, "core.json"); o = rj(f); o["voiceAssNames"] = str(d.get("names", "")).strip()
                wj(f, o); return self._send(200, {"ok": True, "message": "Имена активации сохранены"})
            if p.startswith("/api/options/"):
                fp = safe_name(p[13:], OPTIONS, ".json")
                if not isinstance(d.get("content"), dict): raise ValueError("ожидался JSON-объект")
                wj(fp, d["content"]); return self._send(200, {"ok": True, "message": "Сохранено: options/" + os.path.basename(fp)})
            if p == "/api/restart":
                ps = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'pythonw.exe' -and $_.CommandLine -like '*jarvis_run.py*' } | "
                      "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; Start-Sleep -Seconds 2; "
                      "Start-Process -FilePath '%s' -ArgumentList 'jarvis_run.py' -WorkingDirectory '%s' -WindowStyle Hidden" % (PYTHONW, ROOT))
                subprocess.Popen(["powershell", "-NoProfile", "-Command", ps], creationflags=NOWIN)
                return self._send(200, {"ok": True})
            if p == "/api/command":
                c = str(d.get("command", "")).strip()
                if not c: raise ValueError("пустая команда")
                return self._send(200, run_command(c))
            return self._send(404, {"error": "not found"})
        except Exception as e:
            return self._send(400, {"ok": False, "error": str(e)})

def main():
    try:
        srv = ThreadingHTTPServer((HOST, PORT), H)
    except OSError:
        return
    srv.daemon_threads = True
    srv.serve_forever()

if __name__ == "__main__":
    main()
