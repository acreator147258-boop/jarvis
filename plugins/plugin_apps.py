# Plugin: open programs / sites by voice. All commands live in ../apps.json (edit it with Notepad).
import os, json, subprocess, difflib, webbrowser
from vacore import VACore

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG_PATH = os.path.join(ROOT, "apps.json")

def load_cfg():
    with open(CFG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)

def start(core: VACore):
    cfg = load_cfg()
    verbs = cfg.get("open_verbs", "открой|запусти")
    ws = cfg.get("work_set", {}).get("phrases", "пора работать")
    manifest = {
        "name": "Открытие программ (apps.json)",
        "version": "1.0",
        "require_online": False,
        "description": "Джарвис, открой <программа|сайт>; Джарвис, пора работать; Джарвис, выключись. Список в apps.json",
        "commands": {
            verbs: cmd_open,
            ws: cmd_work,
            "выключись|выключить джарвис|завершить работу ассистента|отключись": cmd_exit,
            "что ты умеешь|список программ|какие программы": cmd_list,
            "сколько сейчас|сколько времени|который час|который сейчас час|скажи время|сколько время|какое сейчас время|сколько на часах": cmd_time,
        },
    }
    return manifest

def _launch(item):
    if "url" in item:
        webbrowser.open(item["url"])
        return
    path = item["path"]
    args = item.get("args", [])
    if args:
        subprocess.Popen([path] + args)
    elif os.path.isdir(path) or path.lower().endswith(".lnk"):
        os.startfile(path)
    else:
        try:
            subprocess.Popen([path])
        except OSError:
            os.startfile(path)

def _find(cfg, phrase):
    phrase = (phrase or "").strip().lower()
    table = {}
    for sect in ("apps", "sites"):
        for key, item in cfg.get(sect, {}).items():
            for n in item.get("names", []):
                table[n.lower()] = item
    if not phrase:
        return None
    if phrase in table:
        return table[phrase]
    for n, item in table.items():       # name inside phrase ("мне хром")
        if n in phrase.split() or (" " in n and n in phrase):
            return item
    m = difflib.get_close_matches(phrase, list(table), n=1, cutoff=0.7)
    return table[m[0]] if m else None

def cmd_open(core: VACore, phrase: str):
    cfg = load_cfg()
    item = _find(cfg, phrase)
    if item is None:
        core.say("Не нашёл такую программу в списке")
        return
    try:
        _launch(item)
        core.say(item.get("say", "Открываю"))
    except Exception as e:
        print("LAUNCH ERROR", e)
        core.say("Не получилось открыть")

def cmd_work(core: VACore, phrase: str):
    cfg = load_cfg()
    ws = cfg.get("work_set", {})
    core.say(ws.get("say", "Пора работать"))
    for sect, keys in (("apps", ws.get("apps", [])), ("sites", ws.get("sites", []))):
        for k in keys:
            item = cfg.get(sect, {}).get(k)
            if item:
                try:
                    _launch(item)
                except Exception as e:
                    print("LAUNCH ERROR", k, e)

def cmd_exit(core: VACore, phrase: str):
    core.say("Выключаюсь")
    os._exit(0)

def cmd_list(core: VACore, phrase: str):
    cfg = load_cfg()
    names = [it["names"][0] for it in cfg.get("apps", {}).values() if it.get("names")]
    core.say("Скажи: открой, и название. Например: " + ", ".join(names[:8]) + ". Или скажи: пора работать.")


def cmd_time(core: VACore, phrase: str):
    from plugins import plugin_datetime
    plugin_datetime.play_time(core, phrase)