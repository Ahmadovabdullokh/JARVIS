"""Профили пользователей JARVIS и первичная настройка.

Профиль хранится в ``config.json`` (``user_profiles`` + ``active_user_profile``)
и содержит имя пользователя, пол, обращение, пожелания к общению, стиль
и API-ключи выбранного пользователя. Модуль не зависит от остальных
модулей ``app``, чтобы его могли использовать и ``config``, и ``persona``.
"""

import re
import time
import uuid

DEFAULT_PROFILE_ID = "default"
GENDERS = ("male", "female", "unspecified")
STYLES = ("auto", "concise", "detailed", "friendly", "formal")

GENDER_LABELS = {
    "male": "Мужской",
    "female": "Женский",
    "unspecified": "Не указан",
}

STYLE_LABELS = {
    "auto": "Как у персонажа",
    "concise": "Коротко и по делу",
    "detailed": "Подробно",
    "friendly": "Тепло и дружелюбно",
    "formal": "Официально",
}

STYLE_INSTRUCTIONS = {
    "auto": "",
    "concise": "Отвечай коротко и по делу, без лишних подробностей.",
    "detailed": "Давай более подробные и обстоятельные ответы.",
    "friendly": "Общайся тепло, дружелюбно и поддерживающе.",
    "formal": "Держи официальный, вежливый и сдержанный тон.",
}

AUTO_ADDRESS = {
    "male": "сэр",
    "female": "госпожа",
}

_MALE_ALIASES = {
    "male",
    "m",
    "man",
    "мужской",
    "муж",
    "мужчина",
    "парень",
}
_FEMALE_ALIASES = {
    "female",
    "f",
    "woman",
    "женский",
    "женщина",
    "девушка",
}
_STYLE_ALIASES = {
    "short": "concise",
    "brief": "concise",
    "кратко": "concise",
    "full": "detailed",
    "подробно": "detailed",
    "warm": "friendly",
    "дружелюбно": "friendly",
    "strict": "formal",
    "официально": "formal",
    "default": "auto",
    "персонаж": "auto",
}


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _clean_line(value, limit=80):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit].strip()


def _clean_text(value, limit=800):
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n")).strip()
    return text[:limit].strip()


def normalize_gender(value):
    text = str(value or "").strip().lower()
    if text in _MALE_ALIASES:
        return "male"
    if text in _FEMALE_ALIASES:
        return "female"
    return "unspecified"


def normalize_style(value):
    text = str(value or "").strip().lower()
    if text in STYLES:
        return text
    return _STYLE_ALIASES.get(text, "auto")


def auto_address(gender, addresses=None):
    """Авто-обращение: по полу и (если задано) карте персонажа."""

    gender = normalize_gender(gender)
    mapping = _as_dict(addresses)
    if mapping:
        value = _clean_line(mapping.get(gender), 40)
        if value:
            return value
    return AUTO_ADDRESS.get(gender, "")


def resolve_address(profile, fallback="", addresses=None):
    """Итоговое обращение: своё → по полу/персонажу → обращение персонажа.

    ``addresses`` — карта вида ``{"male": ..., "female": ...,
    "unspecified": ...}`` для выбранного персонажа. Без неё используется
    общий набор ``AUTO_ADDRESS`` (JARVIS-совместимость).
    """

    profile = _as_dict(profile)
    custom = _clean_line(profile.get("address"), 40)
    if custom:
        return custom
    auto = auto_address(profile.get("gender"), addresses)
    if auto:
        return auto
    fallback = _clean_line(fallback, 40)
    return fallback or "сэр"


def mask_secret(value):
    value = str(value or "").strip()
    if not value:
        return ""
    if len(value) <= 4:
        return "••••"
    return "••••" + value[-4:]


def normalize_profile(raw, profile_id=None):
    raw = _as_dict(raw)
    keys = _as_dict(raw.get("api_keys"))
    profile_id = (
        _clean_line(profile_id or raw.get("id"), 64) or DEFAULT_PROFILE_ID
    )
    return {
        "id": profile_id,
        "title": _clean_line(raw.get("title"), 80),
        "user_name": _clean_line(raw.get("user_name"), 80),
        "gender": normalize_gender(raw.get("gender")),
        "address": _clean_line(raw.get("address"), 40),
        "preferences": _clean_text(raw.get("preferences"), 800),
        "style": normalize_style(raw.get("style")),
        "onboarding_completed": bool(raw.get("onboarding_completed", False)),
        "api_keys": {
            "deepseek": _clean_line(
                keys.get("deepseek") or raw.get("deepseek_api_key"), 256
            ),
            "groq": _clean_line(
                keys.get("groq") or raw.get("groq_api_key"), 256
            ),
            "opencode": _clean_line(
                keys.get("opencode") or raw.get("opencode_api_key"), 256
            ),
        },
        "created_at": float(raw.get("created_at") or 0.0),
        "updated_at": float(raw.get("updated_at") or 0.0),
    }


def get_user_profiles(config):
    raw = _as_dict(_as_dict(config).get("user_profiles"))
    profiles = {}
    for key, value in raw.items():
        if not isinstance(value, dict):
            continue
        profile_id = _clean_line(key, 64) or DEFAULT_PROFILE_ID
        profiles[profile_id] = normalize_profile(value, profile_id)
    return profiles


def get_active_profile_id(config):
    config = _as_dict(config)
    profiles = get_user_profiles(config)
    raw_id = _clean_line(config.get("active_user_profile"), 64)
    if raw_id and raw_id in profiles:
        return raw_id
    if DEFAULT_PROFILE_ID in profiles:
        return DEFAULT_PROFILE_ID
    if profiles:
        return sorted(profiles)[0]
    return DEFAULT_PROFILE_ID


def get_active_profile(config):
    profiles = get_user_profiles(config)
    active = get_active_profile_id(config)
    if active in profiles:
        return profiles[active]
    return normalize_profile({}, DEFAULT_PROFILE_ID)


def onboarding_required(config):
    profiles = get_user_profiles(config)
    if not profiles:
        return True
    active = get_active_profile_id(config)
    profile = profiles.get(active)
    return not bool(profile and profile.get("onboarding_completed"))


def active_api_key(config, provider):
    profile = get_active_profile(config)
    return str(
        _as_dict(profile.get("api_keys")).get(str(provider or "").lower())
        or ""
    ).strip()


def _new_profile_id(profiles):
    for _ in range(20):
        candidate = "profile_" + uuid.uuid4().hex[:8]
        if candidate not in profiles:
            return candidate
    return "profile_" + str(int(time.time() * 1000))


def save_profile(
    config,
    payload,
    profile_id=None,
    *,
    create_new=False,
    complete=False,
    activate=True,
):
    """Создаёт/обновляет профиль и возвращает его id.

    Ключи API не затираются пустыми полями: пустое значение означает
    «оставить как есть», для очистки есть флаги ``clear_*_api_key``.
    """

    if not isinstance(config, dict):
        raise ValueError("Некорректная конфигурация.")
    payload = _as_dict(payload)
    profiles = get_user_profiles(config)

    if create_new:
        target_id = _new_profile_id(profiles)
        existing = normalize_profile({}, target_id)
        existing["title"] = f"Профиль {len(profiles) + 1}"
    else:
        target_id = _clean_line(
            profile_id
            or payload.get("profile_id")
            or payload.get("id")
            or get_active_profile_id(config),
            64,
        )
        if not target_id:
            target_id = DEFAULT_PROFILE_ID
        existing = profiles.get(target_id) or normalize_profile(
            {}, target_id
        )
        if target_id == DEFAULT_PROFILE_ID and not existing.get("title"):
            existing["title"] = "Основной профиль"

    merged = dict(existing)
    for key in (
        "title",
        "user_name",
        "gender",
        "address",
        "preferences",
        "style",
    ):
        if key in payload and payload.get(key) is not None:
            merged[key] = payload.get(key)

    keys = dict(_as_dict(existing.get("api_keys")))
    for provider in ("deepseek", "groq", "opencode"):
        if payload.get(f"clear_{provider}_api_key"):
            keys[provider] = ""
        new_key = str(payload.get(f"{provider}_api_key") or "").strip()
        if new_key:
            keys[provider] = new_key
    merged["api_keys"] = keys

    if complete:
        merged["onboarding_completed"] = True
    elif "onboarding_completed" in payload:
        merged["onboarding_completed"] = bool(
            payload.get("onboarding_completed")
        )
    else:
        merged["onboarding_completed"] = bool(
            existing.get("onboarding_completed", False)
        )

    now = time.time()
    merged["created_at"] = existing.get("created_at") or now
    merged["updated_at"] = now

    normalized = normalize_profile(merged, target_id)
    if not normalized["title"]:
        normalized["title"] = (
            "Основной профиль"
            if target_id == DEFAULT_PROFILE_ID
            else f"Профиль {len(profiles) + 1}"
        )

    profiles[target_id] = normalized
    config["user_profiles"] = profiles
    if activate or not config.get("active_user_profile"):
        config["active_user_profile"] = target_id
    return target_id


def set_active_profile(config, profile_id):
    if not isinstance(config, dict):
        raise ValueError("Некорректная конфигурация.")
    profile_id = _clean_line(profile_id, 64)
    profiles = get_user_profiles(config)
    if profile_id not in profiles:
        raise ValueError(f"Профиль «{profile_id}» не найден.")
    config["user_profiles"] = profiles
    config["active_user_profile"] = profile_id
    return profiles[profile_id]


def delete_profile(config, profile_id):
    if not isinstance(config, dict):
        raise ValueError("Некорректная конфигурация.")
    profile_id = _clean_line(profile_id, 64)
    profiles = get_user_profiles(config)
    if profile_id not in profiles:
        raise ValueError(f"Профиль «{profile_id}» не найден.")
    if len(profiles) <= 1:
        raise ValueError("Нельзя удалить единственный профиль.")
    was_active = get_active_profile_id(config) == profile_id
    del profiles[profile_id]
    config["user_profiles"] = profiles
    if was_active or config.get("active_user_profile") == profile_id:
        new_active = (
            DEFAULT_PROFILE_ID
            if DEFAULT_PROFILE_ID in profiles
            else sorted(profiles)[0]
        )
        config["active_user_profile"] = new_active
    return get_active_profile_id(config)


def complete_onboarding(config, payload=None):
    payload = _as_dict(payload)
    create_new = bool(
        payload.get("new_profile") or payload.get("create_new")
    )
    return save_profile(
        config,
        payload,
        create_new=create_new,
        complete=True,
        activate=True,
    )


def public_profile(
    raw, fallback_address="", resolved_keys=None, addresses=None
):
    profile = normalize_profile(raw, _as_dict(raw).get("id"))
    title = (
        profile["title"]
        or profile["user_name"]
        or (
            "Основной профиль"
            if profile["id"] == DEFAULT_PROFILE_ID
            else profile["id"]
        )
    )
    resolved_keys = _as_dict(resolved_keys)
    keys_public = {}
    for provider in ("deepseek", "groq", "opencode"):
        value = resolved_keys.get(provider)
        if value is None:
            value = _as_dict(profile.get("api_keys")).get(provider, "")
        value = str(value or "").strip()
        keys_public[provider] = {
            "configured": bool(value),
            "masked": mask_secret(value),
        }
    return {
        "id": profile["id"],
        "title": title,
        "user_name": profile["user_name"],
        "gender": profile["gender"],
        "gender_label": GENDER_LABELS.get(
            profile["gender"], GENDER_LABELS["unspecified"]
        ),
        "address": profile["address"],
        "auto_address": auto_address(profile["gender"], addresses),
        "effective_address": resolve_address(
            profile, fallback_address, addresses=addresses
        ),
        "preferences": profile["preferences"],
        "style": profile["style"],
        "style_label": STYLE_LABELS.get(
            profile["style"], STYLE_LABELS["auto"]
        ),
        "onboarding_completed": profile["onboarding_completed"],
        "api_keys": keys_public,
        "created_at": profile["created_at"],
        "updated_at": profile["updated_at"],
    }
