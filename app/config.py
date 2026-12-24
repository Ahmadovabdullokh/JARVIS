"""Загрузка, нормализация и сохранение конфигурации.

Раньше разбор config.json был размазан между app/main.py и launcher.py.
Теперь это единственный источник правды: загрузка с fallback на
config.example.json, мягкая валидация, атомарная запись и типизированные
секции для остальных модулей.
"""

import copy
import json
import os
from pathlib import Path

from app import persona, user_profiles
from app.paths import (
    BASE_DIR,
    CONFIG_DIR,
    CONFIG_FILE,
    EXAMPLE_CONFIG_FILE,
)

CHAT_MODES = ("chat", "tasks", "code")
AUTONOMY_LEVELS = ("safe", "balanced", "full")
CODE_BACKENDS = ("auto", "cli", "vscode", "deepseek")
PROVIDERS = ("deepseek", "groq", "ollama", "opencode")

DEFAULT_CONFIG = {
    "language": "ru",
    "active_profile": "default",
    "profiles": {},
    "active_user_profile": "default",
    "user_profiles": {},
    "plugins": {
        "enabled": True,
        "dir": "",
        "disabled": [],
        "allowed_permissions": [],
    },
    "require_wake_word": False,
    "transcript_preview": False,
    "speak_text": True,
    "voice_barge_in": False,
    "tts_output_device": "",
    "tts_stream_sentences": True,
    "chat_mode": "tasks",
    "memory_size": 50,
    "camera": {
        "enabled": False,
        "source": "pc",
        "index": 0,
        "url": "",
        "width": 640,
        "height": 480,
        "fps": 30,
        "stream_fps": 30,
        "analyze_fps": 18,
        "jpeg_quality": 88,
        "mirror": True,
        "max_clients": 4,
        "backend": "auto",
        "fourcc": "MJPG",
        "quality": "quality",
        "sharpness": 0.5,
        "upscale": False,
        "background": True,
        "immersive": True,
        "fit": "cover",
    },
    "gestures": {
        "enabled": False,
        "num_hands": 2,
        "min_detection_confidence": 0.7,
        "min_tracking_confidence": 0.7,
        "stability_frames": 2,
        "cooldown_ms": 650,
        "speak_actions": True,
        "mirror": True,
        "profile": "marvel",
        "detection_width": 320,
        "pointer": {
            "enabled": True,
            "smoothing": 0.55,
            "dead_zone": 0.008,
            "sensitivity": 1.15,
            "click_cooldown_ms": 350,
            "arm_ms": 200,
            "scroll_speed": 3,
            "optical_flow": True,
            "grab_windows": True,
        },
        "dynamic": {
            "swipe_distance": 0.17,
            "window_ms": 450,
            "circle_min_angle": 300,
            "push_pull_ratio": 0.25,
        },
        "two_hands": {
            "enabled": True,
            "zoom_ratio": 0.12,
            "rotate_degrees": 18,
        },
        "profiles": {},
        "actions": {},
    },
    "tts_offline_fallback": True,
    "agent": {
        "autonomy": "balanced",
        "max_iterations": 12,
        "max_tokens": 3000,
        "tool_result_limit": 16000,
        "tool_timeout_seconds": 120,
        "max_tools_per_request": 100,
        "code_tools_per_request": 28,
        "category_planning": True,
    },
    "safety": {
        "autonomy": "balanced",
        "confirm_destructive": True,
        "dry_run": False,
        "taint_tracking": True,
    },
    "code": {
        "enabled": True,
        "backend": "deepseek",
        "model": "",
        "project": "",
        "max_iterations": 80,
        "max_tokens": 8000,
        "parallel_tool_calls": True,
        "compact_max_chars": 24000,
        "timeout": 900,
        "fallback": True,
        "autopilot": True,
        "verify_tests": True,
        "allow_outside_project": False,
        "allow_git_write": False,
    },
    "llm": {
        "provider": "deepseek",
        "model": "deepseek-chat",
        "max_retries": 2,
        "retry_backoff": 0.8,
        "parallel_tool_calls": False,
        "request_timeout": 180,
        "session_history": 20,
    },
    "screen_assistant": {
        "enabled": True,
        "show_on_start": True,
        "hotkey": "<ctrl>+<alt>+s",
        "hotkey_translate": "<ctrl>+<alt>+t",
        "hotkey_explain": "<ctrl>+<alt>+e",
        "hotkey_page": "<ctrl>+<alt>+p",
        "width": 420,
        "height": 620,
        "button_size": 64,
        "opacity": 1.0,
        "always_on_top": True,
        "remember_position": True,
        "hide_on_fullscreen": True,
        "target_language": "ru",
        "ocr_languages": "rus+eng",
        "tesseract_path": "",
        "tessdata_path": "",
        "translate_engine": "auto",
        "explain_engine": "auto",
        "max_screenshot_side": 1600,
        "screenshot_quality": 80,
        "cache_ttl_seconds": 604800,
        "agent_actions": True,
        "page": {
            "allow_clipboard": True,
            "uia_timeout_seconds": 3.0,
            "max_chars": 200000,
            "chunk_chars": 3000,
            "fetch_public_url": True,
            "playwright": "auto",
        },
        "privacy": {
            "cloud_vision": True,
            "store_screenshots": False,
            "store_results": False,
        },
    },
    "chess": {
        "engine_path": "",
        "move_time": 1.0,
        "skill_level": 20,
        "opponent_timeout": 180,
    },
}


def _as_dict(value):
    return value if isinstance(value, dict) else {}


_KEYRING_SERVICE = "jarvis"
_KEYRING_CACHE: dict[str, str] = {}


def _keyring_secret(name):
    """Читает секрет из системного хранилища (keyring), если он там есть.

    Ключи можно положить командой:
        python -c "import keyring; keyring.set_password('jarvis', 'deepseek_api_key', 'sk-...')"
    .env и config.json продолжают работать как раньше — keyring
    используется только как дополнительный fallback.
    """

    if name in _KEYRING_CACHE:
        return _KEYRING_CACHE[name]
    value = ""
    try:
        import keyring

        value = str(keyring.get_password(_KEYRING_SERVICE, name) or "")
    except Exception:
        value = ""
    _KEYRING_CACHE[name] = value
    return value


def load_config(dotenv_loader=None, validate=True):
    """Читает config.json, при отсутствии — config.example.json.

    dotenv_loader передаётся явно, чтобы тесты могли подменять
    app.main.load_dotenv и проверять override.
    """

    loader = dotenv_loader
    if loader is None:
        try:
            from dotenv import load_dotenv as loader
        except ImportError:
            loader = None

    if loader is not None:
        loader(BASE_DIR / ".env", override=True)

    config_path = CONFIG_FILE if CONFIG_FILE.exists() else EXAMPLE_CONFIG_FILE
    if not config_path.exists():
        raise FileNotFoundError(
            "Не найден файл конфигурации.\n"
            f"Проверь наличие:\n{CONFIG_FILE}\nили\n{EXAMPLE_CONFIG_FILE}"
        )

    with config_path.open("r", encoding="utf-8") as file:
        config = json.load(file)

    if not isinstance(config, dict):
        raise ValueError("Конфигурация должна содержать JSON-объект.")

    if validate:
        warnings = validate_config(config)
        if warnings:
            from app.logging import get_logger

            logger = get_logger(__name__)
            for warning in warnings:
                logger.warning("config: %s", warning)

    return config


def read_config_file(path=None):
    """Читает конфиг без выброса исключений (для UI и диагностики)."""

    target = Path(path) if path else (
        CONFIG_FILE if CONFIG_FILE.exists() else EXAMPLE_CONFIG_FILE
    )
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(config):
    """Атомарно пишет config.json, не оставляя полузаписанных файлов."""

    if not isinstance(config, dict):
        raise ValueError("Конфигурация должна быть JSON-объектом.")
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    temp = CONFIG_FILE.with_suffix(".tmp")
    temp.write_text(
        json.dumps(config, ensure_ascii=False, indent=4),
        encoding="utf-8",
    )
    temp.replace(CONFIG_FILE)
    return CONFIG_FILE


def _deep_merge(base, override):
    """Рекурсивно сливает override в base, возвращая новый словарь."""

    result = dict(base)
    for key, value in override.items():
        if (
            isinstance(value, dict)
            and isinstance(result.get(key), dict)
        ):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def get_profiles(config):
    profiles = _as_dict(_as_dict(config).get("profiles"))
    return profiles


def get_active_profile(config):
    name = str(_as_dict(config).get("active_profile") or "default").strip()
    return name or "default"


def profile_names(config):
    return sorted(get_profiles(config).keys())


def apply_profile(config, name):
    """Возвращает копию конфига с наложенным профилем ``name``.

    Профиль — частичный набор настроек (например, persona, tts, safety),
    который перекрывает базовый конфиг. Неизвестный профиль — no-op.
    """

    config = _as_dict(config)
    name = str(name or "").strip()
    profile = get_profiles(config).get(name)
    if not isinstance(profile, dict):
        return dict(config)
    merged = _deep_merge(config, profile)
    merged["active_profile"] = name
    return merged


def get_screen_assistant_config(config):
    """Возвращает секцию screen_assistant с дефолтами."""

    base = copy.deepcopy(DEFAULT_CONFIG["screen_assistant"])
    override = _as_dict(_as_dict(config).get("screen_assistant"))
    merged = _deep_merge(base, override)
    merged["width"] = max(360, int(merged.get("width", 420)))
    merged["height"] = max(480, int(merged.get("height", 620)))
    merged["button_size"] = max(40, min(96, int(merged.get("button_size", 64))))
    merged["opacity"] = max(0.35, min(1.0, float(merged.get("opacity", 1.0))))
    merged["max_screenshot_side"] = max(
        640, int(merged.get("max_screenshot_side", 1600))
    )
    merged["screenshot_quality"] = max(
        30, min(95, int(merged.get("screenshot_quality", 80)))
    )
    page = _as_dict(merged.get("page"))
    page["max_chars"] = max(5000, int(page.get("max_chars", 200000)))
    page["chunk_chars"] = max(800, int(page.get("chunk_chars", 3000)))
    page["uia_timeout_seconds"] = max(
        0.5, float(page.get("uia_timeout_seconds", 3.0))
    )
    merged["page"] = page
    merged["privacy"] = _as_dict(merged.get("privacy"))
    return merged


def save_screen_assistant_config(updates):
    """Сохраняет только известные ключи screen_assistant."""

    config = read_config_file()
    if not config:
        config = {}
    section = _as_dict(config.get("screen_assistant"))
    section = _deep_merge(section, _as_dict(updates))
    config["screen_assistant"] = section
    save_config(config)
    return get_screen_assistant_config(config)


def validate_config(config):
    """Мягкая проверка типов и диапазонов. Возвращает список замечаний."""

    warnings = []
    if not isinstance(config, dict):
        return ["Конфигурация должна быть JSON-объектом."]

    def check_type(section, key, expected, label=None):
        container = _as_dict(config.get(section)) if section else config
        if key not in container:
            return
        value = container.get(key)
        if expected is float and isinstance(value, int) and not isinstance(
            value, bool
        ):
            return
        if not isinstance(value, expected) or (
            expected is int and isinstance(value, bool)
        ):
            name = label or (f"{section}.{key}" if section else key)
            warnings.append(
                f"{name}: ожидался {expected.__name__}, "
                f"получено {type(value).__name__}."
            )

    check_type(None, "require_wake_word", bool)
    check_type(None, "transcript_preview", bool)
    check_type(None, "speak_text", bool)
    check_type(None, "memory_size", int)
    check_type(None, "max_speech_seconds", float)
    check_type(None, "silence_duration", float)

    agent = _as_dict(config.get("agent"))
    if agent.get("autonomy") not in (None, *AUTONOMY_LEVELS):
        warnings.append(
            "agent.autonomy: допустимо safe, balanced или full."
        )
    for key in ("max_iterations", "max_tokens", "tool_timeout_seconds"):
        check_type("agent", key, int)

    safety = _as_dict(config.get("safety"))
    if safety.get("autonomy") not in (None, *AUTONOMY_LEVELS):
        warnings.append(
            "safety.autonomy: допустимо safe, balanced или full."
        )
    for key in ("confirm_destructive", "dry_run", "taint_tracking"):
        check_type("safety", key, bool)

    llm = _as_dict(config.get("llm"))
    provider = str(
        llm.get("provider") or config.get("llm_provider") or "deepseek"
    ).strip().lower()
    provider = {
        "deep-seek": "deepseek",
        "deepseek-ai": "deepseek",
        "open-code": "opencode",
        "opencode-go": "opencode",
        "opencode_go": "opencode",
    }.get(provider, provider)
    if provider not in PROVIDERS:
        warnings.append(
            f"llm.provider: неизвестный провайдер {provider!r}; "
            "будет использован deepseek."
        )
    check_type("llm", "request_timeout", int)
    check_type("llm", "max_retries", int)

    code = _as_dict(config.get("code"))
    backend = str(code.get("backend") or "deepseek").lower()
    if backend not in CODE_BACKENDS:
        warnings.append(
            f"code.backend: неизвестный backend {backend!r}; "
            "будет использован deepseek."
        )

    tools = _as_dict(config.get("tools"))
    for key in ("enabled_categories", "disabled_tools"):
        if key in tools and not isinstance(tools.get(key), list):
            warnings.append(f"tools.{key}: ожидался список.")

    assistant = _as_dict(config.get("screen_assistant"))
    for key in (
        "enabled",
        "show_on_start",
        "always_on_top",
        "remember_position",
        "hide_on_fullscreen",
        "agent_actions",
    ):
        if key in assistant and not isinstance(assistant.get(key), bool):
            warnings.append(
                f"screen_assistant.{key}: ожидался bool."
            )
    for key in ("width", "height", "button_size"):
        if key in assistant and (
            not isinstance(assistant.get(key), int)
            or isinstance(assistant.get(key), bool)
        ):
            warnings.append(
                f"screen_assistant.{key}: ожидалось целое число."
            )
    if "opacity" in assistant:
        try:
            float(assistant.get("opacity"))
        except (TypeError, ValueError):
            warnings.append(
                "screen_assistant.opacity: ожидалось число 0..1."
            )
    for key in ("hotkey", "hotkey_translate", "hotkey_explain", "hotkey_page"):
        if key in assistant and not isinstance(assistant.get(key), str):
            warnings.append(
                f"screen_assistant.{key}: ожидалась строка."
            )
    if "page" in assistant and not isinstance(assistant.get("page"), dict):
        warnings.append("screen_assistant.page: ожидался объект.")
    if "privacy" in assistant and not isinstance(
        assistant.get("privacy"), dict
    ):
        warnings.append("screen_assistant.privacy: ожидался объект.")

    return warnings


def get_groq_config(config: dict) -> dict:
    """Настройки Groq: ключ, STT, VAD и vision-модель."""

    config = _as_dict(config)
    groq = _as_dict(config.get("groq"))

    api_key = (
        user_profiles.active_api_key(config, "groq")
        or groq.get("api_key")
        or config.get("groq_api_key")
        or os.getenv("GROQ_API_KEY")
        or _keyring_secret("groq_api_key")
        or ""
    )

    model = (
        groq.get("model")
        or config.get("llm_model")
        or "openai/gpt-oss-120b"
    )

    vision_model = (
        groq.get("vision_model")
        or config.get("vision_model")
        or "qwen/qwen3.8-27b"
    )

    stt_model = (
        groq.get("stt_model")
        or config.get("stt_model")
        or config.get("groq_model")
        or "whisper-large-v3"
    )

    stt_prompt = (
        groq.get("stt_prompt")
        or config.get("stt_prompt")
        or "Джарвис, открой браузер. Джарвис, статус систем."
    )

    enabled = groq.get("enabled", config.get("llm_enabled", True))

    return {
        "api_key": api_key,
        "model": model,
        "vision_model": vision_model,
        "stt_model": stt_model,
        "stt_prompt": stt_prompt,
        "enabled": bool(enabled),
        "sample_rate": int(
            groq.get("sample_rate", config.get("audio_sample_rate", 16000))
        ),
        "silence_threshold": float(
            groq.get(
                "silence_threshold",
                config.get("silence_threshold", 0.005),
            )
        ),
        "min_speech_seconds": float(
            groq.get(
                "min_speech_seconds",
                config.get("min_speech_seconds", 0.25),
            )
        ),
        "max_speech_seconds": float(
            groq.get(
                "max_speech_seconds",
                config.get("max_speech_seconds", 12.0),
            )
        ),
        "silence_duration": float(
            groq.get(
                "silence_duration",
                config.get("silence_duration", 0.7),
            )
        ),
        "initial_silence_seconds": float(
            groq.get(
                "initial_silence_seconds",
                config.get("initial_silence_seconds", 1.2),
            )
        ),
        "noise_adapt_k": float(
            groq.get(
                "noise_adapt_k",
                config.get("stt_noise_adapt_k", 3.0),
            )
        ),
        "noise_max_ratio": float(
            groq.get(
                "noise_max_ratio",
                config.get("stt_noise_max_ratio", 8.0),
            )
        ),
        "language": str(
            groq.get("language", config.get("stt_language", "ru"))
        ),
    }


def get_llm_config(config: dict) -> dict:
    """Настройки языковой модели (по умолчанию DeepSeek)."""

    config = _as_dict(config)
    llm = _as_dict(config.get("llm"))
    deepseek = _as_dict(config.get("deepseek"))

    provider = str(
        llm.get("provider") or config.get("llm_provider") or "deepseek"
    ).strip().lower()
    provider = {
        "deep-seek": "deepseek",
        "deepseek-ai": "deepseek",
        "open-code": "opencode",
        "opencode-go": "opencode",
        "opencode_go": "opencode",
    }.get(provider, provider)

    profile_deepseek = user_profiles.active_api_key(config, "deepseek")
    profile_groq = user_profiles.active_api_key(config, "groq")

    if provider == "deepseek":
        api_key = (
            profile_deepseek
            or llm.get("api_key")
            or deepseek.get("api_key")
            or config.get("deepseek_api_key")
            or os.getenv("DEEPSEEK_API_KEY")
            or os.getenv("LLM_API_KEY")
            or _keyring_secret("deepseek_api_key")
            or ""
        )
        model = (
            llm.get("model")
            or deepseek.get("model")
            or config.get("deepseek_model")
            or "deepseek-chat"
        )
        base_url = llm.get("base_url") or deepseek.get("base_url") or ""
    elif provider == "groq":
        api_key = (
            profile_groq
            or llm.get("api_key")
            or config.get("groq_api_key")
            or os.getenv("GROQ_API_KEY")
            or _keyring_secret("groq_api_key")
            or ""
        )
        model = (
            llm.get("model")
            or config.get("llm_model")
            or "openai/gpt-oss-120b"
        )
        base_url = str(llm.get("base_url") or "")
    elif provider == "ollama":
        api_key = str(llm.get("api_key") or "")
        model = llm.get("model") or config.get("llm_model") or "qwen2.5:7b"
        base_url = (
            llm.get("base_url")
            or "http://localhost:11434/v1/chat/completions"
        )
    elif provider == "opencode":
        api_key = (
            user_profiles.active_api_key(config, "opencode")
            or llm.get("api_key")
            or config.get("opencode_api_key")
            or os.getenv("OPENCODE_API_KEY")
            or _keyring_secret("opencode_api_key")
            or ""
        )
        # В шаблоне config.json модель по умолчанию — deepseek-chat;
        # при переключении провайдера на opencode она не подходит.
        raw_model = str(llm.get("model") or "").strip()
        if raw_model == "deepseek-chat":
            raw_model = ""
        model = (
            raw_model
            or str(config.get("opencode_model") or "").strip()
            or "beam-contributor"
        )
        base_url = str(llm.get("base_url") or "")
    else:
        api_key = (
            user_profiles.active_api_key(config, provider)
            or llm.get("api_key")
            or os.getenv("LLM_API_KEY")
            or ""
        )
        model = llm.get("model") or config.get("llm_model") or ""
        base_url = str(llm.get("base_url") or "")

    fallback_base_url = str(llm.get("fallback_base_url") or "").strip()
    fallback_model = str(llm.get("fallback_model") or "").strip()
    fallback_api_key = str(llm.get("fallback_api_key") or "").strip()

    # Резервный Groq-эндпоинт без отдельного ключа должен брать
    # GROQ_API_KEY: иначе каждый переход на fallback даёт 401.
    if (
        fallback_base_url
        and not fallback_api_key
        and "api.groq.com" in fallback_base_url
    ):
        fallback_api_key = str(
            profile_groq
            or config.get("groq_api_key")
            or os.getenv("GROQ_API_KEY")
            or ""
        )

    if (
        provider == "deepseek"
        and not fallback_base_url
        and llm.get("auto_fallback", True)
    ):
        groq_key = (
            profile_groq
            or config.get("groq_api_key")
            or os.getenv("GROQ_API_KEY")
            or ""
        )
        if groq_key:
            fallback_base_url = (
                "https://api.groq.com/openai/v1/chat/completions"
            )
            fallback_model = (
                llm.get("auto_fallback_model") or "openai/gpt-oss-120b"
            )
            fallback_api_key = str(groq_key)

    return {
        "provider": provider,
        "api_key": str(api_key or "").strip(),
        "model": str(model or "").strip(),
        "base_url": str(base_url or "").strip(),
        "fallback_base_url": fallback_base_url,
        "fallback_model": fallback_model,
        "fallback_api_key": fallback_api_key,
        "enabled": bool(llm.get("enabled", config.get("use_llm", True))),
        "max_retries": int(llm.get("max_retries", 2)),
        "retry_backoff": float(llm.get("retry_backoff", 0.8)),
        "parallel_tool_calls": bool(llm.get("parallel_tool_calls", False)),
        "session_history": int(
            llm.get("session_history", config.get("llm_history_size", 20))
        ),
        "request_timeout": int(llm.get("request_timeout", 180)),
    }


def get_chess_config(config: dict) -> dict:
    """Настройки шахматного агента (движок Stockfish, время на ход)."""

    config = _as_dict(config)
    chess = _as_dict(config.get("chess"))
    raw_skill = chess.get("skill_level")
    try:
        skill = (
            max(0, min(20, int(raw_skill)))
            if raw_skill not in (None, "")
            else None
        )
    except (TypeError, ValueError):
        skill = None
    try:
        move_time = max(0.1, float(chess.get("move_time", 1.0)))
    except (TypeError, ValueError):
        move_time = 1.0
    try:
        opponent_timeout = max(
            10.0, float(chess.get("opponent_timeout", 180.0))
        )
    except (TypeError, ValueError):
        opponent_timeout = 180.0
    return {
        "engine_path": str(chess.get("engine_path") or "").strip(),
        "move_time": move_time,
        "skill_level": skill,
        "opponent_timeout": opponent_timeout,
    }


def get_code_llm_config(config: dict) -> dict:
    """Настройки LLM для режима кода.

    Отличается от ``get_llm_config`` только моделью: если задана
    ``code.model``, режим кода работает через отдельный LLMClient с этой
    моделью (тот же провайдер, ключ, эндпоинт и резервная модель).
    """

    llm_config = get_llm_config(config)
    code = _as_dict(_as_dict(config).get("code"))
    model = str(code.get("model") or "").strip()
    if model:
        llm_config["model"] = model
    return llm_config


def get_tts_config(config: dict) -> dict:
    """Настройки синтеза речи, совместимые с конструктором TTS."""

    config = _as_dict(config)
    tts = _as_dict(config.get("tts"))

    voice = str(
        tts.get(
            "voice",
            config.get("tts_voice", "en-US-BrianMultilingualNeural"),
        )
    )

    voices = tts.get("voices") or config.get("tts_voices") or []
    if not isinstance(voices, list):
        voices = []

    device = tts.get(
        "output_device",
        config.get("tts_output_device", ""),
    )

    fallback = tts.get("fallback_voices")
    if not isinstance(fallback, list):
        fallback = None

    return {
        "rate": int(tts.get("rate", config.get("tts_rate", 175))),
        "voice": voice,
        "pitch": str(tts.get("pitch", config.get("tts_pitch", "-12Hz"))),
        "voices": [str(item) for item in voices],
        "fallback_voices": (
            [str(item) for item in fallback] if fallback is not None else None
        ),
        "gender": str(tts.get("gender", "male") or "male"),
        "output_device": str(device or "").strip() or None,
        "stream_sentences": bool(
            tts.get(
                "stream_sentences",
                config.get("tts_stream_sentences", True),
            )
        ),
    }


def get_persona_config(config: dict) -> dict:
    return persona.normalize_config(config)


def get_wake_config(config: dict) -> dict:
    config = _as_dict(config)
    wake_words = config.get("wake_words") or [
        "джарвис",
        "jarvis",
        "джарвиз",
        "дарвис",
    ]

    if not isinstance(wake_words, list):
        wake_words = ["джарвис"]

    return {
        "enabled": bool(
            config.get(
                "require_wake_word",
                config.get("hot_phrase_enabled", False),
            )
        ),
        "wake_words": [
            str(word).strip() for word in wake_words if str(word).strip()
        ],
        "cooldown": float(config.get("wake_word_cooldown", 1.5)),
        "ack": str(config.get("wake_ack", "")).strip(),
        "follow_up_seconds": float(config.get("follow_up_seconds", 8.0)),
    }


def get_code_config(config: dict) -> dict:
    config = _as_dict(config)
    return _as_dict(config.get("code"))


def get_code_backend(config: dict) -> str:
    backend = str(
        get_code_config(config).get("backend", "deepseek")
    ).strip().lower()
    aliases = {
        "deep-seek": "deepseek",
        "agent": "deepseek",
        "llm": "deepseek",
        "copilot": "auto",
    }
    backend = aliases.get(backend, backend)
    return backend if backend in CODE_BACKENDS else "deepseek"


def code_backend_uses_copilot(config: dict) -> bool:
    return get_code_backend(config) in {"auto", "cli", "vscode"}
