import base64
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
import uvicorn

BASE_DIR = Path(__file__).resolve().parent
OPTIONS_DIR = BASE_DIR / "options"
PLUGINS_DIR = BASE_DIR / "plugins"
BACKUP_DIR = BASE_DIR / "options_backups"

app = FastAPI(title="JARVIS • Панель управления")

JARVIS_NAMES_STR = (
    "джарвис|джарвиса|джарвису|джарвисом|джарвисе|"
    "джервис|джарвес|жарвис|джарвиз|ярвис|джарви|jarvis"
)


def ensure_dirs():
    OPTIONS_DIR.mkdir(exist_ok=True)
    PLUGINS_DIR.mkdir(exist_ok=True)
    BACKUP_DIR.mkdir(exist_ok=True)


def load_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_json(path: Path, data: Dict[str, Any]):
    ensure_dirs()
    if path.exists():
        shutil.copy2(path, BACKUP_DIR / f"{path.name}.bak")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=4), encoding="utf-8")


@app.get("/", response_class=HTMLResponse)
async def index():
    return HTML_TEMPLATE


@app.get("/api/suit-image")
async def suit_image():
    """Если в корне лежит ironman.png или suit.png — отдаёт его на левую панель"""
    for candidate in ["ironman.png", "ironman.jpg", "suit.png", "suit.jpg"]:
        p = BASE_DIR / candidate
        if p.exists():
            mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
            return Response(content=p.read_bytes(), media_type=mime)
    return Response(status_code=404)


@app.get("/api/status")
async def get_status():
    ensure_dirs()
    core = load_json(OPTIONS_DIR / "core.json")
    sapi = load_json(OPTIONS_DIR / "plugin_tts_sapi.json")

    options_files = sorted([f.name for f in OPTIONS_DIR.glob("*.json")])
    plugins_files = sorted([f.name for f in PLUGINS_DIR.glob("*.py") if not f.name.startswith("__")])

    # Извлекаем красивое имя голоса (например Pavel из MSTTS_V110_ruRU_PavelM)
    token_id = sapi.get("voiceTokenId", "")
    voice_name = sapi.get("voiceContains") or "Pavel"
    if "Pavel" in token_id:
        voice_name = "Pavel"
    elif "Irina" in token_id:
        voice_name = "Irina"
    elif token_id:
        voice_name = token_id.split("_")[-1]

    brain_model = (
        core.get("openai_generic_model")
        or core.get("openai_tools_model")
        or "qwen3:8b"
    )

    # SAPI rate (-10..10) -> 0.5x..2.0x (по умолчанию rate=2 -> ~1.1x или 1.0x)
    raw_rate = sapi.get("rate", 0)
    speed_x = round(max(0.5, min(2.0, 1.0 + (raw_rate * 0.1))), 1)
    volume = int(sapi.get("volume", 85))

    return {
        "voice": voice_name,
        "brain": brain_model,
        "mic_active": True,
        "autostart": bool(core.get("autostart", True)),
        "speed_x": speed_x,
        "volume": volume,
        "options": options_files,
        "plugins": plugins_files,
    }


@app.post("/api/audio-settings")
async def update_audio_settings(request: Request):
    """Сохраняет скорость речи и громкость в options/plugin_tts_sapi.json"""
    payload = await request.json()
    sapi_path = OPTIONS_DIR / "plugin_tts_sapi.json"
    sapi = load_json(sapi_path)

    if "speed_x" in payload:
        speed_x = float(payload["speed_x"])
        sapi["rate"] = int(round((speed_x - 1.0) * 10))
    if "volume" in payload:
        sapi["volume"] = int(payload["volume"])

    save_json(sapi_path, sapi)
    return {"ok": True, "rate": sapi.get("rate"), "volume": sapi.get("volume")}


@app.post("/api/toggle-state")
async def toggle_state(request: Request):
    payload = await request.json()
    key = payload.get("key")
    core_path = OPTIONS_DIR / "core.json"
    core = load_json(core_path)
    if key == "autostart":
        core["autostart"] = not bool(core.get("autostart", True))
        save_json(core_path, core)
        return {"ok": True, "autostart": core["autostart"]}
    return {"ok": True}


@app.post("/api/rename-jarvis")
async def rename_to_jarvis():
    core_path = OPTIONS_DIR / "core.json"
    core = load_json(core_path)
    core["voiceAssNames"] = JARVIS_NAMES_STR
    save_json(core_path, core)
    return {"ok": True}


@app.get("/api/options/{filename}")
async def read_option(filename: str):
    target = (OPTIONS_DIR / filename).resolve()
    if target.parent != OPTIONS_DIR.resolve() or not target.exists():
        raise HTTPException(status_code=404, detail="Файл не найден")
    return {"filename": filename, "content": load_json(target)}


@app.post("/api/options/{filename}")
async def save_option(filename: str, request: Request):
    target = (OPTIONS_DIR / filename).resolve()
    if target.parent != OPTIONS_DIR.resolve():
        raise HTTPException(status_code=400, detail="Некорректное имя")
    payload = await request.json()
    content = payload.get("content")
    if not isinstance(content, dict):
        raise HTTPException(status_code=400, detail="Ожидался JSON-объект")
    save_json(target, content)
    return {"ok": True, "message": f"Сохранено: options/{filename}"}


@app.get("/api/plugins/{filename}")
async def read_plugin(filename: str):
    target = (PLUGINS_DIR / filename).resolve()
    if target.parent != PLUGINS_DIR.resolve() or not target.exists():
        raise HTTPException(status_code=404, detail="Плагин не найден")
    return {"filename": filename, "code": target.read_text(encoding="utf-8", errors="replace")}


@app.post("/api/command")
async def run_command(request: Request):
    payload = await request.json()
    cmd = (payload.get("command") or "").strip()
    if not cmd:
        raise HTTPException(status_code=400, detail="Пустая команда")

    inline_script = (
        "import sys; sys.path.insert(0, '.'); "
        "from vacore import VACore; "
        "core = VACore(); core.init_with_plugins(); "
        f"core.execute_next({json.dumps(cmd, ensure_ascii=False)}, core.context); "
        "print('LAST_SAY:', getattr(core, 'lastSay', ''))"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", inline_script],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=30,
        )
        raw_out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        reply = ""
        for line in raw_out.splitlines():
            if line.startswith("LAST_SAY:"):
                reply = line.replace("LAST_SAY:", "", 1).strip()
        return {
            "ok": True,
            "reply": reply or f"Директива «{cmd}» принята к исполнению, сэр.",
            "raw": raw_out.strip(),
        }
    except Exception as e:
        return {"ok": False, "reply": f"Сбой выполнения: {e}", "raw": str(e)}


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>JARVIS • ПАНЕЛЬ УПРАВЛЕНИЯ</title>
<style>
  :root {
    --bg-dark: #06090f;
    --panel-bg: rgba(11, 17, 26, 0.86);
    --panel-border: rgba(212, 162, 89, 0.34);
    --gold: #e4b464;
    --gold-bright: #ffd280;
    --red-glow: #ef4444;
    --red-dim: rgba(239, 68, 68, 0.25);
    --cyan-core: #38bdf8;
    --green-online: #4ade80;
    --text-main: #f3f4f6;
    --text-muted: #9ca3af;
  }

  * { box-sizing: border-box; margin: 0; padding: 0; }

  body {
    background:
      radial-gradient(circle at 28% 58%, rgba(220, 38, 38, 0.22) 0%, transparent 45%),
      radial-gradient(circle at 78% 24%, rgba(228, 180, 100, 0.14) 0%, transparent 42%),
      linear-gradient(135deg, #05070c 0%, #0b1019 50%, #060911 100%);
    color: var(--text-main);
    font-family: 'Segoe UI', Roboto, Arial, sans-serif;
    min-height: 100vh;
    display: flex;
    flex-direction: column;
    overflow-x: hidden;
  }

  /* Фоновая техно-сетка */
  body::before {
    content: "";
    position: fixed;
    inset: 0;
    background-image:
      linear-gradient(rgba(228, 180, 100, 0.035) 1px, transparent 1px),
      linear-gradient(90deg, rgba(228, 180, 100, 0.035) 1px, transparent 1px);
    background-size: 40px 40px;
    pointer-events: none;
    z-index: 0;
  }

  /* Верхний бар */
  .topbar {
    position: relative;
    z-index: 2;
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 12px 26px;
    background: rgba(8, 12, 19, 0.92);
    border-bottom: 1px solid var(--panel-border);
    box-shadow: 0 4px 24px rgba(0, 0, 0, 0.65);
  }

  .brand-title {
    display: flex;
    align-items: center;
    gap: 14px;
    font-size: 1.25rem;
    font-weight: 700;
    letter-spacing: 2.5px;
    color: var(--gold-bright);
  }

  .brand-dot { color: var(--red-glow); font-size: 1.1rem; }

  .topbar-right {
    display: flex;
    align-items: center;
    gap: 20px;
  }

  .hud-btn {
    background: rgba(228, 180, 100, 0.1);
    border: 1px solid var(--panel-border);
    color: var(--gold-bright);
    padding: 6px 14px;
    border-radius: 6px;
    cursor: pointer;
    font-size: 0.78rem;
    letter-spacing: 1px;
    text-transform: uppercase;
    transition: 0.2s;
  }
  .hud-btn:hover {
    background: rgba(228, 180, 100, 0.25);
    box-shadow: 0 0 12px rgba(228, 180, 100, 0.3);
  }

  .workshop-box {
    text-align: right;
    border-right: 1px solid rgba(255,255,255,0.15);
    padding-right: 18px;
  }
  .workshop-title {
    font-size: 0.85rem;
    font-weight: 700;
    letter-spacing: 1.5px;
  }
  .workshop-sub {
    font-size: 0.7rem;
    color: var(--text-muted);
    letter-spacing: 1px;
  }
  .workshop-sub span { color: var(--red-glow); }

  .clock-box {
    text-align: right;
    font-variant-numeric: tabular-nums;
  }
  .clock-time { font-size: 0.95rem; font-weight: 600; color: #fff; }
  .clock-date { font-size: 0.72rem; color: var(--text-muted); }

  /* Основная сетка */
  .main-grid {
    position: relative;
    z-index: 1;
    flex: 1;
    display: grid;
    grid-template-columns: 1.15fr 1fr;
    gap: 24px;
    padding: 20px 26px;
    max-width: 1480px;
    width: 100%;
    margin: 0 auto;
  }
  @media (max-width: 1024px) {
    .main-grid { grid-template-columns: 1fr; }
  }

  /* Левая зона с костюмом и выносками */
  .suit-stage {
    position: relative;
    min-height: 560px;
    display: flex;
    align-items: center;
    justify-content: center;
    border-radius: 14px;
    background: radial-gradient(circle at 56% 52%, rgba(239, 68, 68, 0.14) 0%, rgba(7, 11, 18, 0.4) 68%);
    border: 1px solid rgba(228, 180, 100, 0.16);
    overflow: hidden;
  }

  /* Голографический подиум снизу */
  .platform-glow {
    position: absolute;
    bottom: 24px;
    left: 56%;
    transform: translateX(-50%);
    width: 340px;
    height: 74px;
    border-radius: 50%;
    border: 2px solid rgba(239, 68, 68, 0.65);
    box-shadow: 0 0 35px rgba(239, 68, 68, 0.55), inset 0 0 24px rgba(228, 180, 100, 0.4);
    pointer-events: none;
  }

  .suit-visual {
    position: relative;
    z-index: 2;
    margin-left: 130px;
    max-height: 510px;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .suit-visual img {
    max-height: 500px;
    object-fit: contain;
    filter: drop-shadow(0 0 24px rgba(239, 68, 68, 0.35));
  }

  /* Левые 4 карточки параметров */
  .telemetry-cards {
    position: absolute;
    left: 22px;
    top: 32px;
    bottom: 32px;
    z-index: 3;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    width: 215px;
  }

  .t-card {
    position: relative;
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 12px 14px;
    background: linear-gradient(135deg, rgba(16, 22, 34, 0.92), rgba(28, 16, 22, 0.85));
    border: 1px solid rgba(239, 68, 68, 0.45);
    border-radius: 10px;
    box-shadow: 0 0 18px rgba(0, 0, 0, 0.6), inset 0 0 10px rgba(239, 68, 68, 0.1);
    cursor: pointer;
    transition: 0.2s;
  }
  .t-card:hover {
    border-color: var(--gold-bright);
    transform: translateX(3px);
  }
  /* Выносная линия к костюму */
  .t-card::after {
    content: "";
    position: absolute;
    right: -56px;
    top: 50%;
    width: 56px;
    height: 1px;
    background: linear-gradient(90deg, rgba(239, 68, 68, 0.7), rgba(228, 180, 100, 0.25));
  }

  .t-icon {
    width: 34px;
    height: 34px;
    border-radius: 8px;
    background: rgba(239, 68, 68, 0.14);
    border: 1px solid rgba(239, 68, 68, 0.4);
    display: flex;
    align-items: center;
    justify-content: center;
    color: #f87171;
    flex-shrink: 0;
  }
  .t-label { font-size: 0.82rem; color: var(--text-muted); }
  .t-value { font-size: 0.95rem; font-weight: 600; color: #fff; margin-top: 2px; }

  /* Правая колонка виджетов */
  .right-col {
    display: flex;
    flex-direction: column;
    gap: 16px;
  }

  .hud-card {
    background: var(--panel-bg);
    border: 1px solid var(--panel-border);
    border-radius: 12px;
    padding: 16px 20px;
    box-shadow: 0 6px 24px rgba(0, 0, 0, 0.55), inset 0 0 18px rgba(228, 180, 100, 0.04);
    backdrop-filter: blur(8px);
  }

  /* Карточка JARVIS ONLINE + Реактор */
  .status-card {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 18px 24px;
  }
  .jarvis-heading {
    font-size: 2rem;
    font-weight: 800;
    letter-spacing: 3px;
    color: var(--gold);
    text-shadow: 0 0 14px rgba(228, 180, 100, 0.35);
  }
  .online-row {
    display: flex;
    align-items: center;
    gap: 8px;
    color: var(--green-online);
    font-weight: 700;
    letter-spacing: 3px;
    font-size: 0.9rem;
    margin-top: 4px;
  }
  .online-dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    background: var(--green-online);
    box-shadow: 0 0 10px var(--green-online);
  }
  .arc-energy {
    margin-top: 14px;
    font-size: 0.78rem;
    color: var(--text-muted);
    letter-spacing: 1px;
  }
  .arc-energy strong {
    display: block;
    font-size: 1.15rem;
    color: #fff;
    margin-top: 2px;
  }

  /* Многокольцевой реактор */
  .reactor-wrap {
    position: relative;
    width: 156px;
    height: 156px;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .ring-outer {
    position: absolute;
    inset: 4px;
    border-radius: 50%;
    border: 4px dashed var(--gold);
    animation: spinSlow 24s linear infinite;
    opacity: 0.85;
  }
  .ring-mid {
    position: absolute;
    inset: 22px;
    border-radius: 50%;
    border: 3px solid var(--red-glow);
    box-shadow: 0 0 18px rgba(239, 68, 68, 0.6), inset 0 0 14px rgba(239, 68, 68, 0.5);
  }
  .ring-core {
    width: 44px;
    height: 44px;
    border-radius: 50%;
    background: radial-gradient(circle, #ffffff 15%, #38bdf8 60%, #0284c7 100%);
    box-shadow: 0 0 24px #38bdf8, 0 0 42px rgba(56, 189, 248, 0.7);
  }
  .r-tag {
    position: absolute;
    font-size: 0.66rem;
    color: var(--gold-bright);
    letter-spacing: 1px;
    font-weight: 700;
  }
  .r-top { top: -6px; }
  .r-left { left: -24px; color: var(--text-muted); }
  .r-right { right: -34px; color: var(--text-muted); }

  @keyframes spinSlow {
    from { transform: rotate(0deg); }
    to { transform: rotate(360deg); }
  }

  /* Блок Голосовые команды */
  .section-head {
    display: flex;
    align-items: center;
    gap: 10px;
    font-size: 0.9rem;
    font-weight: 700;
    letter-spacing: 1.5px;
    color: var(--gold-bright);
    margin-bottom: 12px;
    text-transform: uppercase;
  }

  .cmd-list {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .cmd-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 7px 12px;
    border-left: 2px solid var(--gold);
    background: rgba(255, 255, 255, 0.02);
    border-radius: 0 6px 6px 0;
    cursor: pointer;
    transition: 0.15s;
  }
  .cmd-row:hover {
    background: rgba(228, 180, 100, 0.12);
  }
  .cmd-text { font-size: 0.9rem; color: #e5e7eb; }

  /* Эквалайзер волны справа от команды */
  .wave-bars {
    display: flex;
    align-items: center;
    gap: 3px;
    height: 18px;
  }
  .wave-bars span {
    width: 2px;
    background: var(--red-glow);
    border-radius: 2px;
    box-shadow: 0 0 6px var(--red-glow);
  }

  .cmd-input-row {
    display: flex;
    gap: 8px;
    margin-top: 10px;
  }
  .cmd-input-row input {
    flex: 1;
    background: rgba(5, 9, 16, 0.9);
    border: 1px solid rgba(228, 180, 100, 0.3);
    color: #fff;
    padding: 8px 12px;
    border-radius: 6px;
    font-size: 0.86rem;
    outline: none;
  }
  .cmd-input-row input:focus { border-color: var(--gold-bright); }

  /* Чат блок JARVIS */
  .chat-bubble-wrap {
    display: flex;
    align-items: flex-start;
    gap: 14px;
  }
  .helmet-badge {
    width: 44px;
    height: 44px;
    border-radius: 50%;
    border: 1px solid rgba(239, 68, 68, 0.6);
    background: rgba(239, 68, 68, 0.12);
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    color: #f87171;
  }
  .chat-box {
    flex: 1;
    background: rgba(18, 24, 34, 0.9);
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 10px;
    padding: 12px 14px;
    font-size: 0.9rem;
    line-height: 1.45;
    color: #f3f4f6;
    position: relative;
  }
  .chat-time {
    text-align: right;
    font-size: 0.72rem;
    color: var(--text-muted);
    margin-top: 4px;
  }

  /* Настройки воспроизведения */
  .slider-group { margin-bottom: 14px; }
  .slider-group:last-child { margin-bottom: 0; }
  .slider-top {
    display: flex;
    justify-content: space-between;
    font-size: 0.8rem;
    letter-spacing: 1px;
    color: var(--text-muted);
    margin-bottom: 6px;
  }
  .slider-top strong { color: var(--gold-bright); font-size: 0.9rem; }

  input[type="range"] {
    -webkit-appearance: none;
    width: 100%;
    height: 6px;
    border-radius: 4px;
    background: linear-gradient(90deg, var(--red-glow) 0%, var(--gold-bright) 100%);
    outline: none;
  }
  input[type="range"]::-webkit-slider-thumb {
    -webkit-appearance: none;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    background: #111827;
    border: 3px solid var(--gold-bright);
    box-shadow: 0 0 10px var(--gold-bright);
    cursor: pointer;
  }
  .scale-marks {
    display: flex;
    justify-content: space-between;
    font-size: 0.72rem;
    color: var(--text-muted);
    margin-top: 4px;
  }

  /* Нижний статус-бар */
  .bottombar {
    position: relative;
    z-index: 2;
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 10px 26px;
    background: rgba(8, 12, 19, 0.95);
    border-top: 1px solid var(--panel-border);
    font-size: 0.78rem;
    letter-spacing: 1.5px;
    color: var(--text-muted);
  }
  .bottom-left { display: flex; align-items: center; gap: 16px; }
  .status-ok { color: var(--green-online); font-weight: 600; }

  /* Модальный ящик редактора конфигов/плагинов */
  .drawer {
    position: fixed;
    inset: 0;
    background: rgba(3, 6, 12, 0.85);
    z-index: 50;
    display: none;
    align-items: center;
    justify-content: center;
    padding: 24px;
  }
  .drawer-inner {
    width: 100%;
    max-width: 1050px;
    background: #0b111b;
    border: 1px solid var(--gold);
    border-radius: 12px;
    padding: 20px;
    display: grid;
    grid-template-columns: 260px 1fr;
    gap: 16px;
    max-height: 85vh;
  }
  .file-list { overflow-y: auto; max-height: 68vh; }
  .file-item {
    padding: 8px 10px;
    border: 1px solid rgba(228,180,100,0.2);
    border-radius: 6px;
    margin-bottom: 6px;
    cursor: pointer;
    font-size: 0.82rem;
  }
  .file-item:hover { background: rgba(228,180,100,0.15); }
  .drawer textarea {
    width: 100%;
    height: 60vh;
    background: #05080f;
    color: #ffd280;
    border: 1px solid rgba(228,180,100,0.3);
    border-radius: 8px;
    padding: 12px;
    font-family: Consolas, monospace;
    font-size: 0.85rem;
  }
</style>
</head>
<body>

  <!-- Верхняя шапка -->
  <header class="topbar">
    <div class="brand-title">
      <svg width="30" height="34" viewBox="0 0 64 74" fill="none">
        <path d="M12 10L32 2L52 10L58 34L48 64L32 72L16 64L6 34L12 10Z" fill="#e4b464" stroke="#ffd280" stroke-width="2"/>
        <path d="M16 26L28 31L26 36L14 32L16 26Z" fill="#0b1019"/>
        <path d="M48 26L36 31L38 36L50 32L48 26Z" fill="#0b1019"/>
        <path d="M22 54H42L38 62H26L22 54Z" fill="#0b1019"/>
      </svg>
      <span>JARVIS <span class="brand-dot">•</span> ПАНЕЛЬ УПРАВЛЕНИЯ</span>
    </div>

    <div class="topbar-right">
      <button class="hud-btn" onclick="renameJarvis()">Имя: J.A.R.V.I.S.</button>
      <button class="hud-btn" onclick="openDrawer()">Конфиги и плагины</button>
      <div class="workshop-box">
        <div class="workshop-title">WORKSHOP_07</div>
        <div class="workshop-sub">STARK INDUSTRIES <span>▲</span></div>
      </div>
      <div class="clock-box">
        <div class="clock-time" id="hudTime">23:47:12</div>
        <div class="clock-date" id="hudDate">05.12.2026</div>
      </div>
    </div>
  </header>

  <!-- Главный экран -->
  <main class="main-grid">
    <!-- Левая часть: костюм + 4 датчика -->
    <section class="suit-stage">
      <div class="telemetry-cards">
        <div class="t-card" onclick="openDrawer()">
          <div class="t-icon">🔊</div>
          <div>
            <div class="t-label">Голос:</div>
            <div class="t-value" id="valVoice">Pavel</div>
          </div>
        </div>

        <div class="t-card" onclick="openDrawer()">
          <div class="t-icon">🧠</div>
          <div>
            <div class="t-label">Мозг:</div>
            <div class="t-value" id="valBrain">qwen3:8b</div>
          </div>
        </div>

        <div class="t-card">
          <div class="t-icon">🎙️</div>
          <div>
            <div class="t-label">Микрофон:</div>
            <div class="t-value" id="valMic">активен</div>
          </div>
        </div>

        <div class="t-card" onclick="toggleAutostart()">
          <div class="t-icon">⏻</div>
          <div>
            <div class="t-label">Автозапуск:</div>
            <div class="t-value" id="valAuto">вкл</div>
          </div>
        </div>
      </div>

      <div class="suit-visual" id="suitContainer">
        <!-- По умолчанию голографический силуэт Mark LXXXV; если положить ironman.png в папку проекта — загрузится картинка -->
        <svg id="suitSvg" width="320" height="490" viewBox="0 0 320 490" fill="none">
          <defs>
            <linearGradient id="armorRed" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stop-color="#b91c1c"/>
              <stop offset="50%" stop-color="#7f1d1d"/>
              <stop offset="100%" stop-color="#450a0a"/>
            </linearGradient>
            <linearGradient id="armorGold" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#fcd34d"/>
              <stop offset="100%" stop-color="#b45309"/>
            </linearGradient>
          </defs>
          <!-- Шлем -->
          <rect x="134" y="22" width="52" height="64" rx="24" fill="url(#armorRed)" stroke="#e4b464" stroke-width="2"/>
          <path d="M142 36H178L174 72H146L142 36Z" fill="url(#armorGold)"/>
          <rect x="145" y="48" width="12" height="4" rx="2" fill="#e0f2fe"/>
          <rect x="163" y="48" width="12" height="4" rx="2" fill="#e0f2fe"/>
          <!-- Торс и плечи -->
          <path d="M92 98L134 88H186L228 98L212 225H108L92 98Z" fill="url(#armorRed)" stroke="#e4b464" stroke-width="2"/>
          <path d="M126 168H194L186 218H134L126 168Z" fill="url(#armorGold)" opacity="0.85"/>
          <!-- Реактор на груди -->
          <circle cx="160" cy="136" r="18" fill="#0ea5e9" stroke="#e0f2fe" stroke-width="3"/>
          <circle cx="160" cy="136" r="9" fill="#ffffff"/>
          <!-- Руки -->
          <rect x="66" y="106" width="26" height="145" rx="12" fill="url(#armorRed)" stroke="#e4b464" stroke-width="1.5"/>
          <rect x="228" y="106" width="26" height="145" rx="12" fill="url(#armorRed)" stroke="#e4b464" stroke-width="1.5"/>
          <!-- Ноги -->
          <rect x="112" y="230" width="38" height="225" rx="14" fill="url(#armorRed)" stroke="#e4b464" stroke-width="1.5"/>
          <rect x="170" y="230" width="38" height="225" rx="14" fill="url(#armorRed)" stroke="#e4b464" stroke-width="1.5"/>
          <rect x="118" y="255" width="26" height="65" rx="8" fill="url(#armorGold)" opacity="0.85"/>
          <rect x="176" y="255" width="26" height="65" rx="8" fill="url(#armorGold)" opacity="0.85"/>
        </svg>
      </div>

      <div class="platform-glow"></div>
    </section>

    <!-- Правая колонка -->
    <section class="right-col">
      <!-- 1. JARVIS ONLINE + Реактор -->
      <div class="hud-card status-card">
        <div>
          <div class="jarvis-heading">JARVIS</div>
          <div class="online-row"><span class="online-dot"></span> ONLINE</div>
          <div class="arc-energy">
            ЭНЕРГИЯ ДУГИ
            <strong>100%</strong>
          </div>
        </div>

        <div class="reactor-wrap">
          <span class="r-tag r-top">100%</span>
          <span class="r-tag r-left">PWR</span>
          <span class="r-tag r-right">STABLE</span>
          <div class="ring-outer"></div>
          <div class="ring-mid"></div>
          <div class="ring-core"></div>
        </div>
      </div>

      <!-- 2. Голосовые команды -->
      <div class="hud-card">
        <div class="section-head">🎙️ ГОЛОСОВЫЕ КОМАНДЫ</div>
        <div class="cmd-list">
          <div class="cmd-row" onclick="executeCommand('открой телеграм')">
            <span class="cmd-text">открой телеграм</span>
            <div class="wave-bars">
              <span style="height:6px"></span><span style="height:14px"></span><span style="height:9px"></span>
              <span style="height:17px"></span><span style="height:8px"></span><span style="height:13px"></span>
              <span style="height:6px"></span><span style="height:15px"></span><span style="height:10px"></span>
            </div>
          </div>
          <div class="cmd-row" onclick="executeCommand('пора работать')">
            <span class="cmd-text">пора работать</span>
            <div class="wave-bars">
              <span style="height:10px"></span><span style="height:16px"></span><span style="height:7px"></span>
              <span style="height:14px"></span><span style="height:18px"></span><span style="height:9px"></span>
              <span style="height:13px"></span><span style="height:6px"></span><span style="height:12px"></span>
            </div>
          </div>
          <div class="cmd-row" onclick="executeCommand('сколько времени')">
            <span class="cmd-text">сколько времени</span>
            <div class="wave-bars">
              <span style="height:8px"></span><span style="height:12px"></span><span style="height:17px"></span>
              <span style="height:9px"></span><span style="height:15px"></span><span style="height:7px"></span>
              <span style="height:14px"></span><span style="height:11px"></span><span style="height:6px"></span>
            </div>
          </div>
        </div>
        <div class="cmd-input-row">
          <input type="text" id="customCmd" placeholder="Введите команду для JARVIS..." onkeydown="if(event.key==='Enter') sendCustomCmd()" />
          <button class="hud-btn" onclick="sendCustomCmd()">Пуск</button>
        </div>
      </div>

      <!-- 3. Чат JARVIS -->
      <div class="hud-card">
        <div class="section-head">🤖 JARVIS</div>
        <div class="chat-bubble-wrap">
          <div class="helmet-badge">
            <svg width="24" height="28" viewBox="0 0 64 74" fill="none">
              <path d="M12 10L32 2L52 10L58 34L48 64L32 72L16 64L6 34L12 10Z" fill="#ef4444"/>
              <rect x="16" y="30" width="12" height="4" fill="#fff"/>
              <rect x="36" y="30" width="12" height="4" fill="#fff"/>
            </svg>
          </div>
          <div class="chat-box">
            <div id="jarvisReply">Здравствуйте, Амир! Что будем делать сегодня?</div>
            <div class="chat-time" id="chatTime">23:46</div>
          </div>
        </div>
      </div>

      <!-- 4. Настройки воспроизведения -->
      <div class="hud-card">
        <div class="section-head">🎛️ НАСТРОЙКИ ВОСПРОИЗВЕДЕНИЯ</div>

        <div class="slider-group">
          <div class="slider-top">
            <span>СКОРОСТЬ РЕЧИ</span>
            <strong id="speedLabel">1.0x</strong>
          </div>
          <input type="range" id="speedSlider" min="0.5" max="2.0" step="0.1" value="1.0"
                 oninput="document.getElementById('speedLabel').textContent = parseFloat(this.value).toFixed(1) + 'x'"
                 onchange="saveAudio()" />
          <div class="scale-marks"><span>0.5x</span><span>1.0x</span><span>2.0x</span></div>
        </div>

        <div class="slider-group">
          <div class="slider-top">
            <span>ГРОМКОСТЬ <strong id="volLabel" style="margin-left:8px;">85%</strong></span>
            <span>100%</span>
          </div>
          <input type="range" id="volSlider" min="0" max="100" step="1" value="85"
                 oninput="document.getElementById('volLabel').textContent = this.value + '%'"
                 onchange="saveAudio()" />
          <div class="scale-marks"><span>0%</span><span>50%</span><span>100%</span></div>
        </div>
      </div>
    </section>
  </main>

  <!-- Нижний статус-бар -->
  <footer class="bottombar">
    <div class="bottom-left">
      <span>СИСТЕМА: <span class="status-ok">СТАБИЛЬНА ●</span></span>
      <span>|</span>
      <span>ПОДКЛЮЧЕНИЕ: ЗАЩИЩЕНО 🔒</span>
    </div>
    <div>STARK TECH • SECURE HUD v6.2.1</div>
  </footer>

  <!-- Модальное окно конфигов и плагинов -->
  <div class="drawer" id="drawer" onclick="if(event.target===this) closeDrawer()">
    <div class="drawer-inner">
      <div>
        <div class="section-head">Файлы системы</div>
        <div class="file-list" id="drawerFiles"></div>
      </div>
      <div>
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;">
          <strong id="drawerTitle" style="color:var(--gold-bright);">Выберите файл слева</strong>
          <div style="display:flex; gap:8px;">
            <button class="hud-btn" id="drawerSaveBtn" onclick="saveDrawerFile()" style="display:none;">Сохранить</button>
            <button class="hud-btn" onclick="closeDrawer()">Закрыть</button>
          </div>
        </div>
        <textarea id="drawerEditor"></textarea>
      </div>
    </div>
  </div>

<script>
let activeConfig = null;

function updateClock() {
  const now = new Date();
  const pad = n => String(n).padStart(2, '0');
  document.getElementById('hudTime').textContent = `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
  document.getElementById('hudDate').textContent = `${pad(now.getDate())}.${pad(now.getMonth()+1)}.${now.getFullYear()}`;
}
setInterval(updateClock, 1000);
updateClock();

// Проверяем наличие кастомного изображения костюма ironman.png в папке проекта
fetch('/api/suit-image').then(r => {
  if (r.ok) {
    document.getElementById('suitContainer').innerHTML = '<img src="/api/suit-image" alt="Mark Armor" />';
  }
});

async function loadStatus() {
  const res = await fetch('/api/status');
  const d = await res.json();
  document.getElementById('valVoice').textContent = d.voice;
  document.getElementById('valBrain').textContent = d.brain;
  document.getElementById('valMic').textContent = d.mic_active ? 'активен' : 'выкл';
  document.getElementById('valAuto').textContent = d.autostart ? 'вкл' : 'выкл';

  document.getElementById('speedSlider').value = d.speed_x;
  document.getElementById('speedLabel').textContent = Number(d.speed_x).toFixed(1) + 'x';
  document.getElementById('volSlider').value = d.volume;
  document.getElementById('volLabel').textContent = d.volume + '%';

  const list = document.getElementById('drawerFiles');
  const opts = (d.options || []).map(f => `<div class="file-item" onclick="openOpt('${f}')">⚙ options/${f}</div>`).join('');
  const plgs = (d.plugins || []).map(f => `<div class="file-item" onclick="openPlg('${f}')">🧩 plugins/${f}</div>`).join('');
  list.innerHTML = opts + plgs;
}

async function saveAudio() {
  const speed_x = parseFloat(document.getElementById('speedSlider').value);
  const volume = parseInt(document.getElementById('volSlider').value, 10);
  await fetch('/api/audio-settings', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({speed_x, volume})
  });
}

async function toggleAutostart() {
  const res = await fetch('/api/toggle-state', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({key: 'autostart'})
  });
  const d = await res.json();
  document.getElementById('valAuto').textContent = d.autostart ? 'вкл' : 'выкл';
}

async function renameJarvis() {
  await fetch('/api/rename-jarvis', {method: 'POST'});
  document.getElementById('jarvisReply').textContent = 'Имя активации J.A.R.V.I.S. записано в core.json, сэр.';
}

async function executeCommand(cmd) {
  const replyEl = document.getElementById('jarvisReply');
  replyEl.textContent = `Выполняю: «${cmd}»...`;
  const now = new Date();
  document.getElementById('chatTime').textContent = `${String(now.getHours()).padStart(2,'0')}:${String(now.getMinutes()).padStart(2,'0')}`;

  const res = await fetch('/api/command', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({command: cmd})
  });
  const d = await res.json();
  replyEl.textContent = d.reply;
}

function sendCustomCmd() {
  const inp = document.getElementById('customCmd');
  const cmd = inp.value.trim();
  if (!cmd) return;
  inp.value = '';
  executeCommand(cmd);
}

function openDrawer() { document.getElementById('drawer').style.display = 'flex'; }
function closeDrawer() { document.getElementById('drawer').style.display = 'none'; }

async function openOpt(name) {
  const res = await fetch('/api/options/' + encodeURIComponent(name));
  const d = await res.json();
  activeConfig = name;
  document.getElementById('drawerTitle').textContent = 'options/' + name;
  document.getElementById('drawerEditor').value = JSON.stringify(d.content, null, 4);
  document.getElementById('drawerEditor').readOnly = false;
  document.getElementById('drawerSaveBtn').style.display = 'inline-block';
}

async function openPlg(name) {
  const res = await fetch('/api/plugins/' + encodeURIComponent(name));
  const d = await res.json();
  activeConfig = null;
  document.getElementById('drawerTitle').textContent = 'plugins/' + name;
  document.getElementById('drawerEditor').value = d.code;
  document.getElementById('drawerEditor').readOnly = true;
  document.getElementById('drawerSaveBtn').style.display = 'none';
}

async function saveDrawerFile() {
  if (!activeConfig) return;
  const parsed = JSON.parse(document.getElementById('drawerEditor').value);
  await fetch('/api/options/' + encodeURIComponent(activeConfig), {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({content: parsed})
  });
  loadStatus();
  alert('Сохранено!');
}

loadStatus();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8080)