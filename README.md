# Джарвис — голосовой ассистент Амира

Персональный голосовой ассистент для Windows на основе [Irene Voice Assistant](https://github.com/janvarev/Irene-Voice-Assistant).

- Слово активации: «Джарвис».
- Офлайн-распознавание речи (Vosk / GigaAM), голос через Windows SAPI.
- Команды: запуск программ (`apps.json`), таймеры, плагины (`plugins/`).
- Открытые вопросы отвечает облачный ИИ через OpenRouter (`plugins/` и `options/plugin_brain.json`).
- Админ-панель в стиле Железного человека: `panel/` и `jarvis_admin.py`.

## Запуск

1. Установите Python 3 и создайте окружение: `python -m venv venv`, затем `venv\Scripts\pip install -r requirements.txt`.
2. Скачайте модели распознавания речи в папки `model/` и `models/` (в репозиторий не входят).
3. Положите свой ключ OpenRouter в `options/openrouter_key.txt` (файл не хранится в Git).
4. Запустите `python jarvis_run.py`.

Ключи, модели, `venv`, логи и собранный `.exe` в репозиторий не добавляются.

Сайт проекта: https://jarvis.amircv.workers.dev
