# JARVIS 1.1.0 — мини-ассистент экрана

Дата: 04.12.2026

## Новое

- **Плавающая кнопка JARVIS MINI** поверх всех окон. При запуске скрыта;
  `Ctrl+Alt+S` показывает/скрывает. Кнопка не попадает в Alt+Tab,
  перетаскивается, позиция запоминается в `data/mini_assistant.json`.
- **Мини-панель** 420×620: чат, быстрые действия, статус движка, копирование,
  озвучка и переход в основной чат.
- **Объяснить экран**: снимок активного окна или всего экрана, Groq Vision,
  структура «Что на экране / Что происходит / На что обратить внимание /
  Что можно сделать».
- **OCR**: Tesseract (`scripts\install.ps1 -WithOCR`) с автоматическим
  vision-фолбэком. В статусе видно, какой движок сработал.
- **Перевод экрана и страницы**: LLM-перевод чанками, фолбэк deep-translator.
- **Прочитать страницу целиком**: UIA → буфер обмена → requests/BeautifulSoup →
  Playwright; определение браузера и URL; «Кратко», «Перевести», «Спросить
  страницу».
- **Чат с полным JARVIS-агентом** прямо из мини-панели: задачи выполняются
  существующими инструментами и safety-слоем. Кнопка «Стоп» отменяет задачи.
- **Безопасность**: `mini_*` только локально (remote получает 403), скриншоты
  и результаты не пишутся на диск, в логи попадают только длины/движки/время.

## Горячие клавиши

| Комбинация | Действие |
|---|---|
| `Ctrl+Alt+S` | показать/скрыть мини-ассистент |
| `Ctrl+Alt+E` | объяснить экран |
| `Ctrl+Alt+T` | перевести экран |
| `Ctrl+Alt+P` | прочитать страницу |
| `Esc` | свернуть панель в кнопку |

## Настройки

Секция `screen_assistant` в `config.json`:

```json
{
  "enabled": true,
  "show_on_start": false,
  "hotkey": "<ctrl>+<alt>+s",
  "hotkey_translate": "<ctrl>+<alt>+t",
  "hotkey_explain": "<ctrl>+<alt>+e",
  "hotkey_page": "<ctrl>+<alt>+p",
  "width": 420,
  "height": 620,
  "button_size": 64,
  "opacity": 1.0,
  "always_on_top": true,
  "remember_position": true,
  "hide_on_fullscreen": true,
  "target_language": "ru",
  "ocr_languages": "rus+eng",
  "agent_actions": true,
  "page": {"allow_clipboard": true, "max_chars": 200000},
  "privacy": {"cloud_vision": true, "store_screenshots": false}
}
```

`opacity < 1.0` использует layered-окно; на некоторых сборках WebView2
это может дать чёрный фон, поэтому по умолчанию `1.0`.

## Установка OCR

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -WithOCR
```

Без Tesseract мини-ассистент работает через vision-модель; точность мелкого
текста ниже.

## Проверки релиза

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m ruff check app tests launcher.py launcher_web.py launcher_remote.py scripts
.\.venv\Scripts\python.exe -m mypy app
.\.venv\Scripts\python.exe -m compileall -q app launcher.py launcher_web.py launcher_remote.py tests
.\.venv\Scripts\python.exe -m app.doctor
.\.venv\Scripts\python.exe scripts\perf_check.py --compare
.\.venv\Scripts\python.exe launcher_web.py --smoke
scripts\build.ps1 -Installer
```

## Ограничения

- UIA в браузерах нестабилен; если браузер не отдал текст, используется
  буфер обмена (с восстановлением) или загрузка URL. Закрытые/авторизованные
  страницы могут требовать ручного Ctrl+A/Ctrl+C.
- PDF/картинка без текстового слоя читается через «Объяснить экран».
- Tesseract не входит в portable-сборку; для точного OCR нужен установленный
  Tesseract или `-WithOCR`.
- Облачный vision отправляет скриншот в Groq; отключается
  `screen_assistant.privacy.cloud_vision = false`.
- При DPI 125% размеры окна пересчитываются через `GetDpiForWindow`;
  на нестандартных DPI возможны небольшие отличия.
