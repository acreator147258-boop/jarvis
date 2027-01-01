import threading
import time
import urllib.request
import uvicorn
import webview

from jarvis_admin import app

HOST = "127.0.0.1"
PORT = 8080
URL = f"http://{HOST}:{PORT}"


def run_server():
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


def wait_for_server(timeout: float = 10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{URL}/api/status", timeout=1):
                return True
        except Exception:
            time.sleep(0.15)
    return False


if __name__ == "__main__":
    # Запускаем FastAPI-сервер в фоновом потоке
    server_thread = threading.Thread(target=run_server, daemon=True)
    server_thread.start()

    wait_for_server()

    # Открываем отдельное нативное окно приложения J.A.R.V.I.S.
    webview.create_window(
        title="J.A.R.V.I.S. // STARK INDUSTRIES HUD",
        url=URL,
        width=1360,
        height=860,
        min_size=(960, 640),
        background_color="#020813",
    )
    webview.start()