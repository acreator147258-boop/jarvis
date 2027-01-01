# Brain plugin: free-form phrases (not matching any command) go to a cloud LLM via OpenRouter
# (OpenAI-compatible API). provider="ollama" keeps the old local Ollama path as an option.
# Options: options\plugin_brain.json (provider, model, fallback_models, system_prompt, ...)
# API key: environment variable OPENROUTER_API_KEY, or file options\openrouter_key.txt (never logged).
import os, re, json, time, threading, subprocess, datetime, traceback, urllib.request, urllib.error, socket
from vacore import VACore

modname = os.path.basename(__file__)[:-3]
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HISTORY = []   # [{"role":..., "content":...}] in RAM only

SYSTEM_PROMPT = ("Ты — Джарвис, мужской голосовой ассистент Амира. Всегда говори о себе в мужском роде "
                 "(понял, готов, сделал, не расслышал). Отвечай по-русски, кратко: 1-3 предложения, "
                 "без markdown, без списков, без эмодзи и без символов форматирования. Обращайся к Амиру на «вы» или по имени. Вопросы распознаются из речи и могут быть искажены: понимай по смыслу; «питон» почти всегда означает язык программирования Python (Амир учит Python и готовится к поступлению в университет).")

def _log(*a):
    print(datetime.datetime.now().strftime("%H:%M:%S"), "[BRAIN]", *a, flush=True)

def start(core: VACore):
    return {
        "name": "Brain (OpenRouter cloud)",
        "version": "2.0",
        "require_online": False,
        "description": "Свободные вопросы после слова «Джарвис» уходят в облачную модель через OpenRouter.",
        "default_options": {
            "enabled": True,
            "provider": "openrouter",
            "base_url": "https://openrouter.ai/api/v1",
            "model": "google/gemini-2.5-flash-lite",
            "fallback_models": ["google/gemini-3.1-flash-lite"],
            "api_key_file": "options\\openrouter_key.txt",
            "system_prompt": SYSTEM_PROMPT,
            "history_turns": 6,
            "filler_after_sec": 2.0,
            "filler_text": "Сейчас подумаю",
            "unavailable_text": "Не могу связаться с облачным мозгом. Проверьте интернет.",
            "num_predict": 200,
            "temperature": 0.4,
            "timeout_sec": 20,
            "keep_alive": "10m",
            "ollama_exe": "D:\\Ollama\\ollama.exe",
        },
    }

def start_with_options(core: VACore, manifest: dict):
    core.fallback_handler = handle

def _opts(core):
    o = dict(core.plugin_options(modname) or {})
    if o.get("provider", "openrouter") == "openrouter":
        # options saved by the old local version: never send cloud requests to localhost
        if "127.0.0.1" in str(o.get("base_url", "")) or "localhost" in str(o.get("base_url", "")) or not o.get("base_url"):
            o["base_url"] = "https://openrouter.ai/api/v1"
        if ":" in str(o.get("model", "")) and "/" not in str(o.get("model", "")) or not o.get("model"):
            o["model"] = "google/gemini-2.5-flash-lite"
    return o

def _api_key(o):
    k = (os.environ.get("OPENROUTER_API_KEY") or "").strip()
    if k:
        return k
    p = o.get("api_key_file") or os.path.join("options", "openrouter_key.txt")
    if not os.path.isabs(p):
        p = os.path.join(ROOT, p)
    try:
        with open(p, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""

def _alive(base, timeout=3):
    try:
        urllib.request.urlopen(base + "/api/tags", timeout=timeout).read()
        return True
    except Exception:
        return False

def _ensure_ollama(o):
    base = o.get("base_url") or "http://127.0.0.1:11434"
    if _alive(base):
        return True
    exe = o.get("ollama_exe", "")
    if exe and os.path.exists(exe):
        _log("ollama not running, starting", exe)
        try:
            subprocess.Popen([exe, "serve"], creationflags=0x08000000, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            _log("start error", traceback.format_exc())
        for _ in range(20):
            time.sleep(1)
            if _alive(base):
                return True
    return False

_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")

def _clean(t: str) -> str:
    t = re.sub(r"<think>.*?</think>", "", t, flags=re.S | re.I)
    t = re.sub(r"</?think>", "", t, flags=re.I)
    t = _EMOJI.sub("", t)
    t = re.sub(r"[*_`#>~]+", "", t)
    t = re.sub(r"^\s*[-•]\s+", "", t, flags=re.M)
    t = re.sub(r"\s*\n+\s*", " ", t)
    return t.strip()

def _messages(o, question):
    now = datetime.datetime.now().strftime("%d.%m.%Y, %H:%M")
    return [{"role": "system", "content": o["system_prompt"] + " Текущие дата и время на компьютере Амира: " + now + ". Ты не можешь открывать программы сам — это делают голосовые команды."}] + HISTORY[-2 * int(o["history_turns"]):] + \
           [{"role": "user", "content": question}]

def _post(url, body, headers, timeout):
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))

def _chat_ollama(o, question):
    body = {"model": o["model"], "messages": _messages(o, question), "stream": False, "think": False,
            "keep_alive": o.get("keep_alive", "10m"),
            "options": {"num_predict": int(o["num_predict"]), "temperature": float(o["temperature"])}}
    data = _post(o["base_url"].rstrip("/") + "/api/chat", body, {"Content-Type": "application/json"}, int(o["timeout_sec"]))
    return _clean(data.get("message", {}).get("content", ""))

def _chat_openrouter(o, question):
    key = _api_key(o)
    if not key:
        raise RuntimeError("OpenRouter API key not found")
    models = [o["model"]] + [m for m in (o.get("fallback_models") or []) if m and m != o["model"]]
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key,
               "X-Title": "Jarvis"}
    timeout = float(o.get("timeout_sec", 20))
    deadline = time.time() + timeout * 1.5   # total budget across fallback models
    last = None
    for m in models:
        left = deadline - time.time()
        if left < 3:
            break
        body = {"model": m, "messages": _messages(o, question), "stream": False,
                "max_tokens": int(o["num_predict"]), "temperature": float(o["temperature"]),
                "reasoning": {"enabled": False}}
        try:
            data = _post(o["base_url"].rstrip("/") + "/chat/completions", body, headers, min(timeout, left))
            if "error" in data and not data.get("choices"):
                raise RuntimeError("api error: %s" % str(data["error"])[:200])
            msg = (data.get("choices") or [{}])[0].get("message", {}) or {}
            text = _clean(msg.get("content") or "")
            if text:
                if m != o["model"]:
                    _log("answered by fallback model", m)
                return text
            last = RuntimeError("empty reply from " + m)
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode("utf-8", "replace")[:200]
            except Exception:
                detail = ""
            _log("model", m, "HTTP", e.code, detail)
            last = e
            if e.code in (401, 403):
                break   # bad key: other models won't help
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
            _log("model", m, "network error:", repr(e)[:200])
            last = e
            if isinstance(getattr(e, "reason", None), socket.gaierror):
                break   # no internet
        except Exception as e:
            _log("model", m, "error:", repr(e)[:200])
            last = e
    raise last or RuntimeError("no reply")

def _chat(o, question):
    if o.get("provider", "openrouter") == "ollama":
        return _chat_ollama(o, question)
    return _chat_openrouter(o, question)

def handle(core: VACore, phrase: str):
    o = _opts(core)
    phrase = (phrase or "").strip()
    if not o.get("enabled", True):
        core.say("Извини, я не понял")
        return
    if not phrase:
        core.say("Слушаю")
        return
    t0 = time.time()
    _log("question:", phrase)
    if o.get("provider", "openrouter") == "ollama" and not _ensure_ollama(o):
        _log("ollama unavailable")
        core.say(o["unavailable_text"])
        return
    result = {}
    def work():
        try:
            result["text"] = _chat(o, phrase)
        except Exception:
            result["err"] = traceback.format_exc()
    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(float(o["filler_after_sec"]))
    if th.is_alive() and o.get("filler_text"):
        core.say(o["filler_text"])
    th.join()
    dt = time.time() - t0
    if "err" in result or not result.get("text"):
        _log("ERROR after %.1fs" % dt, result.get("err", "empty reply"))
        core.say(o["unavailable_text"])
        return
    ans = result["text"]
    _log("answer (%.1fs): %s" % (dt, ans))
    HISTORY.append({"role": "user", "content": phrase})
    HISTORY.append({"role": "assistant", "content": ans})
    del HISTORY[:-2 * int(o["history_turns"])]
    core.say(ans)
