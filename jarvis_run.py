# Jarvis launcher for Irene.
#  - Vosk small (streaming) only listens for the wake word.
#  - After the wake word the whole phrase is recorded until ~1.3 s of silence (max 20 s),
#    then transcribed by GigaAM v2 (sherpa-onnx, CPU int8) -> far better for long sentences.
#  - Software AGC + Windows mic level 100%.
# Settings: options\listen.json   Log: jarvis.log
import os, sys, json, queue, time, datetime, traceback, difflib, collections
ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
sys.path.insert(0, ROOT)
LOG = open(os.path.join(ROOT, "jarvis.log"), "a", encoding="utf-8", buffering=1)
if sys.stdout is None or os.environ.get("JARVIS_LOGFILE", "1") == "1":
    sys.stdout = LOG
    sys.stderr = LOG
def log(*a):
    print(datetime.datetime.now().strftime("%H:%M:%S"), *a, flush=True)

import socket
_lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    _lock.bind(("127.0.0.1", 47651))   # single-instance guard
except OSError:
    sys.exit(0)

import numpy as np
import sounddevice as sd
import vosk
from vacore import VACore

import threading as _th
LISTEN_EVT = _th.Event()
vosk.SetLogLevel(-1)
SR = 16000
BLOCK = 1600            # 0.1 s
q = queue.Queue()
mic_blocked = False

DEFAULTS = {
    "asr_engine": "gigaam",          # gigaam | vosk
    "asr_threads": 6,
    "end_silence_sec": 1.3,          # end of phrase = this much silence after speech
    "max_phrase_sec": 20,            # hard limit for one phrase
    "pre_roll_sec": 3.0,             # audio kept from before the wake word was detected
    "follow_up_sec": 7,              # after a bare "Джарвис" wait this long for the question
    "max_gain": 12.0,                # software gain limit (AGC)
    "target_rms": 2200,              # AGC target level for the recognizer
    "min_speech_rms": 45,            # absolute minimum raw level treated as speech
    "speech_over_floor": 3.0,        # speech = raw level above noise floor * this
    "wake_fuzzy": 0.72,              # fuzzy match of a word to the wake word
    "wake_confirm_fuzzy": 0.6,       # wake word must also be found in the accurate transcript
    "set_mic_volume": True,
}
def load_cfg():
    p = os.path.join(ROOT, "options", "listen.json")
    cfg = dict(DEFAULTS)
    try:
        with open(p, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(DEFAULTS, f, ensure_ascii=False, indent=4)
    except Exception:
        log("listen.json error", traceback.format_exc())
    return cfg
CFG = load_cfg()

def block_mic():
    global mic_blocked
    mic_blocked = True
    try:
        import winsound; winsound.Beep(1200, 70)  # short audible ack: command recognized
    except Exception as e:
        log('beep error', e)

def callback(indata, frames, t, status):
    if not mic_blocked:
        q.put(bytes(indata))

def flush_queue():
    while not q.empty():
        try:
            q.get_nowait()
        except Exception:
            break

# ---------------- Windows mic level ----------------
_KEEP = []
def set_mic_volume():
    try:
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        import ctypes
        dev = AudioUtilities.GetMicrophone()
        iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        vol = ctypes.cast(iface, ctypes.POINTER(IAudioEndpointVolume))
        _KEEP.extend([dev, iface, vol])   # keep COM refs alive until exit (avoids a harmless Release traceback)
        before = vol.GetMasterVolumeLevelScalar()
        vol.SetMute(0, None)
        vol.SetMasterVolumeLevelScalar(1.0, None)
        log("mic level: %.0f%% -> %.0f%%" % (before * 100, vol.GetMasterVolumeLevelScalar() * 100))
    except Exception:
        log("mic level not set:", traceback.format_exc().splitlines()[-1])

# ---------------- AGC ----------------
class AGC:
    def __init__(self, cfg):
        self.cfg = cfg
        self.gain = 3.0
        self.floor = 60.0
        self.hist = collections.deque(maxlen=60)   # last 6 s of raw block rms
    def process(self, raw: np.ndarray):
        rms = float(np.sqrt(np.mean(raw.astype(np.float64) ** 2))) + 1e-6
        self.hist.append(rms)
        self.floor = max(20.0, float(np.percentile(self.hist, 20)))
        if rms > max(self.floor * 3.0, self.cfg["min_speech_rms"]):
            want = self.cfg["target_rms"] / rms
            want = min(max(want, 1.0), self.cfg["max_gain"])
            self.gain += (want - self.gain) * (0.3 if want < self.gain else 0.08)   # fast down, slow up
        out = np.clip(raw.astype(np.float32) * self.gain, -32768, 32767).astype(np.int16)
        return out, rms
    def is_speech(self, rms):
        return rms > max(self.floor * self.cfg["speech_over_floor"], self.cfg["min_speech_rms"])

# ---------------- ASR ----------------
class Recognizer:
    def __init__(self, vosk_model, cfg):
        self.vosk_model = vosk_model
        self.cfg = cfg
        self.giga = None
        if cfg["asr_engine"] == "gigaam":
            try:
                import sherpa_onnx
                d = os.path.join(ROOT, "models", "gigaam")
                self.giga = sherpa_onnx.OfflineRecognizer.from_nemo_ctc(
                    model=os.path.join(d, "model.int8.onnx"), tokens=os.path.join(d, "tokens.txt"),
                    num_threads=int(cfg["asr_threads"]), sample_rate=SR, feature_dim=64,
                    decoding_method="greedy_search")
                log("GigaAM v2 loaded")
            except Exception:
                log("GigaAM not available, falling back to Vosk:", traceback.format_exc().splitlines()[-1])
    def transcribe(self, pcm: np.ndarray) -> str:
        # peak-normalise the phrase (helps quiet / distant speech)
        x = pcm.astype(np.float32)
        peak = float(np.max(np.abs(x))) if len(x) else 0.0
        if peak > 50:
            x *= min(0.9 * 32768 / peak, 20.0) if peak < 0.9 * 32768 else 1.0
        x = np.clip(x, -32768, 32767)
        if self.giga is not None:
            s = self.giga.create_stream()
            s.accept_waveform(SR, (x / 32768.0).astype(np.float32))
            self.giga.decode_stream(s)
            return s.result.text.strip().lower()
        rec = vosk.KaldiRecognizer(self.vosk_model, SR)
        data = x.astype(np.int16).tobytes()
        for i in range(0, len(data), 8000):
            rec.AcceptWaveform(data[i:i + 8000])
        return json.loads(rec.FinalResult()).get("text", "").strip()

# ---------------- wake helpers ----------------
def wake_names(core):
    return [n for n in core.voiceAssNames if n]
def is_wake_word(w, names, thr):
    if w in names:
        return True
    return max((difflib.SequenceMatcher(None, w, n).ratio() for n in ("джарвис", "ирина")), default=0) >= thr
def find_wake(words, names, thr, limit=5):
    for i, w in enumerate(words[:limit]):
        if is_wake_word(w, names, thr):
            return i
    return -1
def partial_has_wake(text, names, thr):
    ws = text.split()
    return any(is_wake_word(w, names, thr) for w in ws[-3:])

def greeting(core):
    if os.environ.get('JARVIS_TEST_WAV'):
        return
    try:
        with open(os.path.join(ROOT, "apps.json"), encoding="utf-8") as f:
            g = json.load(f).get("greeting", {})
    except Exception:
        g = {"enabled": True, "text": "{part}! Пора работать."}
    if not g.get("enabled", True):
        return
    h = datetime.datetime.now().hour
    part = "Доброе утро" if 5 <= h < 12 else "Добрый день" if 12 <= h < 18 else "Добрый вечер" if 18 <= h < 23 else "Доброй ночи"
    core.say(g.get("text", "{part}!").format(part=part))

def main():
    global mic_blocked
    log("starting, python", sys.version.split()[0])
    if CFG["set_mic_volume"]:
        set_mic_volume()
    vmodel = vosk.Model(os.path.join(ROOT, "model"))
    log("vosk model loaded")
    asr = Recognizer(vmodel, CFG)
    core = VACore()
    core.init_with_plugins()
    names = wake_names(core)
    log("irene plugins loaded; names:", names)
    wake_rec = vosk.KaldiRecognizer(vmodel, SR)
    agc = AGC(CFG)
    ring = collections.deque(maxlen=int(CFG["pre_roll_sec"] * SR / BLOCK))

    def capture(follow_up=False):
        """Collect audio until the phrase really ended. Returns int16 numpy array or None."""
        t_start = time.time()
        spoken = False
        last_speech = time.time()
        n_speech_blocks = 0
        bufs = []
        if not follow_up:
            items = list(ring)
            bufs = [o for o, r in items]
            # was there speech right before the trigger (short phrase already finished)?
            for k, (o, r) in enumerate(reversed(items[-20:])):
                if agc.is_speech(r):
                    spoken = True
                    last_speech = t_start - k * BLOCK / SR
                    break
        limit = CFG["follow_up_sec"] if follow_up else CFG["max_phrase_sec"]
        while True:
            try:
                data = q.get(timeout=1.0)
            except queue.Empty:
                continue
            raw = np.frombuffer(data, dtype=np.int16)
            out, rms = agc.process(raw)
            bufs.append(out)
            if agc.is_speech(rms):
                last_speech = time.time()
                n_speech_blocks += 1
                if n_speech_blocks >= 2:
                    spoken = True
            now = time.time()
            if follow_up and not spoken and now - t_start > limit:
                return None
            if spoken and now - last_speech >= CFG["end_silence_sec"]:
                break
            if now - t_start > limit:
                break
        return np.concatenate(bufs) if bufs else None

    def run_phrase(text):
        mic_blocked_local = True
        ran = core.run_input_str(text, block_mic)
        log("command executed" if ran else "no command run")

    import contextlib, threading
    test_wav = os.environ.get("JARVIS_TEST_WAV")   # test hook: feed a wav file instead of the microphone
    if test_wav:
        def feeder():
            import wave
            LISTEN_EVT.wait()
            w = wave.open(test_wav)
            x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
            x = np.concatenate([np.zeros(SR, np.int16), x, np.zeros(SR * 5, np.int16)])
            t = time.time()
            for i in range(0, len(x) - BLOCK, BLOCK):
                while mic_blocked:
                    time.sleep(0.05)
                q.put(x[i:i + BLOCK].tobytes())
                t += BLOCK / SR
                time.sleep(max(0, t - time.time()))
            log("TEST: wav fed completely")
        threading.Thread(target=feeder, daemon=True).start()
        stream_cm = contextlib.nullcontext()
    else:
        stream_cm = sd.RawInputStream(samplerate=SR, blocksize=BLOCK, dtype="int16", channels=1, callback=callback)
    with stream_cm:
        log("microphone opened:", "TEST WAV" if test_wav else sd.query_devices(kind="input")["name"])
        try:
            greeting(core)
            log("greeting spoken")
        except Exception:
            log("greeting error", traceback.format_exc())
        mic_blocked = False
        flush_queue()
        LISTEN_EVT.set()
        log("listening (wake-word: vosk, phrase: %s)" % ("GigaAM" if asr.giga is not None else "vosk"))
        while True:
            data = q.get()
            raw = np.frombuffer(data, dtype=np.int16)
            out, rms = agc.process(raw)
            ring.append((out, rms))
            ob = out.tobytes()
            triggered = False
            if wake_rec.AcceptWaveform(ob):
                text = json.loads(wake_rec.Result()).get("text", "")
                if text:
                    log("vosk final:", text)
                if text and partial_has_wake(text, names, CFG["wake_fuzzy"]) or \
                        (text and any(is_wake_word(w, names, CFG["wake_fuzzy"]) for w in text.split())):
                    triggered = True
            else:
                part = json.loads(wake_rec.PartialResult()).get("partial", "")
                if part and partial_has_wake(part, names, CFG["wake_fuzzy"]):
                    triggered = True
            if not triggered:
                continue

            # ---- wake word heard: record the whole phrase ----
            t0 = time.time()
            log("wake word detected (gain x%.1f, floor %.0f)" % (agc.gain, agc.floor))
            pcm = capture()
            wake_rec.Reset()
            ring.clear()
            if pcm is None or len(pcm) < SR // 4:
                continue
            dur = len(pcm) / SR
            t_tr = time.time()
            text = asr.transcribe(pcm)
            log("heard (%.1fs audio, transcribed in %.2fs): %s" % (dur, time.time() - t_tr, text))
            words = text.split()
            wi = find_wake(words, names, CFG["wake_confirm_fuzzy"], limit=len(words))
            if wi < 0:
                log("wake word not confirmed -> ignored")
                flush_queue()
                continue
            cmd = " ".join(words[wi + 1:])
            if not cmd:
                # bare "Джарвис": say "Слушаю" and wait for the question without the wake word
                mic_blocked = True
                core.say("Слушаю")
                mic_blocked = False
                flush_queue()
                pcm2 = capture(follow_up=True)
                if pcm2 is None or len(pcm2) < SR // 4:
                    log("no follow-up phrase")
                    flush_queue(); wake_rec.Reset(); ring.clear()
                    continue
                text2 = asr.transcribe(pcm2)
                log("follow-up heard:", text2)
                w2 = text2.split()
                j = find_wake(w2, names, CFG["wake_confirm_fuzzy"], limit=2)
                cmd = " ".join(w2[j + 1:]) if j >= 0 else text2
                if not cmd:
                    flush_queue(); wake_rec.Reset(); ring.clear()
                    continue
            run_phrase("джарвис " + cmd)
            mic_blocked = False
            flush_queue()
            wake_rec.Reset()
            ring.clear()

if __name__ == "__main__":
    while True:
        try:
            main()
        except Exception:
            log("CRASH", traceback.format_exc())
            time.sleep(10)
