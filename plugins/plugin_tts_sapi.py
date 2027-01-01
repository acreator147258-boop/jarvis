# TTS plugin: direct SAPI5 via win32com. One persistent voice object in a dedicated COM thread (fast, thread-safe).
# Logs every call. Options: options\plugin_tts_sapi.json (voiceTokenId, voiceContains, rate -10..10, volume 0..100)
import os, re, time, queue, threading, traceback, datetime
from vacore import VACore

modname = os.path.basename(__file__)[:-3]
_q = queue.Queue()
_started = False
_lock = threading.Lock()
_core = None

_JARVIS = re.compile(r"(дж)(а)(рвис\w*)", re.IGNORECASE)

def stress(text: str) -> str:
    # Name must be pronounced ДЖА'РВИС (stress on first A). MS Pavel/Irina honour U+0301 after the vowel.
    return _JARVIS.sub("\\1\\2\u0301\\3", str(text))

def _log(*a):
    print(datetime.datetime.now().strftime("%H:%M:%S"), "[TTS]", *a, flush=True)

def start(core: VACore):
    return {
        "name": "TTS SAPI (win32com)",
        "version": "2.0",
        "require_online": False,
        "default_options": {
            "voiceTokenId": "HKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Speech_OneCore\\Voices\\Tokens\\MSTTS_V110_ruRU_PavelM",
            "voiceContains": "Irina",
            "rate": 3,
            "volume": 100,
        },
        "tts": {"sapi": (init, say, towavfile)},
    }

def start_with_options(core: VACore, manifest: dict):
    pass

def _make_voice(opts):
    import win32com.client
    sp = win32com.client.Dispatch("SAPI.SpVoice")
    vname = None
    tid = str(opts.get("voiceTokenId", "")).strip()
    if tid:
        try:
            tok = win32com.client.Dispatch("SAPI.SpObjectToken")
            tok.SetId(tid)
            sp.Voice = tok
            vname = tok.GetDescription()
        except Exception as e:
            _log("voiceTokenId failed, fallback to voiceContains:", e)
    if vname is None:
        voices = sp.GetVoices()
        want = str(opts.get("voiceContains", "Irina")).lower()
        for i in range(voices.Count):
            if want in voices.Item(i).GetDescription().lower():
                sp.Voice = voices.Item(i)
                break
        vname = sp.Voice.GetDescription()
    sp.Volume = int(opts.get("volume", 100))
    sp.Rate = int(opts.get("rate", 3))
    return sp, vname

def _worker():
    import pythoncom
    pythoncom.CoInitialize()
    opts = _core.plugin_options(modname)
    sp = None
    try:
        sp, vname = _make_voice(opts)
        _log("voice ready:", vname, "| rate", sp.Rate, "| volume", sp.Volume)
    except Exception:
        _log("ERROR creating voice", traceback.format_exc())
    while True:
        text, wavfile, done = _q.get()
        t0 = time.time()
        try:
            if sp is None:
                sp, vname = _make_voice(opts)
            if wavfile:
                import win32com.client
                fs = win32com.client.Dispatch("SAPI.SpFileStream")
                fs.Open(wavfile, 3)
                old = sp.AudioOutputStream
                sp.AudioOutputStream = fs
                sp.Speak(text, 0)
                fs.Close()
                sp.AudioOutputStream = old
            else:
                _log("say:", text)
                sp.Speak(text, 0)  # synchronous
                _log("done in %.1fs" % (time.time() - t0))
        except Exception:
            _log("ERROR", traceback.format_exc())
        finally:
            done.set()

def init(core: VACore):
    global _started, _core
    with _lock:
        if not _started:
            _core = core
            threading.Thread(target=_worker, daemon=True, name="tts-sapi").start()
            _started = True

def _run(core, text, wavfile=None):
    init(core)
    done = threading.Event()
    _q.put((stress(text), wavfile, done))
    done.wait(120)

def say(core: VACore, text: str):
    _run(core, str(text))

def towavfile(core: VACore, text: str, wavfile: str):
    _run(core, str(text), wavfile)