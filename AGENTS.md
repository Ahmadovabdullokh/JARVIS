# JARVIS — заметки для агентов

## Запуск

- Оконный HUD: `scripts\start.ps1` (вызывает `launcher_web.py` через pythonw).
- Автозапуск: `scripts\install_autostart.ps1` создаёт ярлык в папке автозагрузки
  (предпочитает `dist\JARVIS\JARVIS.exe`), `scripts\remove_autostart.ps1` — убирает.
  Планировщик задач с триггером на разблокировку требует прав администратора,
  поэтому вместо него `launcher_web.py` сам следит за десктопом
  (`JarvisBridgeApi._unlock_watch_loop`, Winlogon→Default) и показывает окно
  при разблокировке. В приложении есть single-instance mutex
  (`Local\JARVIS-SingleInstance`).
- Tk-фолбэк: `scripts\start.ps1 -Tk` или `python launcher.py`.
- Отладка WebView2: `python launcher_web.py --debug` (CDP на :9222), `--smoke` — автозакрытие через 3 с.

## Веб-интерфейс (ui/ + launcher_web.py)

- Окно хостится через **pywebview** (EdgeChromium/WebView2), НЕ через пакет `webview2` —
  у `webview2==0.0.4` сломан канал Python→JS (`dll.post`/`dll.evaluate` не доставляют
  сообщения в страницу), поэтому он удалён из requirements.
- JS↔Python: единый метод `rpc(jsonString)` в `JarvisBridgeApi` (js_api pywebview),
  протокол `{"type":"jarvis_request","id","method","payload"}` →
  `{"type":"jarvis_response","id","ok","data"}`. Все вызовы сериализованы очередью
  в `ui/js/api.js` (общий shared buffer старого транспорта не используется, но
  сериализация оставлена как защита).
- `pythonnet` грузится через `pythonnet.load("coreclr", runtime_config=...)` —
  netfx-путь сломан; runtimeconfig генерируется в `data/dotnet.runtimeconfig.json`
  и требует `Microsoft.WindowsDesktop.App` (WinForms-бэкенд pywebview).

## Мини-ассистент экрана (1.1.0)

- Второе окно `ui/mini.html` создаётся в `run_web_ui` рядом с HUD:
  `JARVIS MINI`, frameless/topmost, `WS_EX_TOOLWINDOW` (нет в Alt+Tab),
  в режиме кнопки — `WS_EX_NOACTIVATE`. Позиция/режим —
  `data/mini_assistant.json`; по умолчанию окно скрыто и вызывается
  `Ctrl+Alt+S` (плюс `E`/`T`/`P` для быстрых действий).
- `MiniWindowController` (`launcher_web.py`) управляет кнопкой/панелью
  через Win32 (`SetWindowPos`, `SetWindowRgn`, `SetLayeredWindowAttributes`).
  Важно: при `opacity >= 0.999` `WS_EX_LAYERED` снимается — WebView2
  на layered-окне может стать чёрным. `pywebview.window.move()` в 5.4
  падает на DPI != 100% (`SetWindowPos` с `None`), поэтому движение
  сделано напрямую через Win32; размеры масштабируются по `GetDpiForWindow`.
- JS↔Python: тот же `rpc()`, но `JarvisBridgeApi(consumer="mini")`;
  `mini_window`/`mini_open_main` обрабатываются в launcher, остальные
  `mini_*` — в `UiBridge`. `mini_events` — дешёвый опрос только событий
  (без snapshot камеры), `mini_result` отдаёт полный текст по job_id.
- `app/screen_assistant.py` — singleton-очередь задач: explain/translate/
  ask screen, read/summarize/translate/ask page, chat с полным агентом.
  События `screen_assistant_*` публикуются через `publish_ui_event`.
- `app/screen_capture.py` — PrintWindow (`PW_RENDERFULLCONTENT`) +
  ImageGrab fallback, DPI/мультимонитор, `hidden_window`.
  `app/foreground_watch.py` хранит последнее внешнее окно — иначе
  панель снимает саму себя. `app/page_reader.py` — UIA → clipboard →
  requests/BS4 → Playwright с таймаутами и восстановлением буфера.
- OCR: `find_tesseract()` ищет `screen_assistant.tesseract_path`,
  `tools/tesseract/tesseract.exe`, PATH и Program Files. Установка —
  `scripts\install.ps1 -WithOCR` (winget `UB-Mannheim.TesseractOCR`);
  без Tesseract — vision-fallback. Проверка — `app.doctor`.
- `mini_*` входят в `LOCAL_ONLY_METHODS`; remote-сервер дополнительно
  отклоняет любой метод с префиксом `mini_` (403). Скриншоты не
  сохраняются, в логах только длины/движки/время.
- Сборка: `packaging/jarvis.iss` → `MyAppVersion "2.0.0"`,
  `scripts\build.ps1 -Installer`; `ui/` уже целиком в `jarvis.spec`.
  Smoke: `python launcher_web.py --smoke` закрывает оба окна.
  Android debug APK: `gradle.bat -p android assembleDebug` →
  `android\app\build\outputs\apk\debug\app-debug.apk`.

## Патч site-packages (ВАЖНО)

В `.venv/Lib/site-packages/webview/platforms/winforms.py` пропатчен
`OpenFolderDialog`: на .NET 10 тип `FileDialogNative+IFileDialog` удалён из
WinForms, из-за чего импорт модуля падал. Патч оборачивает reflection в try/except
и добавляет fallback на `FolderBrowserDialog`. При переустановке pywebview патч
теряется — нужно применить заново (или обновить pywebview, если баг исправлен).

## Удалённый доступ и мобильный клиент

- `app/remote_server.py`: токен обменивается на HttpOnly-cookie через
  `POST /login` (совместимость: `GET /?token=` один раз редиректит);
  rate-limit — 10 неудач → бан IP на 120 c, `X-Forwarded-For` только от
  доверенных прокси (`JARVIS_TRUSTED_PROXIES`); `GET /health` открыт;
  `POST /stt` принимает аудио и гоняет через ffmpeg → `VoiceListener._transcribe`.
- Политика методов: `remote.allowed_methods` (приоритет) или
  `remote.read_only` в `config/config.json`; `_remote_policy()` читается
  на каждом запросе. Для чата с телефона нужен `send_message`.
- `RemoteServer` автозапускается из `launcher_web.main()` вместе с
  обычным ПК-приложением (`remote.auto_start`, по умолчанию `true`),
  адрес `remote.host` (`0.0.0.0` — Wi-Fi).
- Туннель: `app/tunnel.py` (`TunnelManager`) поднимает cloudflared
  при старте JARVIS (`remote.auto_tunnel`; в примере `false`, в живом
  конфиге проекта включён):
  named tunnel (`remote.tunnel_name` + `remote.public_url`) или quick
  tunnel `--url http://127.0.0.1:8765`. Транспорт —
  `remote.tunnel_protocol` (по умолчанию `http2`: QUIC/UDP часто
  блокируется и туннель не регистрируется; `quic` — если UDP открыт).
  Адрес пишется в `data/remote_url.json` и публикуется в rendezvous
  только после успешного `GET <url>/health` (до 90 c); heartbeat
  раз в 5 минут тоже проверяет адрес. PID — `data/tunnel.pid`,
  адрес — `data/remote_url.json`; `launcher_web`/`launcher_remote`
  останавливают только свой процесс. Ручной вариант —
  `scripts\start_tunnel_cf.ps1` (не вместе с автоподъёмом; скрипт
  тоже передаёт `--protocol` и проверяет `/health`).
- Rendezvous: `app/tunnel.py` шифрует публичный URL AES-GCM
  (ключ = SHA-256(token)) и публикует в секретный ntfy-топик
  (`remote.rendezvous`, `remote.rendezvous_url`, `remote.rendezvous_topic`,
  heartbeat каждые 5 минут). Телефон узнаёт адрес из QR (`rdvu`/`rdvt`)
  и обновляет `server_url`, когда старый URL перестал отвечать.
  Токен и URL в открытом виде на ntfy не попадают.
- Сопряжение: `app/pairing.py` собирает deep link
  `jarvis://pair?url=...&token=...&lan=...&rdvu=...&rdvt=...` и
  PNG-DataURL QR. RPC `get_pairing` доступен только локальному UI
  (входит в `LOCAL_ONLY_METHODS`, проверяется до политики методов),
  поэтому токен не уходит в браузер по сети. `remote_info.ps1`
  дублирует адреса/токен в консоли.
- Доступ в любой сети — **Tailscale** (рекомендуемый путь):
  `app.remote_server._tailscale_ip()` спрашивает `tailscale ip -4`
  (PATH или `C:\Program Files\Tailscale\tailscale.exe`, кэш 30 c)
  и берёт адрес из `100.64.0.0/10`. Сервер слушает `0.0.0.0`, adapter
  Tailscale в Windows — профиль Private, а у `python.exe`/`pythonw.exe`
  проекта уже есть inbound-allow для Private, поэтому отдельное правило
  под порт 8765 не нужно. На телефоне должен быть тот же аккаунт
  Tailscale и включённый VPN-режим. `RemoteServer.tailscale_url`
  попадает в `data/remote_status.json` и лог при старте;
  `scripts\remote_info.ps1` печатает адрес первым.
- Публичный адрес резолвится по приоритету (для QR/сопряжения):
  Tailscale (`100.x`) → `JARVIS_PUBLIC_URL` → `remote.public_url` →
  `data/remote_url.json` → LAN из `data/remote_status.json` →
  локальный URL. `tailscale ip -4` вызывается только когда Tailscale
  есть на ПК; если он выключен — приоритет переходит к туннелю.
  Rendezvous (`rdvu`/`rdvt`) в ссылку попадает только когда основным
  адресом выбран публичный туннель: Tailscale-адрес стабилен, и
  «автообновление» на резервный домен телефону не нужно.
- Android: нативный пульт `android/app/src/main/java/.../MainActivity.java`
  (без WebView): чат через Bearer + `POST /rpc`, MIC → `POST /stt`,
  экраны задач/журнала в меню, автореконнект. `QrScanActivity` —
  встроенный сканер QR (CameraX + ZXing core 3.5.3, YUV→яркость,
  1080p, поворот по `rotationDegrees`, Hybrid + GlobalHistogram,
  зум 1×/2×/3×, AF по касанию/центру, счётчик кадров), меню
  «⋮ → Сканировать QR» и кнопка в настройках; результат
  валидируется `PairLink.parseText`. Поле адреса в настройках
  принимает и целую ссылку `jarvis://pair?...`.
  `Rendezvous.java` читает `ntfy/<topic>/json?poll=1&since=all`,
  расшифровывает AES-GCM и обновляет `server_url`.
  `RemoteService` держит foreground-уведомление `/health` и при
  обрыве раз в минуту обновляет адрес через rendezvous (проверка
  здоровья вынесена в отдельный поток). `BootReceiver` поднимает
  службу после перезагрузки телефона. Версия 2.4 (versionCode 6).
  Сборка:
  `& "$env:USERPROFILE\gradle-8.9\bin\gradle.bat" -p android assembleDebug`;
  release-подпись — `android/keystore.properties` + `*.jks` (.gitignore).
- UI — PWA: `ui/manifest.webmanifest`, `ui/sw.js`, иконки `ui/icon-*.png`.
- Камера: `app/camera_service.py` — один поток захвата (ПК-камера index,
  сетевой MJPEG-URL IP Webcam или источник `phone`), последний кадр/JPEG
  и подписчики. Windows: **MSMF-first + MJPG**, 640×480, ~30 fps захвата,
  пресеты `performance`/`balanced`/`quality`, лёгкая резкость,
  `probe_cameras` с отсевом чёрных/виртуальных источников.
  `GET /camera.mjpg` отдаёт MJPEG по cookie или `stream_token`.
- Камера телефона: приложение шлёт уже повёрнутый и зеркалённый JPEG
  на `POST /camera/frame?rotate=0&mirror=0` (Bearer,
  `X-Jarvis-Device`), сервер держит HTTP/1.1 keep-alive и принимает
  кадры только при `camera.source == "phone"` (иначе 409).
  `submit_external_jpeg()` в этом случае не декодирует кадр, а
  пересылает байты в MJPEG — приём ограничен `camera.ingest_fps`
  (по умолчанию 30), а жестам кадр уходит не чаще `analyze_fps`.
  Если `rotate`/`camera.mirror` всё же требуют преобразования,
  кадр декодируется и кодируется заново на ПК; `status()` отдаёт
  `phone_state` (`idle`/`live`/`stale`),
  `phone_device`, `phone_frames`. Если ответ 409/503, сервер сам
  переключает источник на `phone` (внутренний `bridge.handle`,
  consumer `phone`, не проходит через RPC-политику) — троттлинг
  `PHONE_SWITCH_MIN_INTERVAL = 3 c`, отключается
  `camera.phone_auto_switch`. При переключении перезапускаются жесты,
  если `gestures.enabled`. На старте ПК источник `phone` не
  автостартует (`ui_bridge._autostart_media`); устаревшие кадры
  (`phone_timeout`) не отдаются в `latest_jpeg`/`snapshot_jpeg`.
- Android-камера: `CameraActivity` (превью, объектив, фонарик,
  480p/720p/1080p, 5–30 fps, статус ПК через `get_camera`) +
  `CameraStreamService` (foreground `type=camera`, CameraX 1.3.4
  `ImageAnalysis` YUV→NV21→JPEG, поворот и зеркало на телефоне,
  три потока отправки, keep-alive, `EXTRA_LENS/FPS/WIDTH/HEIGHT`).
  Служба сама вызывает `set_camera {source:"phone", mirror:false}`
  при старте/смене объектива с backoff (3→30 c) и `{enabled:false}`
  при остановке; на 401/403/409/503/IO сбрасывает `sourceReady`
  и повторяет. После смены объектива кадры идут с
  `rotate=0&mirror=0`: ПК не должен повторять преобразования.
  CameraX требует `android.useAndroidX=true`; версия 1.3.4 выбрана
  под compileSdk 34 (JPEG-выход `OUTPUT_IMAGE_FORMAT_JPEG` появился
  только в 1.4).
- Android-сопряжение: `MainActivity` принимает `jarvis://pair` (VIEW,
  `singleTop`), показывает подтверждение с хостом, сохраняет
  `server_url`/`server_token`/`server_fallback` и сразу подключается.
  `connect()` при недоступности основного адреса пробует запасной
  LAN-адрес и меняет их местами; ручной ввод адреса очищает fallback.
  `allowBackup=false`, чтобы токен не попадал в бэкапы.
- Vision камеры: инструмент `look_at_camera` (`app/pc_agent.py`) +
  RPC `camera_look` → Groq Vision по `camera.snapshot_jpeg()`;
  выключается `camera.vision_enabled`.
- UI камеры: один body-level `<img id="camera-stream">`; камера может
  быть фоном всех страниц (`body.camera-bg`) с переключателем «ФОН»;
  кинематографичный HUD (`body.camera-immersive`) скрывает sidebar,
  context-panel и statusbar, fullscreen по `F`. Настройки — в drawer,
  легенда — в отдельной панели. Service worker не кэширует MJPEG.
  В селекторе источника есть «Камера телефона (JARVIS)»: поля URL/индекса
  блокируются, бейдж показывает WAIT, пока `phone_state != live`.
- Жесты: `app/gestures.py` — MediaPipe Tasks HandLandmarker
  (`models/hand_landmarker.task`), `detection_width=320`,
  `num_hands=2`, стабильность/cooldown, статические/динамические/
  двуручные жесты. Активный профиль — единый `marvel`: у всех 31
  жеста есть действие, указательный палец ведёт курсор (EMA +
  optical flow), щипок захватывает окно под рукой (`_grab_begin`/
  `_grab_move`/`_grab_release` через Win32), свайпы/зум/повороты
  управляют окном и виртуальными столами. От «фантомных» рук
  защищают `min_detection_confidence=0.7`, `min_tracking_confidence=0.7`,
  `MIN_HAND_SIZE`/`MIN_HAND_SCORE` и «взвод» указателя
  `pointer.arm_ms=200` (курсор и щипок срабатывают только после
  устойчивой позы). Старые профили
  `media`/`jarvis`/`pointer`/`windows`/`presentation` остаются для
  `hand_profiles`, но при загрузке мигрируют в `marvel`. HUD получает
  `gesture_grab` и подписи действий (`action_label`), рисует
  светящийся скелет, шлейф ладони и вспышки у краёв. Действия идут
  через `app.main.announce/submit_chat_message/stop_speaking` и
  pyautogui. Настройки — `camera`/`gestures` в `config/config.json`.
- MediaPipe ставится без зависимостей:
  `pip install --no-deps mediapipe==1.2.3` +
  `pip install absl-py~=2.3 flatbuffers~=25.9`, чтобы не менять версии
  OpenCV/SoundDevice. Модель кладётся в `models/` и включается в
  `jarvis.spec` (`datas`, hidden imports).
- Push: `app/notifier.py` → Telegram (`notifications.telegram`); chat_id
  определяется сам через getUpdates после `/start`. Проверка:
  `python -m app.notifier --enable --test`.

## Персонажи

- Каталог — `app/characters.py` (`CHARACTERS`): `jarvis` (по умолчанию,
  мужской голос), `sakura` (аниме-помощница), `kira` (тсундере).
  У каждого: имя, обращение (`address` и карта `addresses` по полу:
  JARVIS — «сэр»/«госпожа», Сакура — «сэмпай», Кира — «командир»),
  текст характера (`prompt` с `{name}`/`{address}`), голос, `voices`,
  `fallback_voices`, `pitch`, `rate`, `gender`.
- Промпт: `persona.build_system_prompt` = блок характера + общие
  `SYSTEM_PROMPT_TEMPLATE`-правила. Правила безопасности от персонажа не зависят.
- Смена: RPC `set_character` (LOCAL_ONLY, как `save_settings`) пишет
  `persona.character/name/address` и `tts.*` в config и вызывает
  `characters.notify`; `main.run_assistant` подписан и обновляет
  `persona_config` и `TTS.configure` без перезапуска.
- У каждого персонажа в `characters.py` есть `traits`, `self_intro`,
  `call_greeting`/`call_farewell`, шаблоны `lines` (старт, wake, выход,
  звонок) и `local_replies` для локальных команд. `persona.normalize_config`
  принимает и полный config.json, и уже нормализованный плоский
  `persona_config` (раньше плоский словарь терял character/name и все
  представлялись JARVIS); в системном промпте закреплено «Твоё имя — {name}»,
  а `commands.persona_context` передаёт персонажа в локальные ответы.
- `persona.build_call_system_prompt` добавляет к характеру правила живого
  телефонного разговора (короткие устные реплики, обсуждение плана без
  инструментов и markdown).
- TTS: женский голос разрешён только явно (персонаж или `tts_voices`);
  `FALLBACK_VOICES` — мужской JARVIS-набор, для женского пола используется
  `FEMALE_FALLBACK_VOICES`. Офлайн-фолбэк выбирает голос по `tts.gender`
  и не переходит на другой пол.
- Интерфейс персонажа: `characters.public_item` отдаёт `ui`-брендинг
  (`brand`, `mini_brand`, `chat_title`, `typing`, `footer`, ...);
  `bootstrap`/`set_character`/`mini_bootstrap`/`mini_events` передают
  его в UI. `ui/js/theme.js` (`JarvisTheme.apply`) выставляет
  `body[data-character]`, тексты `[data-char-field]`, `theme-color`,
  кэширует персонажа в localStorage на время загрузки. `ui/css/themes.css`
  задаёт палитры и форму для `sakura`/`kira` (база JARVIS — `tokens.css`);
  все цвета в CSS — через `--*-rgb`/токены, не хардкодить. `reactor.js`
  читает `--reactor-*`/`--gold`/`--accent`/`--ice*` и обновляется по
  событию `jarvis:character`. Мини-окно подхватывает смену из `mini_events`.

## Звонки-уведомления (бесплатно, без телефонии)

- `app/call_service.py` — singleton звонков: `create_call`, состояния
  `ringing/answered/ended/declined/missed`, ревизия для long-poll, TTL
  рингтона (`ring_timeout_seconds`), история, Edge TTS mp3 в
  `data/calls/<id>.mp3` (голос активного персонажа; при сбое — Android TTS).
  Конфиг — секция `calls` в `config.json` (`enabled`, `on_task_done`,
  `on_task_failed`, `on_schedule_done`, `include_result`, `result_chars`,
  `desktop_ring`, `android_ring`, `ringtone`, `vibrate`, `audio`).
- Триггеры: `TaskManager` (`app/tasks.py`) при `complete`/`fail` один раз
  вызывает `call_service.notify_task`, если у задачи `meta.call_on_finish`
  (фраза «позвони, когда закончишь» в `main.process_command` или инструмент
  `call_when_done`) либо задача `kind="background"` и включён авто-флаг.
  `cancelled` не звонит. `main.scheduler_notify` зовёт `notify_schedule`.
  Инструменты `app/tools/call_tools.py`: `call_me`, `call_when_done`,
  `call_later`; контекст текущей задачи — `TaskManager.using_task`
  (оборачивает вызов инструмента в `LLMClient._run_tool_call`).
  Явные фразы «позвони/звони мне», «перезвони», «набери», «сделай звонок»,
  «через N минут/часов» обрабатываются напрямую `call_service.handle_direct_call`
  в `main.process_command` до LLM — работают в любом режиме (включая `code`,
  где у агента нет инструментов звонка).
- Remote API (`app/remote_server.py`, требуют авторизацию):
  `GET /call/events?after=<rev>&wait=<sec>` — long-poll снимка звонка;
  `POST /call/ack` `{call_id, action}` (`answered/declined/missed/ended`);
  `GET /call/audio/<id>.mp3`. RPC настроек/ответа (`get_call_settings`,
  `save_call_settings`, `test_call`, `call_answer`, `call_decline`,
  `call_end`) — в `LOCAL_ONLY_METHODS`. `bootstrap`/`_snapshot` отдают
  `call` и `call_settings`; события UI: `call_incoming`, `call_answered`,
  `call_ended`.
- Живой разговор (телефон ↔ JARVIS): после ответа звонок остаётся
  `answered` (направление `to_phone` — с ПК на телефон, `to_pc` — с
  телефона). `POST /call/outgoing` создаёт отвеченный звонок `to_pc`
  (на ПК `desktop=false`, HUD его не показывает); `POST /call/turn`
  принимает WAV/JSON-реплику, распознаёт через STT и возвращает
  `transcript`/`reply`/`stream_url`; `GET /call/tts/<turn>.mp3`
  отдаёт Edge-озвучку голосом персонажа chunked-потоком. `iter_tts_chunks`
  и `_synthesize_audio` делают до 3 попыток одним и тем же голосом
  (`TTS_VOICE_ATTEMPTS`), и только потом переходят к запасному — голос
  персонажа не меняется от реплики к реплике.
- Реплика звонка идёт через **обычного агента ПК**: `process_voice_turn`
  вызывает `main.submit_chat_message(text, mode=<текущий режим>,
  source="call", on_reply=...)` и ждёт ответ (до `VOICE_AGENT_TIMEOUT`
  = 100 c, меньше read-timeout Android 120 c). `process_command` с
  `source="call"` получает полный набор инструментов, контекст, память и
  публикует `user`/`assistant` в чат HUD; системный промпт — обычный +
  `persona.call_voice_appendix` (коротко, без разметки). На ПК ответ не
  озвучивается (его играет телефон), `call_on_finish` при активном звонке
  не ставится, прямой блок «позвони мне» пропускается, а подтверждения
  безопасности на время реплики выдаются автоматически
  (`SafetyManager.set_auto_confirm`, прежнее значение восстанавливается).
  При таймауте телефон слышит «задача выполняется, результат в чате», а
  агент дописывает ответ в чат ПК. Фолбэк без инструментов
  (`VoiceCallSession` + `LLMClient.ask_messages` +
  `persona.build_call_system_prompt`, `max_tokens=300`) остаётся только
  на случай, когда главный цикл JARVIS ещё не запущен.
- Микрофон ПК на время звонка: `call_service.subscribe_events` передаёт
  события `call_incoming/call_answered/call_ended` с флагом активного
  звонка; `main._on_call_service_event` вызывает
  `set_call_microphone_muted`. Пока звонок `ringing` или `answered`,
  `VoiceListener.mic_disabled = True`, поток микрофона закрывается
  (`close_meter`), статус — `mic_off`; включить микрофон вручную нельзя.
  `_MIC_ENABLED` (выбор пользователя) не теряется: после завершения
  звонка микрофон возвращается в прежнее состояние. Старые голосовые
  команды, пойманные до звонка, в главном цикле отбрасываются, чтобы ПК
  не отвечал параллельно с телефоном.
- Android (`versionCode 10`, `2.8`): `RemoteService` держит long-poll
  `/call/events`; `CallController` — рингтон/вибрация, full-screen
  уведомление, ack, палитра персонажа; в `MainActivity` кнопка 📞 и пункт
  меню «Позвонить <персонаж>» запускают `JarvisApi.startOutgoingCall`,
  бренд из bootstrap `character`; `IncomingCallActivity` — экран
  входящего/исходящего звонка, ответ/отклонение, таймер, динамик,
  Edge mp3 или системный `TextToSpeech`, а после ответа — живой цикл:
  основной путь — системный `SpeechRecognizer` (`ru-RU`) → текст в
  `JarvisApi.callTurnText` (JSON `/call/turn`, STT на ПК не нужен);
  если распознаватель недоступен/ошибся 3 раза — fallback на
  `AudioRecord` 16 кГц с VAD по громкости → WAV → `JarvisApi.callTurn`
  (STT ПК); ответ скачивается из `stream_url` в cache-файл (до 3 попыток)
  и играется локальным `MediaPlayer` — раньше MediaPlayer читал
  chunked-поток напрямую и обрывался по таймауту, из-за чего голос
  менялся на системный TTS; при окончательной ошибке — системный TTS →
  снова слушает. На время `SpeechRecognizer` потоки `STREAM_MUSIC`,
  `STREAM_SYSTEM`, `STREAM_NOTIFICATION` временно глушатся через
  `ADJUST_MUTE` (и возвращаются через `ADJUST_UNMUTE`), чтобы не было
  системного писка включения/выключения микрофона; кнопка «Завершить»
  отправляет ack. `RemoteService` держит
  PARTIAL_WAKE_LOCK для long-poll (на Transsion Hibernation всё равно
  может замораживать процесс при выключенном экране — нужно разрешить
  автозапуск/работу в фоне). Манифест: `VIBRATE`, `USE_FULL_SCREEN_INTENT`,
  `WAKE_LOCK`, `MODIFY_AUDIO_SETTINGS`. На Android 14+ при запрете
  полноэкранного intent — heads-up с кнопками; меню «Звонки: разрешения»
  открывает настройку. На Android 15 выдать:
  `adb shell cmd appops set com.jarvis.remote USE_FULL_SCREEN_INTENT allow`.
- HUD/PWA: `ui/css/call.css`, `ui/js/call.js` (Web Audio рингтон, оверлей
  входящего/разговора, ответ через RPC локально или `/call/ack` в remote
  PWA), настройки «Звонки» в `ui/index.html` + `ui/js/app.js`.
- Тесты: `tests/test_calls.py`.

## Голос и LLM

- TTS (`app/tts.py`): один Edge-стрим на весь текст, `stop()` для
  barge-in, `output_device` по имени/индексу из `tts_output_device`.
  Только мужские голоса (`FALLBACK_VOICES` — Brian/Andrew); женские
  и Dmitry заблокированы. Одна попытка на голос, неудачные голоса
  кешируются на 10 минут. Диагностика:
  `python scripts/tts_test.py [--speak|--offline]`.
- Barge-in: `voice_barge_in` в конфиге (default off — динамики
  попадают в микрофон, лучше с наушниками).
- `speak_text` — озвучка текстовых ответов (default on).
- `LLMClient.ask_stream()` — SSE-стриминг для режима чата;
  `assistant_partial` события → стрим-пузырь в `ui/js/app.js`.
- Circuit breaker в `LLMClient._circuit` (3 сбоя → 300 c паузы).
- Провайдер `opencode` (`OPENCODE_API_KEY`): OpenCode Go, OpenAI-совместимый
  эндпоинт `https://opencode.ai/inference/go/openai/v1/chat/completions`,
  модель по умолчанию `beam-contributor`. Алиасы: `opencode-go`,
  `open-code`, `opencode_go`. Для запросов к `opencode.ai` клиент шлёт
  `User-Agent` JARVIS и `x-opencode-session`; базовый URL можно указывать
  без `/chat/completions` — он дополнится автоматически. Beam Contributor
  и Iceman Contributor Free требуют включённого разрешения «Allow paid
  endpoints that train on request data» в Console → Settings → Privacy;
  Beam Contributor также недоступен в ряде стран (включая РФ) — запросы
  должны идти через живой системный прокси/VPN (см. `app/proxy.py`).
- Режим кода: `code.model` в `config.json` задаёт отдельную модель
  (тот же провайдер/ключ/эндпоинт/fallback). `get_code_llm_config` в
  `app/config.py`, `LLMClient.clone_for_model`; в `run_assistant`
  создаётся `code_llm`, `process_command(..., code_llm=...)` использует
  его только при `mode == "code"`. Пусто — режим кода работает на `llm.model`.
- Секреты: keyring-сервис `jarvis` — fallback после env/config
  (`_keyring_secret` в `app/config.py`).
- Горячие клавиши мини-ассистента (`Ctrl+Alt+S/E/T/P`) и аварийного стопа
  (`Ctrl+Alt+J`) идут через `app/hotkeys.py` (`HotkeyListener`): сравнение
  по виртуальным кодам клавиш (VK), поэтому работает и в русской раскладке.
  `pynput.keyboard.GlobalHotKeys` для букв в не-латинской раскладке не
  подходит — он сравнивает символы (`s` ≠ `ы`).

## Шахматный агент и управление экраном

- `app/chess_bot.py` — экранный шахматный агент: `ChessSession.prepare()`
  находит окно (`find_chess_window`: заголовок с «шахмат»/«chess»/«lichess»/
  «chess.com»), снимает окно через `screen_capture.capture_window` (PrintWindow),
  находит доску по зелёно-светлой маске (`find_board_bbox`), распознаёт фигуры
  шаблонами (`recognize_board`, 24×24 маски силуэтов + яркость для цвета;
  шаблоны в `data/chess/templates.npz`, калибровка с Groq Vision при первом
  запуске и перекалибровка при смене темы/сайта), выбирает ход Stockfish
  (`find_engine_path`: data/engines,
  tools, PATH, `chess.engine_path`; fallback — LLM) и кликает мышью.
  Stockfish запускается с `CREATE_NO_WINDOW` + `STARTF_USESHOWWINDOW`
  (`_engine_popen_kwargs`) — отдельное консольное окно не открывается.
  Координаты клика = `screen_capture.window_rect(hwnd)` (DWM extended
  frame bounds, те же координаты, что у PrintWindow/ImageGrab; процесс
  DPI-aware через pyautogui) + bbox доски в снимке окна; при
  `bottom=black` доска повёрнута на 180°. Перед кликом окно игры
  временно поднимается выше всегда-сверху HUD (`_temporarily_on_top`),
  затем выводится на передний план (`_force_foreground`: AttachThreadInput
  + Alt-трюк). Если foreground не удался — ход прерывается без кликов.
  `make_our_move` сверяет доску с экраном (`_sync_before_move`), делает
  кликом или перетаскиванием, запоминая успешный способ; для превращения
  выбирает ферзя (Q / клик по клетке), проверяет позицию после клика и
  учитывает мгновенный ответ бота (`_last_opponent_san`).
  Шаблоны — `data/chess/templates.npz` v2: несколько профилей по
  цветовой сигнатуре доски (Chess.com/ChessRank не затирают друг друга),
  у каждого свой порог «белая/чёрная» (`TemplateSet.white_threshold`),
  старый v1 читается. Маска фигуры адаптивная (`_foreground_mask`:
  низкий порог на однотонных досках, выше на текстурированных), иначе
  светлые фигуры на светлых клетках пропадали. `prepare()` сначала ищет
  подходящий локальный профиль и доверяет ему при высоком score, Vision
  нужен для калибровки/спорных случаев; `_placement_from_vision_state`
  исправляет дубли VLM по локальным пустым клеткам и нормализует строки,
  если VLM вернул FEN со стороны белых при `bottom=black`. Внутри партии
  `bottom` фиксируется, Vision fallback ограничен `VISION_MIN_INTERVAL`,
  `wait_for_opponent` раз в 15 с пишет диагностику и делает финальную
  проверку после таймаута.
- Инструменты в `app/tools/chess.py` (категория `screen`): `chess_start`
  (фоновая партия, danger confirm), `chess_move` (один ход), `chess_stop`,
  `chess_status`; подсказки в `pc_agent.QUERY_TOOL_HINTS` и
  `get_code_llm_tools`. Конфиг — секция `chess` (`get_chess_config` в
  `app/config.py`). События — `publish_ui_event("assistant", ...)`,
  важные — через `agent._announce` (голос).
- Прямые фразы («сыграй за меня в шахматы», «сделай ход», «стоп шахматы»,
  «статус шахмат», «играй за меня») ловятся в `main.process_command` ДО LLM
  через `chess_bot.detect_command` / `handle_command`. Причина: LLM может
  ответить текстом «я запустила агента», не вызвав инструмент (особенно при
  «загрязнённой» истории сессии). Регулярки — в `detect_command`; тесты —
  `TestChessConfigAndTools`.
- `launcher_web.JarvisBridgeApi._on_main_closing`: если chess session активна,
  закрытие X скрывает HUD через Win32 и возвращает `False` из события
  PyWebView `closing` (отменяет уничтожение окна); JARVIS продолжает жить
  в трее. Команда «Выход» в трее намеренно вызывает `chess_bot.stop_session()`
  перед завершением. Не связывать background game lifetime с закрытием HUD.
- Stockfish в `data/engines/...` не коммитится (data/ в .gitignore),
  ставится `scripts/install_stockfish.ps1`; зависимость `chess` — в
  requirements.txt. Тесты: `tests/test_chess_bot.py` (синтетическая доска,
  распознавание, клики через фейковый pyautogui).

## Кодовый агент

- Кодовая задача хранится в `app/code_state.py` и `data/code_state.json`:
  план, изменённые файлы, проверки, checkpoint/rollback.
- Перед правкой нужен `code_plan` и `code_read`; `run_python` /
  `run_powershell` не входят в набор code-режима.
- `LLMClient.ask_with_tools(code_state=...)` блокирует повторные
  вызовы, следит за отсутствием прогресса и автоматически запускает
  `code_verify` перед финальным ответом.
- Автопилот включается `code.autopilot`; вне проекта писать нельзя
  (`code.allow_outside_project`), commit/push — только при
  `code.allow_git_write`.
- Секреты вырезаются из логов/аргументов; `code_write` и `code_edit`
  блокируют вставку токенов.

## Профили пользователей и первый запуск

- `app/user_profiles.py` хранит профили в `config.json` (`user_profiles`,
  `active_user_profile`): `user_name`, `gender` (`male`/`female`/`unspecified`),
  `address` (пусто = авто по персонажу и полу: JARVIS — «сэр»/«госпожа»,
  Сакура — «сэмпай», Кира — «командир»; своё значение перекрывает всех),
  `preferences`, `style` (`auto`/`concise`/`detailed`/`friendly`/`formal`)
  и `api_keys` (`deepseek`, `groq`, `opencode`).
- При первом запуске (активный профиль без `onboarding_completed`) HUD
  открывает полноэкранный `#onboarding` (`ui/css/onboarding.css`,
  `ui/js/app.js`): имя, пол, обращение, пожелания, стиль и API-ключи.
  В настройках есть карточка «Профиль пользователя» с переключением,
  созданием, удалением и мастером настройки.
- RPC (`app/ui_bridge.py`, все в `LOCAL_ONLY_METHODS`):
  `get_user_profiles`, `save_user_profile`, `set_user_profile`,
  `delete_user_profile`, `complete_onboarding`. В bootstrap/ответах ключи
  только в виде `{configured, masked}`, сырые значения в UI/на телефон
  не уходят. Пустое поле ключа при сохранении не затирает старый ключ.
- `persona.normalize_config` подмешивает активный профиль: `address`
  (своё из профиля → авто по персонажу/полу через
  `characters.addresses_for_character`) и `user_name/user_gender/
  user_preferences/user_style`. `ui_bridge` отдаёт `addresses` в
  `character` и `address_by_gender` в профильном payload; HUD обновляет
  подсказки при смене персонажа. `persona.build_user_section` добавляет
  в системный и звонковый промпт обращение, имя, род пользователя,
  пожелания и стиль; локальные реплики/приветствия используют
  подставленное обращение.
- Ключи профиля имеют приоритет в `config.get_llm_config` и
  `get_groq_config` (затем config/env/keyring). После сохранения профиля
  `characters.notify(config)` обновляет на лету `persona_config`, TTS,
  `LLMClient.reconfigure`, `VoiceListener.reconfigure` и `PCAgent.api_key`.
  Тесты: `tests/test_user_profiles.py`.

## Плагины, i18n, профили и поиск

- Плагины: `app/plugins.py` (`JarvisPlugin`, `PluginManager`), каталог
  `plugins/`. `register_all_tools()` после ядра загружает их через
  `PluginManager` (изоляция + откат частичных регистраций). Доступ к
  менеджеру: `app.tools.get_plugin_manager()`. Пример —
  `plugins/example_tools.py`. Конфиг: `plugins.{enabled,dir,disabled,allowed_permissions}`.
- RPC-методы UI: `list_plugins`, `reload_plugins`, `get_profiles`,
  `set_profile`, `set_language` (`app/ui_bridge.py`).
- Локализация: `app/i18n.py` + `app/locales/{ru,en}.json`, ключи
  `status.<name>.label`. Переключение — `language` в config или RPC.
- Профили: `app/config.py` (`get_profiles`, `apply_profile`,
  `get_active_profile`), глубокое слияние поверх базового конфига.
- Умный контекст: `app/context.py` (`build_context`) — память + сессии
  (FTS5) + RAG, подмешивается к системному промпту в
  `main.process_command`.
- Поиск: FTS5 в `app/sessions.py` и `app/rag.py` с fallback; SQLite в
  режиме WAL. LLM ходит через keep-alive `requests.Session`
  (`app/llm_client._http_session`).

## Профиль производительности

- `app/performance.py` определяет tier (`low`/`standard`/`high`) по
  числу физических ядер и RAM; `performance.tier` в config.json или
  `JARVIS_TIER` задают вручную, `performance.auto: false` отключает
  автопрофиль. Значения применяются как clamps при чтении настроек и
  не перезаписывают config.json.
- Low-профиль: камера 12 fps / JPEG 78 / sharpness 0.25 / 2 клиента,
  жесты 18 fps / detection_width 320, overlay 12 fps, 3 потока
  инструментов, 2 потока задач, 40 схем на запрос, без category
  planning, polling 250 мс,
  micro-meter 500 мс, лёгкий UI по умолчанию. `camera.ingest_fps`
  профиль не урезает: сырой JPEG с телефона не декодируется и
  остаётся на 30 fps.

## Проверки

- План развития: `docs/IMPROVEMENT_PLAN.md`.
- Логи: `data/logs/jarvis.log`.
- `python -m pytest tests/`.
- `python scripts/perf_check.py --compare` — импорт, event bus,
  журнал задач, JPEG, диск; baseline в `data/perf_baseline.json`
  (gitignored), обновление — `--save`.
- Версия EXE и установщика — `MyAppVersion` в `packaging/jarvis.iss`.
