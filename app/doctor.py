import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from app.paths import BASE_DIR, CONFIG_FILE, EXAMPLE_CONFIG_FILE, resource_path


def _check(name, ok, detail="", hint=""):
    return {
        "name": name,
        "ok": bool(ok),
        "detail": str(detail or ""),
        "hint": str(hint or ""),
    }


def _optional(module_name):
    try:
        __import__(module_name)
        return True
    except Exception:
        return False


def _http_check(name, url, headers, hint):
    import requests

    try:
        response = requests.get(url, headers=headers, timeout=6)
    except Exception as error:
        return _check(
            name,
            False,
            f"сетевая ошибка: {type(error).__name__}: {error}",
            hint,
        )
    if response.status_code == 200:
        return _check(name, True, f"HTTP 200 ({url})")
    detail = f"HTTP {response.status_code}"
    try:
        text = str(response.text or "").strip().replace("\n", " ")[:200]
        if text:
            detail += f": {text}"
    except Exception:
        pass
    return _check(name, False, detail, hint)


def run_checks(online=False):
    checks = []

    try:
        from dotenv import load_dotenv

        load_dotenv(BASE_DIR / ".env", override=True)
    except Exception:
        pass

    checks.append(
        _check(
            "Python",
            sys.version_info >= (3, 10),
            sys.version.split()[0],
            "Нужен Python 3.10+.",
        )
    )

    config_path = (
        CONFIG_FILE if CONFIG_FILE.exists() else EXAMPLE_CONFIG_FILE
    )
    config = {}
    if config_path.exists():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
            checks.append(
                _check("Конфигурация", True, str(config_path))
            )
        except (OSError, ValueError) as error:
            checks.append(
                _check(
                    "Конфигурация",
                    False,
                    f"{config_path}: {error}",
                    "Проверьте JSON-синтаксис.",
                )
            )
    else:
        checks.append(
            _check(
                "Конфигурация",
                False,
                "config.json не найден",
                "Скопируйте config.example.json в config.json.",
            )
        )

    if config:
        try:
            from app.config import validate_config

            warnings = validate_config(config)
        except Exception as error:
            warnings = [f"проверка не выполнена: {error}"]
        checks.append(
            _check(
                "Валидация конфига",
                not warnings,
                "замечаний нет" if not warnings else "; ".join(warnings),
                "Исправьте значения в config.json.",
            )
        )

    groq_api_key = (
        os.getenv("GROQ_API_KEY")
        or config.get("groq_api_key")
        or ""
    )
    llm_config = (
        config.get("llm", {})
        if isinstance(config.get("llm"), dict)
        else {}
    )
    provider = str(
        llm_config.get("provider")
        or config.get("llm_provider")
        or "deepseek"
    ).strip().lower()
    provider = {
        "deep-seek": "deepseek",
        "deepseek-ai": "deepseek",
        "open-code": "opencode",
        "opencode-go": "opencode",
        "opencode_go": "opencode",
    }.get(provider, provider)
    profile_keys = {}
    try:
        from app import user_profiles

        profile_keys = (
            user_profiles.get_active_profile(config).get("api_keys") or {}
        )
    except Exception:
        profile_keys = {}
    deepseek_api_key = (
        (profile_keys.get("deepseek") if provider == "deepseek" else "")
        or ((llm_config.get("api_key") or "") if provider == "deepseek" else "")
        or config.get("deepseek_api_key")
        or os.getenv("DEEPSEEK_API_KEY")
        or ((os.getenv("LLM_API_KEY") or "") if provider == "deepseek" else "")
        or ""
    )
    opencode_api_key = (
        (profile_keys.get("opencode") if provider == "opencode" else "")
        or ((llm_config.get("api_key") or "") if provider == "opencode" else "")
        or config.get("opencode_api_key")
        or os.getenv("OPENCODE_API_KEY")
        or ((os.getenv("LLM_API_KEY") or "") if provider == "opencode" else "")
        or ""
    )
    base_url_text = str(llm_config.get("base_url") or "").strip()
    if provider == "opencode":
        llm_local = bool(
            base_url_text and "opencode.ai" not in base_url_text.lower()
        )
    else:
        llm_local = bool(provider == "ollama" or base_url_text)

    stt_local = bool(config.get("stt_local_model"))
    checks.append(
        _check(
            "GROQ_API_KEY (STT/vision)",
            bool(groq_api_key) or stt_local,
            (
                "ключ найден"
                if groq_api_key
                else "не нужен: выбрана локальная STT-модель"
            ),
            "Добавьте GROQ_API_KEY в .env или stt_local_model "
            "в config.json.",
        )
    )
    if provider == "groq":
        llm_api_key = groq_api_key
        llm_key_name = "GROQ_API_KEY"
    elif provider == "opencode":
        llm_api_key = opencode_api_key
        llm_key_name = "OPENCODE_API_KEY"
    else:
        llm_api_key = deepseek_api_key
        llm_key_name = "DEEPSEEK_API_KEY"
    checks.append(
        _check(
            f"{llm_key_name} (LLM)",
            bool(llm_api_key) or llm_local,
            (
                "ключ найден"
                if llm_api_key
                else "не нужен: выбран локальный LLM-эндпоинт"
            ),
            f"Добавьте {llm_key_name} в .env или llm.api_key "
            "в config.json.",
        )
    )

    data_dir = BASE_DIR / "data"
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=str(data_dir),
            delete=True,
        ) as file:
            file.write(b"ok")
        writable = True
        detail = str(data_dir)
    except Exception as error:
        writable = False
        detail = f"{BASE_DIR / 'data'}: {error}"
    checks.append(
        _check(
            "Запись data",
            writable,
            detail,
            "Проверьте права на папку data.",
        )
    )

    try:
        usage = shutil.disk_usage(BASE_DIR)
        free_gb = usage.free / (1024 ** 3)
        checks.append(
            _check(
                "Свободное место",
                free_gb >= 1,
                f"{free_gb:.1f} ГБ",
                "Освободите хотя бы 1 ГБ.",
            )
        )
    except OSError as error:
        checks.append(
            _check("Свободное место", False, str(error))
        )

    required_modules = {
        "requests": "requests",
        "psutil": "psutil",
        "pyautogui": "PyAutoGUI",
        "PIL": "Pillow",
        "groq": "groq",
        "edge_tts": "edge-tts",
        "dotenv": "python-dotenv",
        "sounddevice": "sounddevice",
        "pywinauto": "pywinauto",
    }
    for module, package in required_modules.items():
        checks.append(
            _check(
                f"Модуль {package}",
                _optional(module),
                module,
                f"pip install {package}",
            )
        )

    optional_modules = {
        "webview": "pywebview",
        "playwright": "playwright",
        "pytesseract": "pytesseract",
        "cv2": "opencv-python",
        "docx": "python-docx",
        "openpyxl": "openpyxl",
        "pptx": "python-pptx",
        "pypdf": "pypdf",
        "icalendar": "icalendar",
        "pystray": "pystray",
        "pyttsx3": "pyttsx3",
        "mediapipe": "mediapipe",
    }
    for module, package in optional_modules.items():
        hint = f"pip install {package}"
        if module == "mediapipe":
            hint = (
                "pip install --no-deps mediapipe==1.2.3 и "
                "pip install absl-py~=2.3 flatbuffers~=25.9"
            )
            # mediapipe импортирует matplotlib только для отрисовки;
            # в рантайме app.gestures подставляет заглушку. Doctor
            # должен проверять тот же рабочий путь.
            try:
                from app.gestures import _stub_matplotlib

                _stub_matplotlib()
            except Exception:
                pass
        checks.append(
            _check(
                f"Опционально {package}",
                _optional(module),
                module,
                hint,
            )
        )

    model_path = BASE_DIR / "models" / "hand_landmarker.task"
    bundled_model = resource_path("models", "hand_landmarker.task")
    checks.append(
        _check(
            "Модель жестов",
            model_path.exists() or bundled_model.exists(),
            str(model_path if model_path.exists() else bundled_model),
            "Скачайте hand_landmarker.task в models/.",
        )
    )

    if config.get("stt_local_model"):
        checks.append(
            _check(
                "faster-whisper",
                _optional("faster_whisper"),
                "локальная STT-модель настроена",
                "pip install -r requirements-optional.txt",
            )
        )

    try:
        from app.screen_assistant import find_tesseract

        tesseract = find_tesseract()
    except Exception:
        tesseract = shutil.which("tesseract")
    checks.append(
        _check(
            "Tesseract OCR",
            bool(tesseract),
            tesseract or "не найден; будет vision fallback",
            "Запустите scripts\\install.ps1 -WithOCR.",
        )
    )

    assistant_config = (
        config.get("screen_assistant")
        if isinstance(config.get("screen_assistant"), dict)
        else {}
    )
    privacy = (
        assistant_config.get("privacy")
        if isinstance(assistant_config.get("privacy"), dict)
        else {}
    )
    checks.append(
        _check(
            "Мини-ассистент экрана",
            bool(assistant_config.get("enabled", True)),
            "включён" if assistant_config.get("enabled", True) else "выключен",
            "screen_assistant.enabled = true в config.json.",
        )
    )
    checks.append(
        _check(
            "Groq Vision (объяснение экрана)",
            bool(groq_api_key)
            and bool(privacy.get("cloud_vision", True)),
            (
                "доступен"
                if groq_api_key
                else "нет GROQ_API_KEY"
            ),
            "Добавьте GROQ_API_KEY в .env.",
        )
    )

    try:
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        checks.append(_check("ffmpeg", bool(ffmpeg), ffmpeg))
    except Exception as error:
        checks.append(
            _check(
                "ffmpeg",
                bool(shutil.which("ffmpeg")),
                str(error),
                "pip install imageio-ffmpeg.",
            )
        )

    browser_root = Path.home() / "AppData" / "Local" / "ms-playwright"
    checks.append(
        _check(
            "Playwright Chromium",
            browser_root.exists() and any(browser_root.glob("chromium-*")),
            str(browser_root),
            "python -m playwright install chromium",
        )
    )

    if online:
        try:
            from app import proxy

            proxy.refresh()
        except Exception:
            pass
        if provider == "opencode":
            if opencode_api_key and not llm_local:
                if base_url_text:
                    models_url = (
                        base_url_text.rsplit("/chat/completions", 1)[0]
                        .rstrip("/")
                        + "/models"
                    )
                else:
                    models_url = "https://opencode.ai/inference/go/v1/models"
                checks.append(
                    _http_check(
                        "OpenCode API (онлайн)",
                        models_url,
                        {
                            "Authorization": f"Bearer {opencode_api_key}",
                            "User-Agent": (
                                "JARVIS/2.0 "
                                "(+https://github.com/Ahmadovabdullokh/JARVIS)"
                            ),
                            "x-opencode-session": "jarvis-doctor",
                        },
                        "Проверьте OPENCODE_API_KEY и доступ к сети.",
                    )
                )
        elif deepseek_api_key and not llm_local:
            llm_url = str(
                llm_config.get("base_url")
                or "https://api.deepseek.com/chat/completions"
            ).strip()
            models_url = (
                llm_url.rsplit("/chat/completions", 1)[0].rstrip("/")
                + "/models"
            )
            checks.append(
                _http_check(
                    "DeepSeek API (онлайн)",
                    models_url,
                    {
                        "Authorization": f"Bearer {deepseek_api_key}",
                    },
                    "Проверьте DEEPSEEK_API_KEY и доступ к сети.",
                )
            )
        if groq_api_key:
            checks.append(
                _http_check(
                    "Groq API (онлайн)",
                    "https://api.groq.com/openai/v1/models",
                    {"Authorization": f"Bearer {groq_api_key}"},
                    "Проверьте GROQ_API_KEY и доступ к сети.",
                )
            )

    return checks


def format_report(checks=None):
    checks = checks if checks is not None else run_checks()
    lines = ["JARVIS DIAGNOSTICS", "=" * 50]
    for item in checks:
        mark = "[OK]  " if item["ok"] else "[FAIL]"
        line = f"{mark} {item['name']}: {item['detail']}"
        if not item["ok"] and item["hint"]:
            line += f" | {item['hint']}"
        lines.append(line)
    failed = sum(1 for item in checks if not item["ok"])
    lines.append("=" * 50)
    lines.append(
        f"Итог: {len(checks) - failed} OK, {failed} требуют внимания."
    )
    return "\n".join(lines)


def main():
    online = "--online" in sys.argv[1:]
    checks = run_checks(online=online)
    print(format_report(checks))
    return 0 if all(item["ok"] for item in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
