<p align="center">
  <img src="docs/assets/banner.svg" alt="J.A.R.V.I.S. 2.0 — New Model Release" width="100%">
</p>

<h1 align="center">J.A.R.V.I.S. 2.0</h1>

<p align="center">
  <b>NEW MODEL RELEASE · Персонажи · Живые звонки · Tailscale</b><br>
  Голосовой ассистент и автономный агент для Windows: управление компьютером,<br>
  кодинг-агент, работа с экраном, камера и жесты, живые звонки и мобильный пульт.
</p>

<p align="center">
  <a href="https://github.com/Ahmadovabdullokh/JARVIS/actions/workflows/tests.yml">
    <img src="https://github.com/Ahmadovabdullokh/JARVIS/actions/workflows/tests.yml/badge.svg?branch=main" alt="CI">
  </a>
  <img src="https://img.shields.io/badge/release-2.0.0-ff4fd8?logo=rocket&logoColor=white" alt="Release">
  <img src="https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13-3776AB?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?logo=windows&logoColor=white" alt="Windows">
  <img src="https://img.shields.io/badge/Android-2.8%20(versionCode%2010)-3DDC84?logo=android&logoColor=white" alt="Android">
  <img src="https://img.shields.io/badge/LLM-OpenCode%20Go%20%7C%20DeepSeek%20%7C%20Ollama-4B32C3" alt="LLM">
</p>

<p align="center">
  <a href="#-что-нового-в-20">Что нового</a> ·
  <a href="#персонажи-и-характеры">Персонажи</a> ·
  <a href="#живые-звонки">Звонки</a> ·
  <a href="#возможности">Возможности</a> ·
  <a href="#архитектура">Архитектура</a> ·
  <a href="#быстрый-старт">Быстрый старт</a> ·
  <a href="#мобильный-доступ-и-tailscale">Tailscale</a> ·
  <a href="#разработка">Разработка</a>
</p>

---

> ## 🚀 JARVIS 2.0 — новая модель уже здесь
>
> Большое обновление ассистента: **три персонажа с характерами и голосами**,
> **живые двусторонние звонки** между телефоном и ПК, **прямая связь через
> Tailscale** и обновлённое **Android-приложение 2.8**.
>
> Подробности — в [релиз-нотах 2.0.0](docs/RELEASE_NOTES_2.0.0.md).

## ✨ Что нового в 2.0

| Обновление | Что это значит |
| --- | --- |
| 🎭 **Персонажи с характером** | **JARVIS** — спокойный дворецкий-ИИ с сухой иронией. **Сакура** — тёплая, живая и озорная аниме-помощница. **Кира** — гордая, практичная и заботливая напарница-тсундере. У каждого свой промпт, речевые привычки, примеры интонации, локальные ответы, голос Edge TTS, палитра HUD, реактор, частицы, подписи и мини-окно. |
| 🔄 **Смена на лету** | Переключение персонажа меняет голос, системный промпт, интерфейс и звонки **без перезапуска**. Исправлена самоидентификация: при старте, в звонке, в системном промпте и в локальных командах используется имя выбранного персонажа, а не JARVIS. |
| 📞 **Живые звонки 2.0** | Звонок с телефона на JARVIS кнопкой 📞 и звонок с ПК на телефон — после ответа это **настоящий голосовой диалог**: персонаж слушает, отвечает и помнит контекст. Можно обсуждать план действий и задавать уточняющие вопросы. |
| 🔊 **Голос персонажа в звонке** | Ответы озвучиваются Edge TTS одним и тем же голосом персонажа: сервер делает до 3 попыток основным голосом, а телефон скачивает mp3 из `GET /call/tts/...` и играет локально. На телефоне основной путь распознавания — системный `SpeechRecognizer` (`ru-RU`) без системных писков микрофона, резервный — `AudioRecord` + VAD → WAV → STT на ПК. |
| 🌐 **Tailscale из коробки** | Удалённый сервер автоматически стартует вместе с JARVIS (`remote.auto_start = true`) и доступен телефону по стабильному адресу `http://100.x.x.x:8765/` без Cloudflare-туннеля. |
| 📱 **Android 2.8** | Экран звонка с живым разговором, кнопка 📞 и пункт «Позвонить \<персонаж\>», брендинг активного персонажа, long-poll звонков в foreground-сервисе. В 2.8 — одинаковый голос во всех репликах звонка и отключены звуки включения/выключения микрофона. |
| 🛡 **Память и ядро** | Безопасная очистка памяти с предпросмотром, резервной копией и удалением по запросу/индексам/профилю; обновлённые инструменты памяти и конфигурация TTS. |

## Профили пользователей и первый запуск

- При первом запуске открывается экран настройки под пользователя: как к
  вам обращаться, имя, пол (мужской / женский / не указывать), пожелания
  к общению, стиль ответов и API-ключи **DeepSeek**, **Groq** и **OpenCode**.
- Профилей может быть несколько: активный переключается в
  **Настройки → Профиль пользователя**, там же можно создать новый профиль,
  удалить старый или заново открыть мастер настройки.
- Агенты учитывают пол и пожелания пользователя: у каждого персонажа своё
  авто-обращение — JARVIS говорит «сэр» / «госпожа», Сакура — «сэмпай»,
  Кира — «командир»; можно задать и своё обращение, которое перекрывает
  авто. В системный промпт чата, задач, кода и телефонных звонков
  добавляются имя, род, пожелания и выбранный стиль общения.
- API-ключи профиля хранятся локально в `config/config.json` (в интерфейсе
  и на телефоне показываются только маска и признак «сохранён»),
  применяются без перезапуска JARVIS и имеют приоритет над `.env`.

## Озвучка (TTS)

JARVIS озвучивает ответы **бесплатно** через **Edge TTS** — нейросетевые
голоса Microsoft (пакет `edge-tts`). Платные TTS-сервисы не используются.
LLM (Beam Contributor, DeepSeek и др.) генерирует только текст, а голос
синтезирует Edge TTS; при сбое сети срабатывает офлайн-фолбэк `pyttsx3`.

| Персонаж | Голос Edge TTS | Pitch | Rate |
| --- | --- | --- | --- |
| **JARVIS** | `en-US-BrianMultilingualNeural` | `-12Hz` | 175 |
| **Сакура** | `en-US-AvaMultilingualNeural` | `+25Hz` | 185 |
| **Кира** | `en-US-EmmaMultilingualNeural` | `+10Hz` | 180 |

- Мультиязычные голоса (`MultilingualNeural`) читают русский текст; родные
  голоса Edge `ru-RU-SvetlanaNeural` и `ru-RU-DmitryNeural` сейчас отдают
  `NoAudioReceived` и отключены в `BLOCKED_VOICES`.
- Голос и манера речи настраиваются в секции `tts` файла
  `config/config.json` (или полями `tts_voice`, `tts_voices`, `tts_pitch`,
  `tts_rate`): `voice` — основной голос, `voices` — запасные (перебираются
  по порядку), `pitch` — сдвиг тона (`+10Hz`, `-12Hz`), `rate` — скорость
  (175 — обычная, значение переводится в проценты), `gender` — `male` или
  `female`, `output_device` — устройство вывода, `fallback_voices` —
  дополнительные запасные голоса.
- Смена персонажа в HUD применяет его голос на лету; при желании можно
  вручную прописать в `tts` любой из доступных голосов Edge (список:
  `edge-tts --list-voices`), например более спокойный Ava `+10Hz` для Сакуры.

## Шахматный агент и управление экраном

JARVIS умеет играть в шахматы **за вас, смотря на экран**: сам находит окно
с партией в браузере, распознаёт позицию по снимку доски, выбирает ходы
движком **Stockfish** и выполняет их мышью (клик-клик или перетаскивание),
а затем в фоне ждёт ход соперника и продолжает партию.

Примеры фраз:

- «Сыграй в шахматы за меня» / «Играй за меня в шахматы».
- «Сделай ход» — один ход (если сейчас ход соперника, JARVIS подождёт его).
- «Статус шахмат» — идёт ли игра, последние ходы.
- «Стоп шахматы» — остановить фоновую партию.

Инструменты: `chess_start`, `chess_move`, `chess_stop`, `chess_status`.
Дополнительно агенту доступны `analyze_screen` (Groq Vision), `screen_capture`,
`mouse_move`, `mouse_click`, `mouse_drag`, `mouse_scroll`, `keyboard_press`,
`keyboard_hotkey`, `keyboard_type`, `text_type`, `automation_wait`.

Явные фразы про шахматы («сыграй за меня в шахматы», «сделай ход»,
«стоп шахматы», «статус шахмат» и т.п.) обрабатываются напрямую в
`main.process_command` до LLM (`chess_bot.detect_command` / `handle_command`),
поэтому агент гарантированно запускается и делает ходы, а не просто
отвечает текстом. LLM-инструменты остаются для свободных формулировок.

Как это работает:

- **Окно и доска.** Снимок окна берётся через `PrintWindow`
  (`app/screen_capture.py`), поэтому окно игры может быть перекрыто другими
  окнами. Доска ищется по контрастным клеткам (зелёно-светлая тема, как на
  ArslanovChess, Lichess и большинстве тем Chess.com). Окно выбирается по
  заголовку с «шахмат»/«chess»/«lichess»/«chess.com» или параметру
  `window_title`.
- **Распознавание позиции.** Фигуры сравниваются с шаблонами по силуэту и
  яркости (`app/chess_bot.py`), шаблоны строятся один раз по начальной
  позиции и сохраняются в `data/chess/templates.npz`. При первой калибровке,
  для определения ориентации доски (белые/чёрные снизу) и очереди хода
  используется Groq Vision (`GROQ_API_KEY`); он же — резерв, если шаблон не
  совпал. Координатные метки (цифры/буквы) на доске не мешают.
- **Выбор хода.** Локальный Stockfish (ищется в `data/engines`,
  `tools`, PATH или `chess.engine_path`); если движка нет — ход просит
  активная LLM. Установка движка:
  `powershell -ExecutionPolicy Bypass -File scripts\install_stockfish.ps1`.
- **Ход мышью.** Перед кликом окно игры выводится на передний план; JARVIS
  кликает по исходной и целевой клеткам (запасной вариант — перетаскивание),
  затем проверяет, что позиция изменилась ожидаемым образом. Если бот успел
  ответить мгновенно, ответ распознаётся и учитывается. После каждого хода
  в чат HUD приходит короткое уведомление; о завершении партии JARVIS
  сообщает голосом.

Настройки — секция `chess` в `config/config.json`:

```json
"chess": {
  "engine_path": "",
  "move_time": 1.0,
  "skill_level": 20,
  "opponent_timeout": 180
}
```

`move_time` — секунд на ход, `skill_level` — сила Stockfish 0..20,
`opponent_timeout` — сколько ждать ход соперника.

Ограничения: доска должна быть видна целиком в окне игры (не свёрнута);
поддерживается зелёно-светлая тема доски; для первой калибровки нужна
позиция, где есть все типы фигур (проще всего — новая партия с начальной
позиции) и `GROQ_API_KEY` для определения позиции/очереди хода. Во время
клика не двигайте мышью вручную.

## Персонажи и характеры

| Персонаж | Характер | Обращение | Голос |
| --- | --- | --- | --- |
| **JARVIS** | Сдержанный, вежливый, собранный дворецкий-ИИ с лёгкой сухой иронией и скрытой заботой | «сэр» / «госпожа», на «Вы» | `en-US-BrianMultilingualNeural` |
| **Сакура** | Тёплая, энергичная, любопытная и немного озорная аниме-помощница; поддерживает и радуется успехам | «сэмпай», на «ты» | `en-US-AvaMultilingualNeural` |
| **Кира** | Прямая, гордая, практичная тсундере; ворчит, но всегда надёжно поможет и позаботится | «командир», на «ты» | `en-US-EmmaMultilingualNeural` |

- У персонажей есть `traits`, `self_intro`, приветствие и прощание для звонка,
  отдельные локальные ответы («кто ты», «привет», «спасибо», работа с памятью)
  и запрет называть себя чужим именем.
- Системный промпт персонажа содержит характер, речевые привычки и примеры
  интонации; правила безопасности общие для всех.
- Интерфейс: `ui/css/themes.css` задаёт темы и палитры, `ui/js/theme.js` применяет
  брендинг и тексты, `ui/js/reactor.js` перекрашивает реактор; Android берёт
  имя и бренд из `bootstrap.character`.
- Смена персонажа: кнопка в HUD или RPC `set_character` (только локально).

## Живые звонки

### С телефона на JARVIS

1. Откройте Android-приложение JARVIS.
2. Нажмите **📞** в верхней панели или выберите в меню **«Позвонить \<персонаж\>»**.
3. Персонаж ответит своим голосом и начнёт слушать — просто говорите.
4. Обсуждайте план действий, задавайте вопросы, уточняйте детали.
5. Завершите звонок кнопкой **«Завершить»**.

### С ПК на телефон

- Фраза «Позвони мне», «Звони мне» или инструмент `call_me` создаёт входящий
  звонок на телефоне и в HUD.
- После ответа на телефоне проигрывается начальное сообщение, затем
  начинается живой разговор: телефон слушает и отвечает.
- Звонки-уведомления срабатывают при завершении фоновых задач, ошибках,
  заданиях планировщика и по запросу «позвони, когда закончишь».

### Как это устроено

- `app/call_service.py` — состояния звонка (`ringing → answered → ended /
  declined / missed`), long-poll `/call/events`, ACK `/call/ack`, отдельная
  история `VoiceCallSession` на звонок.
- `POST /call/outgoing` — исходящий звонок с телефона (сразу `answered`,
  направление `to_pc`, на ПК `desktop=false`).
- `POST /call/turn` — реплика в звонке: JSON-текст с телефона или WAV-аудио
  для STT на ПК; ответ LLM ограничен коротким форматом разговора и
  возвращает `transcript`, `reply` и `stream_url`.
- `GET /call/tts/<id>.mp3` — Edge TTS chunked-поток голосом активного
  персонажа.
- Во время звонка микрофон ПК автоматически отключается, чтобы ПК не
  отвечал параллельно с телефоном; после завершения звонка возвращается
  прежнее состояние микрофона.
- `app/tools/call_tools.py` — инструменты `call_me`, `call_when_done`,
  `call_later`; явные фразы обрабатываются напрямую в `main.process_command`
  до LLM в любом режиме чата.
- Android: `CallController`, `IncomingCallActivity`, `RemoteService`;
  `AudioRecord` fallback использует VAD по громкости и WAV 16 кГц.

## Возможности

| Направление | Что умеет JARVIS |
| --- | --- |
| 🎙 **Голос** | Распознавание речи через Groq Whisper или локальный `faster-whisper`, бесплатная озвучка Edge TTS (без платных TTS), прерывание речи голосом, офлайн-fallback `pyttsx3`. |
| 🖥 **Управление ПК** | **448 инструментов в 22 категориях**: файлы, процессы, окна, приложения, ввод, экран, сеть, Office, безопасность, железо, автоматизация. |
| 🤖 **Кодинг-агент** | Автономный LLM-агент (OpenCode Go / DeepSeek): план, чтение проекта, правки файлов, git, запуск тестов и проверок. Режимы «Просто чат», «Простые задачи», «Код». |
| ♟ **Шахматы и экран** | JARVIS играет в шахматы за вас, смотря на окно игры: распознаёт доску и фигуры, считает ходы Stockfish и кликает мышью. Доступны инструменты экрана, мыши и клавиатуры (`analyze_screen`, `mouse_*`, `keyboard_*`). |
| 🧠 **Память и знания** | Факты и профиль пользователя, безопасная очистка с предпросмотром и бэкапом, история сессий в SQLite FTS5, RAG по локальным документам, умный контекст. |
| 🪟 **Мини-ассистент** | Плавающая кнопка поверх окон: объяснить экран, прочитать страницу, кратко пересказать, перевести. OCR + vision + UIA + Playwright. |
| 📞 **Звонки 2.0** | Живые голосовые звонки телефон ↔ ПК, звонки-уведомления, рингтон, экран вызова, ответ/отклонение, озвучка голосом персонажа. |
| 📷 **Камера и жесты** | MediaPipe HandLandmarker, 31 жест, управление курсором и окнами, профиль `marvel`, камера телефона и IP Webcam. |
| 📱 **Мобильный доступ** | Нативное Android-приложение (чат, голос, звонки, задачи, журнал), PWA-режим, QR-подключение, Tailscale и Cloudflare-туннель. |
| 🎭 **Персонажи и темы** | JARVIS, Сакура и Кира: характер, голос, промпт, HUD, реактор, частицы, мини-окно и звонки. |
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

Основной интерфейс — нативный **WebView2 HUD** на `pywebview`: frameless-окно,
арк-реактор на Canvas, телеметрия, чат со стримингом ответов и разделы
**ЧАТ · АГЕНТ · ЗАДАЧИ · КОМАНДЫ · ЖУРНАЛ · КАМЕРА · НАСТРОЙКИ**.
Поиск команд — `Ctrl+K`, трей-иконка, быстрые действия.

- **Темы персонажей:** JARVIS — красно-золотой техно-HUD, Сакура — розово-неоновая
  аниме-тема, Кира — холодная сине-фиолетовая. Меняются палитра, реактор,
  частицы, подписи, брендинг и мини-окно.
- **Мини-ассистент:** `Ctrl+Alt+S` показать/скрыть кнопку, `Ctrl+Alt+E` объяснить
  экран, `Ctrl+Alt+T` перевести, `Ctrl+Alt+P` прочитать страницу.
- **Оверлей звонка:** входящий звонок, рингтон, ответ/отклонение, статус
  разговора и настройки звонков в HUD/PWA.
- Старый Tkinter HUD сохранён как fallback и запускается через `scripts\start.ps1 -Tk`.

## Архитектура

```mermaid
flowchart LR
    U["Голос · текст · телефон"] --> HUD["WebView2 HUD / PWA"]
    HUD --> BR["UiBridge · RPC"]
    BR --> AG["PCAgent + Safety"]
    AG --> TL["448 инструментов"]
    AG --> LLM["OpenCode Go / DeepSeek / Ollama"]
    BR --> CH["Персонажи · темы · TTS"]
    BR --> STT["Groq Whisper / faster-whisper"]
    BR --> CALL["CallService · живые звонки"]
    CALL --> VOICE["LLM + Edge TTS stream"]
    AG --> DB[("SQLite: сессии, память, RAG")]
    APK["Android 2.8"] --> TS["Tailscale / RemoteServer"]
    APK --> CALL
    TS --> BR
```

| Слой | Модули | Назначение |
| --- | --- | --- |
| Запуск | `launcher_web.py`, `launcher.py` | HUD, backend, tray, автопереключение на Tkinter |
| Ядро | `app/main.py`, `app/pc_agent.py` | командный цикл, LLM, агент, планирование |
| Персонажи | `app/characters.py`, `app/persona.py`, `app/tts.py` | характеры, промпты, голоса, темы, звонковые реплики |
| Звонки | `app/call_service.py`, `app/tools/call_tools.py` | звонки-уведомления, живые звонки, история диалога, stream TTS |
| Инструменты | `app/tools/` | 448 операций в 22 категориях |
| Безопасность | `app/safety.py`, `app/undo.py` | политики, подтверждения, аудит, откат |
| Экран | `app/screen_assistant.py`, `app/page_reader.py`, `app/screen_capture.py` | мини-ассистент, OCR, UIA, захват |
| Камера | `app/camera_service.py`, `app/gestures.py` | MediaPipe, жесты, камера телефона |
| Связь | `app/ui_bridge.py`, `app/remote_server.py`, `app/pairing.py` | RPC для HUD, телефона и PWA, Tailscale, QR |
| Данные | `app/sessions.py`, `app/memory.py`, `app/rag.py` | SQLite FTS5, память, RAG |
| Мобильный | `android/` | Java, CameraX, ZXing, foreground-сервис, экран звонка |

**Стек:** Python 3.11–3.13 · pywebview + WebView2 · pythonnet ·
OpenCode Go / DeepSeek / Ollama · Groq Whisper · Edge TTS · MediaPipe ·
OpenCV · SQLite FTS5 · Tailscale · PyInstaller + Inno Setup ·
Android Java + CameraX.

## Быстрый старт

**Требования:** Windows 10/11 x64, Python 3.11–3.13, интернет для облачных
моделей, ~2 ГБ на диске (опционально больше для Playwright и моделей).

```powershell
git clone https://github.com/Ahmadovabdullokh/JARVIS.git
cd JARVIS
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

Скрипт создаёт `.venv`, ставит зависимости, копирует `config.example.json`
в `config.json`, скачивает модель MediaPipe и запускает диагностику.

Создайте `.env` в корне проекта:

```text
DEEPSEEK_API_KEY=ваш_ключ_deepseek
GROQ_API_KEY=ваш_ключ_groq
OPENCODE_API_KEY=ваш_ключ_opencode
```

- `DEEPSEEK_API_KEY` — чат, агент, режим кода и ответы в живых звонках.
- `OPENCODE_API_KEY` — LLM-провайдер OpenCode Go (`llm.provider = "opencode"`,
  ключ из OpenCode Console формата `oc_sk_…`). Модель по умолчанию —
  `beam-contributor` (Beam Contributor); для режима кода можно задать
  отдельную модель через `code.model`, например `iceman-contributor-free`
  (пусто — используется `llm.model`). Это бесплатные модели OpenCode Go,
  для них в **OpenCode Console → Settings → Privacy** должно быть включено
  разрешение **«Allow paid endpoints that train on request data»** (запросы
  к ним используются для обучения модели). Beam Contributor также недоступен
  в ряде стран (включая РФ) — нужен прокси/VPN; JARVIS автоматически
  подхватывает живой системный прокси. Если основная модель недоступна,
  срабатывает резервная (`llm.fallback_base_url`, `llm.fallback_model`,
  например `deepseek-v4.1-flash` на том же эндпоинте OpenCode Go).
- `GROQ_API_KEY` — распознавание речи на ПК и анализ экрана. Без него можно
  использовать локальную STT-модель; звонки с телефона всё равно работают
  через системный `SpeechRecognizer`.
- `config/config.json` и `.env` не попадают в git. Шаблон настроек —
  [`config/config.example.json`](config/config.example.json).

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

Обращение «Джарвис» по умолчанию **не обязательно** — команду можно говорить
сразу. Если включить `require_wake_word: true`, ассистент будет ждать
обращение и отвечать в стиле активного персонажа.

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
- «Позвони мне».
- «Звони мне через 10 минут».
- «Позвони мне, когда закончишь».

### Режимы чата

| Режим | Для чего |
| --- | --- |
| **Просто чат** | Беседа без действий на ПК. |
| **Простые задачи** | Обычный агент с инструментами и подтверждениями. |
| **Код** | Автономный LLM-агент: читает проект, правит файлы, запускает тесты; модель — `code.model` (если задана) или `llm.model`. |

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

Горячие клавиши работают в любой раскладке клавиатуры, включая русскую:
комбинации сравниваются по виртуальным кодам клавиш, а не по символу.

## Мобильный доступ и Tailscale

Android-приложение в `android/` — нативный пульт (чат, голосовой ввод,
звонки, задачи, журнал), а не WebView-ссылка. Подключение — по QR из
«Настройки → Показать QR для телефона» или вручную по адресу и токену.

- **Tailscale (рекомендуемый путь):** ПК и телефон в одном аккаунте Tailscale.
  Сервер слушает `0.0.0.0:8765`, телефон подключается по стабильному адресу
  `http://100.x.x.x:8765/` из любой сети. `remote.auto_start = true`
  поднимает удалённый доступ вместе с JARVIS, `remote.auto_tunnel = false`
  отключает Cloudflare-туннель.
- **Cloudflare-туннель:** резервный вариант (`app/tunnel.py`), quick или named
  tunnel; актуальный URL публикуется в зашифрованный ntfy-топик (rendezvous)
  и подхватывается автоматически.
- **QR-сопряжение:** deep link `jarvis://pair?...` с адресом, токеном и
  Tailscale-приоритетом; токен не уходит в открытом виде в rendezvous.
- **PWA-режим:** `ui/manifest.webmanifest` + `ui/sw.js` позволяют добавить
  HUD на главный экран браузера.

### Android 2.8 (versionCode 10)

```powershell
& "$env:USERPROFILE\gradle-8.9\bin\gradle.bat" -p android assembleDebug
adb install -r android\app\build\outputs\apk\debug\app-debug.apk
```

- Кнопка **📞** и пункт меню «Позвонить \<персонаж\>» — живой звонок на JARVIS.
- Экран входящего/исходящего звонка: ответ/отклонение, таймер, динамик,
  распознавание речи, ответ персонажа, кнопка «Завершить».
- Голос персонажа одинаков во всех репликах звонка: сервер повторяет
  синтез основным голосом до 3 раз, а телефон проигрывает скачанный mp3
  локально (системный TTS — только при окончательной ошибке).
- Системные звуки включения/выключения микрофона при распознавании речи
  приглушаются и возвращаются перед озвучкой ответа.
- Разрешения для звонков: `RECORD_AUDIO`, `POST_NOTIFICATIONS`,
  `USE_FULL_SCREEN_INTENT`; на Android 14+ проверьте полноэкранные
  уведомления, при необходимости отключите оптимизацию батареи.
- На TECNO/Transsion Hibernation может замораживать фоновый long-poll при
  выключенном экране — разрешите приложению автозапуск и работу в фоне
  (закрепите в недавних приложениях), чтобы входящие звонки приходили
  стабильно.

<details>
<summary><b>Подробности remote-доступа</b></summary>

- `app/remote_server.py` отдаёт статику `ui/` и RPC `POST /rpc`.
- Токен хранится в `config.json` → `remote.token` или `JARVIS_REMOTE_TOKEN`;
  клиент обменивает его на HttpOnly-cookie через `POST /login`.
- После 10 неудачных попыток авторизации IP блокируется на 2 минуты.
- По умолчанию удалённый доступ read-only; полный набор включается
  `remote.read_only: false` или `remote.allowed_methods`.
- Только локально: `get_pairing`, `save_settings`, `set_character`,
  `get_call_settings`, `save_call_settings`, `test_call`, `call_answer`,
  `call_decline`, `call_end`, `open_path`, `reload_plugins` и все `mini_*`.
- `GET /health` — healthcheck, `POST /stt` — распознавание аудио с телефона.
- Звонки: `GET /call/events` — long-poll, `POST /call/ack` — ответ/отклонение/
  завершение, `POST /call/outgoing` — звонок с телефона, `POST /call/turn` —
  реплика в живом разговоре, `GET /call/tts/<id>.mp3` — поток озвучки,
  `GET /call/audio/<id>.mp3` — аудио входящего звонка.

</details>

## Безопасность

- Режимы автономности: `safe` (подтверждать всё), `balanced` (опасное),
  `full` (без подтверждений).
- `tool_policies` на инструмент или категорию: `allow`, `confirm`, `deny`;
  `session_allow` / `session_deny` до перезапуска.
- `taint_tracking` помечает результаты браузера, почты, OCR, веб-поиска и RAG
  как недоверенные.
- Все вызовы инструментов пишутся в `data/audit.log` (JSONL), секреты
  маскируются, файл ротируется.
- `safety.dry_run = true` показывает, что было бы выполнено, без запуска.
- У каждого инструмента есть таймаут; аварийная остановка — `Ctrl+Alt+J`.
- Ключи и пароли не храните в `config/config.json` и не коммитьте `.env`.

## Конфигурация

Все настройки — в `config/config.json` (создаётся из
[`config/config.example.json`](config/config.example.json)). Файл не коммитится.

| Секция | За что отвечает |
| --- | --- |
| `llm` | Провайдер (`deepseek` / `groq` / `ollama` / `opencode`), модель, ключ, таймауты, retry/fallback |
| `stt` / `tts` | Распознавание речи и бесплатный Edge TTS: голос, `pitch`/`rate`, запасные голоса, устройство вывода |
| `persona` | Активный персонаж, имя, обращение, характер, язык |
| `calls` | Звонки: аудио, рингтон, вибрация, таймауты, уведомления |
| `remote` | Хост, токен, read-only, allowed_methods, Tailscale, туннель |
| `agent` / `safety` | Автономность, таймауты, политики, подтверждения, аудит |
| `tools` | Категории, отключённые инструменты, лимиты схем |
| `code` | Проект, backend, модель (`code.model`), лимиты шагов, autopilot, git-write |
| `chess` | Шахматный агент: путь к Stockfish, время на ход, сила, таймаут соперника |
| `camera` / `gestures` | Источник камеры, качество, MediaPipe, профили жестов |
| `screen_assistant` | Мини-ассистент, OCR, страницы, приватность |
| `memory` / `performance` | Размер памяти, профиль low/standard/high |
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
# Тесты (720 passed, 76 subtests)
.\.venv\Scripts\python.exe -m pytest tests -q

# Покрытие
.\.venv\Scripts\python.exe -m pytest tests --cov=app --cov-report=term-missing

# Линт
.\.venv\Scripts\python.exe -m ruff check app tests launcher.py launcher_web.py launcher_remote.py scripts

# Производительность
.\.venv\Scripts\python.exe scripts\perf_check.py --compare

# Android APK
& "$env:USERPROFILE\gradle-8.9\bin\gradle.bat" -p android assembleDebug
```

**CI** (`.github/workflows/tests.yml`) запускает compileall, ruff, mypy, тесты
с покрытием и `pip-audit` на Python 3.11/3.12/3.13. Job `build` с бюджетом
размера `dist` запускается вручную или на тег.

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

Плагины лежат в `plugins/` и загружаются автоматически. Манифест содержит
`name`, `version`, `permissions`, `api`; доступны хуки `on_start`, `on_stop`,
`on_message`, `on_tool_call`. Пример — `plugins/example_tools.py`.

</details>

<details>
<summary><b>Структура проекта</b></summary>

```text
app/              # ядро: агент, LLM, инструменты, safety, память, персонажи, звонки
app/tools/        # 448 инструментов в 22 категориях
ui/               # WebView2 HUD (HTML/CSS/JS), темы, звонки, PWA
android/          # нативное Android-приложение (2.8)
config/           # config.example.json
docs/             # планы, релиз-ноты, ассеты
scripts/          # install / start / build / doctor
tests/            # pytest, 720 тестов
plugins/          # пользовательские плагины
launcher_web.py   # HUD + backend
launcher.py       # Tkinter fallback
```

</details>

## Документация

- [🚀 Релиз-ноты 2.0.0](docs/RELEASE_NOTES_2.0.0.md)
- [Релиз-ноты 1.1.0](docs/RELEASE_NOTES_1.1.0.md)
- [Шаблон конфигурации](config/config.example.json)
- [План улучшений](docs/IMPROVEMENT_PLAN.md)
- [Правила и заметки для разработки](AGENTS.md)
- [CI workflow](.github/workflows/tests.yml)

## Известные ограничения

- Проект ориентирован на **Windows 10/11**; macOS и Linux не поддерживаются.
- Для чата и кодинг-агента нужен ключ LLM-провайдера: OpenCode Go
  (`OPENCODE_API_KEY`), DeepSeek (`DEEPSEEK_API_KEY`), Groq или совместимый
  локальный эндпоинт (Ollama). Beam Contributor из OpenCode Go требует
  прокси/VPN в разрешённом регионе и включённого разрешения на обучение в
  настройках приватности OpenCode Console.
- Озвучка использует только бесплатный Edge TTS; родные голоса Edge
  `ru-RU-*` сейчас недоступны, поэтому применяются мультиязычные нейроголоса
  Microsoft (см. раздел «Озвучка (TTS)»).
- Шахматному агенту нужен видимый окном браузер с доской зелёно-светлой
  темы и Stockfish (ставится `scripts\install_stockfish.ps1`); без движка
  ходы предлагает LLM. Первая калибровка использует Groq Vision.
- Если `GROQ_API_KEY` недоступен (403), звонки с телефона продолжают работать
  через системный `SpeechRecognizer`; для голосового ввода на ПК обновите
  ключ Groq или настройте локальную STT-модель.
- На TECNO/Transsion Hibernation может замораживать фоновый long-poll при
  выключенном экране — разрешите автозапуск и работу в фоне.
- OCR через Tesseract и MediaPipe ставятся отдельно; без них доступны
  vision-fallback и остальные функции.
- WebView2 HUD требует WebView2 Runtime (в Windows 11 уже установлен).

---

<p align="center">
  <b>J.A.R.V.I.S. 2.0 — NEW MODEL RELEASE</b><br>
  <sub>Сделано с вниманием к деталям · <a href="https://github.com/Ahmadovabdullokh">Ahmadov Abdullokh</a> · 2026</sub>
</p>
