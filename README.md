<p align="center">
  <img src="docs/assets/banner.svg" alt="J.A.R.V.I.S. — Just A Rather Very Intelligent System" width="100%">
</p>

<h1 align="center">J.A.R.V.I.S.</h1>

<p align="center">
  <b>Just A Rather Very Intelligent System</b><br>
  Голосовой ассистент и автономный агент для Windows: управление компьютером,<br>
  кодинг-агент, работа с экраном, камера и жесты, мобильный пульт.
</p>

<p align="center">
  <a href="https://github.com/Ahmadovabdullokh/JARVIS/actions/workflows/tests.yml">
    <img src="https://github.com/Ahmadovabdullokh/JARVIS/actions/workflows/tests.yml/badge.svg?branch=main" alt="CI">
  </a>
  <img src="https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13-3776AB?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white" alt="Windows">
  <img src="https://img.shields.io/badge/version-1.1.0-00c8ff" alt="Version">
  <img src="https://img.shields.io/badge/LLM-DeepSeek%20%7C%20Ollama-4B32C3" alt="LLM">
</p>

<p align="center">
  <a href="#возможности">Возможности</a> ·
  <a href="#интерфейс">Интерфейс</a> ·
  <a href="#архитектура">Архитектура</a> ·
  <a href="#быстрый-старт">Быстрый старт</a> ·
  <a href="#использование">Использование</a> ·
  <a href="#разработка">Разработка</a> ·
  <a href="#документация">Документация</a>
</p>

---

**JARVIS** — персональный ассистент для Windows, который понимает голос и текст, управляет компьютером, пишет и проверяет код, читает экран и страницы, работает с камерой и жестами, а также доступен с телефона.

Проект рассчитан на обычный ноутбук **без дискретной видеокарты**. Тяжёлые модели работают в облаке (DeepSeek, Groq) или локально через Ollama; на ПК остаются микрофон, HUD, автоматизация и лёгкая обработка кадров.

> **Статус:** активная разработка, версия `1.1.0`. Windows 10/11, Python 3.11–3.13. CI прогоняет тесты на всех трёх версиях Python.

## Возможности

| Направление | Что умеет JARVIS |
| --- | --- |
| 🎙 **Голос** | Распознавание речи через Groq Whisper или локальный `faster-whisper`, озвучка Edge TTS, прерывание речи голосом, офлайн-fallback `pyttsx3`. |
| 🖥 **Управление ПК** | **448 инструментов в 22 категориях**: файлы, процессы, окна, приложения, ввод, экран, сеть, Office, безопасность, железо, автоматизация. |
| 🤖 **Кодинг-агент** | Автономный DeepSeek-агент: план, чтение проекта, правки файлов, git, запуск тестов и проверок. Режимы «Просто чат», «Простые задачи», «Код». |
| 🧠 **Память и знания** | Факты и профиль пользователя, история сессий в SQLite FTS5, RAG по локальным документам, умный контекст. |
| 🪟 **Мини-ассистент** | Плавающая кнопка поверх окон: объяснить экран, прочитать страницу, кратко пересказать, перевести. OCR + vision + UIA + Playwright. |
| 📷 **Камера и жесты** | MediaPipe HandLandmarker, 31 жест, управление курсором и окнами, профиль `marvel`, камера телефона и IP Webcam. |
| 📱 **Мобильный доступ** | Нативное Android-приложение (чат, голос, задачи, журнал), PWA-режим, QR-подключение, Cloudflare-туннель и автопереключение адреса. |
| 🛡 **Безопасность** | Режимы автономности `safe` / `balanced` / `full`, подтверждение опасных действий, allow/confirm/deny, аудит, маскирование секретов, локальные-only RPC. |

<details>
<summary><b>Полный список возможностей</b></summary>

- Чтение, создание, поиск, архивирование, шифрование и сравнение файлов.
- Word, Excel, PowerPoint и PDF без тяжёлого научного стека.
- Процессы, службы, автозагрузка, реестр, события, планировщик, питание, яркость, звук, принтеры, USB, Wi-Fi, Bluetooth, firewall и Defender.
- Снимки экрана, OCR, запись видео, поиск изображения на экране и клик по найденному тексту.
- Сеть: ping, DNS, порты, HTTP, SSL, speedtest, SSH/SFTP, Wake-on-LAN.
- Браузер: Playwright, скачивание и разбор страниц, 43 алиаса сайтов.
- Почта, Telegram, Discord, Slack и системные уведомления.
- Заметки, задачи, напоминания, таймеры, сценарии и календарь ICS.
- Погода, новости, курсы, время в городах, Википедия и веб-поиск.
- Камера, COM-порты и оборудование.
- Отмена последних изменений файлов (`undo_last`, `undo_list`).
- Самодиагностика (`doctor_check`) и трассировка запросов (`trace_tail`).
- Плагины без правки ядра: манифест, права, хуки, горячая перезагрузка.

</details>

## Интерфейс

<p align="center">
  <img src="docs/assets/hud-panel.webp" alt="HUD JARVIS: арк-реактор и навигация" width="300">
</p>

Основной интерфейс — нативный **WebView2 HUD** на `pywebview`: frameless-окно, арк-реактор на Canvas, телеметрия, чат со стримингом ответов и разделы **ЧАТ · АГЕНТ · ЗАДАЧИ · КОМАНДЫ · ЖУРНАЛ · КАМЕРА · НАСТРОЙКИ**. Поиск команд — `Ctrl+K`, трей-иконка, быстрые действия.

Старый Tkinter HUD сохранён как fallback и запускается через `scripts\start.ps1 -Tk`.

## Архитектура

```mermaid
flowchart LR
    U["Голос · текст · телефон"] --> HUD["WebView2 HUD / PWA"]
    HUD --> BR["UiBridge · RPC"]
    BR --> AG["PCAgent + Safety"]
    AG --> TL["448 инструментов"]
    AG --> LLM["DeepSeek / Ollama"]
    BR --> STT["Groq Whisper / faster-whisper"]
    BR --> TTS["Edge TTS / pyttsx3"]
    AG --> DB[("SQLite: сессии, память, RAG")]
    APK["Android APK"] --> RS["RemoteServer + Cloudflare"]
    RS --> BR
```

| Слой | Модули | Назначение |
| --- | --- | --- |
| Запуск | `launcher_web.py`, `launcher.py` | HUD, backend, tray, автопереключение на Tkinter |
| Ядро | `app/main.py`, `app/pc_agent.py` | командный цикл, LLM, агент, планирование |
| Инструменты | `app/tools/` | 448 операций в 22 категориях |
| Безопасность | `app/safety.py`, `app/undo.py` | политики, подтверждения, аудит, откат |
| Экран | `app/screen_assistant.py`, `app/page_reader.py`, `app/screen_capture.py` | мини-ассистент, OCR, UIA, захват |
| Камера | `app/camera_service.py`, `app/gestures.py` | MediaPipe, жесты, камера телефона |
| Связь | `app/ui_bridge.py`, `app/remote_server.py` | RPC для HUD, телефона и PWA |
| Данные | `app/sessions.py`, `app/memory.py`, `app/rag.py` | SQLite FTS5, память, RAG |
| Мобильный | `android/` | Kotlin, CameraX, ZXing, foreground-сервис |

**Стек:** Python 3.11–3.13 · pywebview + WebView2 · pythonnet · DeepSeek / Ollama · Groq Whisper · Edge TTS · MediaPipe · OpenCV · SQLite FTS5 · PyInstaller + Inno Setup · Kotlin + CameraX.

## Быстрый старт

**Требования:** Windows 10/11 x64, Python 3.11–3.13, интернет для облачных моделей, ~2 ГБ на диске (опционально больше для Playwright и моделей).

```powershell
git clone https://github.com/Ahmadovabdullokh/JARVIS.git
cd JARVIS
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

Скрипт создаёт `.venv`, ставит зависимости, копирует `config.example.json` в `config.json`, скачивает модель MediaPipe и запускает диагностику.

Создайте `.env` в корне проекта:

```text
DEEPSEEK_API_KEY=ваш_ключ_deepseek
GROQ_API_KEY=ваш_ключ_groq
```

- `DEEPSEEK_API_KEY` — чат, агент и режим кода.
- `GROQ_API_KEY` — распознавание речи и анализ экрана. Без него можно использовать локальную STT-модель.
- `config/config.json` и `.env` не попадают в git. Шаблон настроек — [`config/config.example.json`](config/config.example.json).

Запуск:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1
```

Проверка окружения:

```powershell
.\.venv\Scripts\python.exe -m app.doctor
```

<details>
<summary><b>Опциональные компоненты</b></summary>

```powershell
# OCR через Tesseract
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -WithOCR

# Браузерная автоматизация Playwright + Chromium (~300–400 МБ)
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -WithPlaywright

# Офлайн-речь
.\.venv\Scripts\python.exe -m pip install -r requirements-optional.txt
```

</details>

## Использование

Обращение «Джарвис» по умолчанию **не обязательно** — команду можно говорить сразу. Если включить `require_wake_word: true`, ассистент будет ждать обращение и отвечать «Слушаю, сэр».

Примеры команд:

- «Открой Telegram».
- «Открой YouTube».
- «Статус систем».
- «Заряд батареи».
- «Запомни, что я предпочитаю тёмную тему».
- «Что ты помнишь».
- «Найди на экране Telegram и напиши сообщение…».
- «Объясни, что на экране».
- «Прочитай страницу и кратко перескажи».

### Режимы чата

| Режим | Для чего |
| --- | --- |
| **Просто чат** | Беседа без действий на ПК. |
| **Простые задачи** | Обычный агент с инструментами и подтверждениями. |
| **Код** | Автономный DeepSeek-агент: читает проект, правит файлы, запускает тесты и проверки. |

Режим применяется к тексту и голосу и сохраняется в `chat_mode`.

### Горячие клавиши

| Клавиши | Действие |
| --- | --- |
| `Ctrl+K` | Поиск команд |
| `Ctrl+Alt+J` | Аварийная остановка инструментов и фоновых задач |
| `Ctrl+Alt+S` | Показать/скрыть мини-ассистента |
| `Ctrl+Alt+E` | Объяснить экран |
| `Ctrl+Alt+T` | Перевести экран |
| `Ctrl+Alt+P` | Прочитать страницу |

## Мини-ассистент экрана

Компактный помощник поверх всех окон: плавающая кнопка 64×64, панель 420×620, `Esc` сворачивает обратно.

- **Экран:** снимок активного окна или всего экрана; последнее внешнее окно запоминается, панель не снимает саму себя.
- **Страница:** браузер, URL и текст через UIA → буфер обмена → requests/BeautifulSoup → Playwright.
- **Действия:** объяснить экран, спросить экран, прочитать страницу, кратко, перевести экран/страницу, спросить страницу.
- **Движки:** Groq Vision и Tesseract (если установлен); без OCR работает vision-fallback.
- **Приватность:** скриншоты и результаты по умолчанию не сохраняются на диск; `mini_*` RPC доступны только локально, телефон получает `403`.

Настройки — секция `screen_assistant` в `config.json`: язык, OCR, прозрачность, автоскрытие в fullscreen, `page.*`, `privacy.*`.

## Камера и жесты

Обработка идёт локально через **MediaPipe HandLandmarker**, кадры никуда не отправляются без явного запроса.

- Профиль `marvel`: указательный палец ведёт курсор, щипок захватывает окно, свайпы привязывают окно к краю, зум меняет размер, повороты переключают виртуальные столы.
- 31 жест: статические, динамические (свайпы, круги, push/pull) и двумя руками (рамка, зум, поворот, хлопок).
- Источники камеры: ПК, камера телефона в приложении JARVIS, IP Webcam.
- На слабом железе автоматически включается low-профиль; ручной выбор — `performance.tier`.

<details>
<summary><b>Установка MediaPipe и профили жестов</b></summary>

```powershell
.\.venv\Scripts\python.exe -m pip install --no-deps "mediapipe==1.2.3"
.\.venv\Scripts\python.exe -m pip install "absl-py~=2.3" "flatbuffers~=25.9"
```

`scripts\install.ps1` ставит MediaPipe и скачивает `models/hand_landmarker.task` автоматически. Если модели нет, скачайте `hand_landmarker.task` (float16, версия 1) с `storage.googleapis.com/mediapipe-models` в `models/`.

| Профиль | Основные действия |
| --- | --- |
| `marvel` | Курсор, захват/перетаскивание окон, свайпы, зум, столы, медиа, микрофон, скриншоты |
| `media` | Микрофон, стоп речи, скриншот, громкость, треки, play/pause |
| `jarvis` | Режимы chat/tasks/code, микрофон, стоп, скриншот |
| `windows` | Назад/вперёд в браузере, Alt+Tab, Ctrl+Tab |
| `presentation` | Слайды, чёрный экран, указатель, старт/стоп |
| `pointer` | Курсор, щипок/двойной щипок, drag, скролл |

</details>

## Мобильный доступ

Android-приложение в `android/` — нативный пульт (чат, голосовой ввод, задачи, журнал), а не WebView-ссылка. Подключение — по QR из «Настройки → Показать QR для телефона» или вручную по адресу и токену.

- ПК поднимает `RemoteServer` и Cloudflare-туннель; телефон работает из любой сети.
- Quick tunnel выдаёт новый адрес при каждом запуске, поэтому актуальный URL публикуется в зашифрованный ntfy-топик (rendezvous) и подхватывается автоматически.
- Если туннель недоступен, приложение переключается на LAN-адрес.
- PWA-режим: `ui/manifest.webmanifest` + `ui/sw.js` позволяют добавить HUD на главный экран браузера.

<details>
<summary><b>Подробности remote-доступа</b></summary>

- `app/remote_server.py` отдаёт статику `ui/` и RPC `POST /rpc`.
- Токен хранится в `config.json` → `remote.token` или `JARVIS_REMOTE_TOKEN`; клиент обменивает его на HttpOnly-cookie через `POST /login`.
- После 10 неудачных попыток авторизации IP блокируется на 2 минуты.
- По умолчанию удалённый доступ read-only; полный набор включается `remote.read_only: false` или `remote.allowed_methods`.
- Только локально: `get_pairing`, `save_settings`, `open_path`, `reload_plugins` и все `mini_*` методы.
- `GET /health` — healthcheck, `POST /stt` — распознавание аудио с телефона.
- Туннель: `tools/cloudflared.exe`, протокол `http2`/`quic`, named tunnel с постоянным адресом.

</details>

## Безопасность

- Режимы автономности: `safe` (подтверждать всё), `balanced` (опасное), `full` (без подтверждений).
- `tool_policies` на инструмент или категорию: `allow`, `confirm`, `deny`; `session_allow` / `session_deny` до перезапуска.
- `taint_tracking` помечает результаты браузера, почты, OCR, веб-поиска и RAG как недоверенные.
- Все вызовы инструментов пишутся в `data/audit.log` (JSONL), секреты маскируются, файл ротируется.
- `safety.dry_run = true` показывает, что было бы выполнено, без запуска.
- У каждого инструмента есть таймаут; аварийная остановка — `Ctrl+Alt+J`.
- Ключи и пароли не храните в `config/config.json` и не коммитьте `.env`.

## Конфигурация

Все настройки — в `config/config.json` (создаётся из [`config/config.example.json`](config/config.example.json)). Файл не коммитится.

| Секция | За что отвечает |
| --- | --- |
| `llm` | Провайдер, модель, ключ, таймауты, retry/fallback, Ollama |
| `stt` / `tts` | Распознавание и синтез речи, голос, устройства вывода |
| `agent` / `safety` | Автономность, таймауты, политики, подтверждения, аудит |
| `tools` | Категории, отключённые инструменты, лимиты схем |
| `code` | Проект, backend, лимиты шагов, autopilot, git-write |
| `remote` | Хост, токен, read-only, allowed_methods, туннель, rendezvous |
| `camera` / `gestures` | Источник камеры, качество, MediaPipe, профили жестов |
| `screen_assistant` | Мини-ассистент, OCR, страницы, приватность |
| `persona` / `memory` | Характер, обращение, размер памяти |
| `performance` | Профиль low/standard/high, автопрофиль |
| `plugins` / `profiles` | Плагины, права, профили настроек |

Пример безопасного режима:

```json
"agent": {
  "autonomy": "balanced",
  "tool_timeout_seconds": 120,
  "max_tools_per_request": 80
},
"safety": {
  "autonomy": "balanced",
  "confirm_destructive": true,
  "taint_tracking": true
}
```

## Разработка

```powershell
# Тесты
.\.venv\Scripts\python.exe -m pytest tests -v

# Покрытие
.\.venv\Scripts\python.exe -m pytest tests --cov=app --cov-report=term-missing

# Линт и типы
.\.venv\Scripts\python.exe -m ruff check app tests launcher.py launcher_web.py launcher_remote.py scripts
.\.venv\Scripts\python.exe -m mypy app

# Производительность
.\.venv\Scripts\python.exe scripts\perf_check.py --compare

# Хуки
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
pre-commit install
```

**CI** (`.github/workflows/tests.yml`) запускает compileall, ruff, mypy, тесты с покрытием (порог 50%) и `pip-audit` на Python 3.11/3.12/3.13. Job `build` с бюджетом размера `dist` запускается вручную или на тег.

**Сборка EXE:**

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build.ps1
# установщик (нужен Inno Setup 6)
powershell -ExecutionPolicy Bypass -File scripts\build.ps1 -Installer
```

<details>
<summary><b>Плагины</b></summary>

```python
from app.plugins import JarvisPlugin

MANIFEST = {
    "name": "my_plugin",
    "version": "1.0.0",
    "permissions": ["network"],
    "api": 1,
}

class MyPlugin(JarvisPlugin):
    manifest_data = MANIFEST

    def register(self, registry):
        registry.tool(
            "my_tool",
            "Что делает инструмент.",
            {"type": "object", "properties": {}, "required": []},
            category="general",
        )(lambda: "готово")

PLUGIN = MyPlugin()
```

Плагины лежат в `plugins/` и загружаются автоматически. Манифест содержит `name`, `version`, `permissions`, `api`; доступны хуки `on_start`, `on_stop`, `on_message`, `on_tool_call`. Пример — `plugins/example_tools.py`.

</details>

<details>
<summary><b>Структура проекта</b></summary>

```text
app/              # ядро: агент, LLM, инструменты, safety, память
app/tools/        # 448 инструментов в 22 категориях
ui/               # WebView2 HUD (HTML/CSS/JS), PWA
android/          # нативное Android-приложение
config/           # config.example.json
docs/             # планы, релиз-ноты, ассеты
scripts/          # install / start / build / doctor
tests/            # pytest, 500+ тестов
plugins/          # пользовательские плагины
launcher_web.py   # HUD + backend
launcher.py       # Tkinter fallback
```

</details>

## Документация

- [Шаблон конфигурации](config/config.example.json)
- [Релиз-ноты 1.1.0](docs/RELEASE_NOTES_1.1.0.md)
- [План мини-ассистента экрана](docs/SCREEN_ASSISTANT_PLAN.md)
- [План улучшений](docs/IMPROVEMENT_PLAN.md)
- [Правила и заметки для разработки](AGENTS.md)
- [CI workflow](.github/workflows/tests.yml)

## Известные ограничения

- Проект ориентирован на **Windows 10/11**; macOS и Linux не поддерживаются.
- Для чата и кодинг-агента нужен ключ DeepSeek (или совместимый локальный эндпоинт).
- OCR через Tesseract и MediaPipe ставятся отдельно; без них доступны vision-fallback и остальные функции.
- WebView2 HUD требует WebView2 Runtime (в Windows 11 уже установлен).

---

<p align="center">
  <sub>Сделано с вниманием к деталям · <a href="https://github.com/Ahmadovabdullokh">Ahmadov Abdullokh</a> · 2026</sub>
</p>
