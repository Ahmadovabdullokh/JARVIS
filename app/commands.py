import contextlib
import contextvars
import datetime
import re

from app import characters, persona

# Активный персонаж для локальных команд. main.process_command выставляет
# его через persona_context, чтобы «кто ты», «привет» и работа с памятью
# отвечали в характере выбранного персонажа, а не всегда голосом JARVIS.
_ACTIVE_PERSONA = contextvars.ContextVar("jarvis_command_persona", default=None)


@contextlib.contextmanager
def persona_context(config):
    token = _ACTIVE_PERSONA.set(config)
    try:
        yield
    finally:
        _ACTIVE_PERSONA.reset(token)


def _current_persona():
    raw = _ACTIVE_PERSONA.get()
    if raw is None:
        raw = {"persona": {}}
    resolved = persona.normalize_config(raw)
    character = characters.get_character(resolved["character"])
    return resolved, character


def normalize_command(text: str) -> str:
    if not text:
        return ""

    text = text.lower().strip()
    text = re.sub(r"[^\w\s\-]", " ", text, flags=re.UNICODE)
    text = re.sub(r"\s+", " ", text)

    return text.strip()


def _time_answer(address):
    now = datetime.datetime.now()
    return f"Сейчас {now.hour:02d}:{now.minute:02d}, {address}."


def _date_answer(address):
    now = datetime.datetime.now()
    weekdays = (
        "понедельник",
        "вторник",
        "среда",
        "четверг",
        "пятница",
        "суббота",
        "воскресенье",
    )
    return (
        f"Сегодня {now.day:02d}.{now.month:02d}.{now.year}, "
        f"{weekdays[now.weekday()]}, {address}."
    )


def handle_command(text: str, memory=None):
    raw_text = str(text or "").strip()
    text = normalize_command(text)

    if not text:
        return None

    resolved, character = _current_persona()
    address = resolved["address"]
    replies = character.get("local_replies") or {}

    def reply(key, **values):
        template = str(replies.get(key) or "").strip()
        if not template:
            return ""
        data = {
            "address": address,
            "char": resolved["name"],
        }
        data.update(values)
        try:
            return template.format(**data)
        except Exception:
            return template

    exit_commands = {
        "выход",
        "выйди",
        "заверши работу",
        "остановись",
        "закрой джарвис",
        "выключи джарвис",
        "отключись",
        "выключись",
        "пока",
        "до свидания",
    }

    if text in exit_commands:
        return "__EXIT__"

    time_commands = {
        "который час",
        "сколько времени",
        "текущее время",
        "скажи время",
    }

    if text in time_commands:
        return _time_answer(address)

    date_commands = {
        "какая сегодня дата",
        "сегодняшняя дата",
        "какое сегодня число",
        "назови дату",
    }

    if text in date_commands:
        return _date_answer(address)

    if text in {
        "привет",
        "здравствуй",
        "здравствуйте",
        "добрый день",
        "доброе утро",
        "добрый вечер",
    }:
        return reply("greeting")

    if text in {
        "как дела",
        "как ты",
        "как система",
    }:
        return reply("status")

    if text in {
        "кто ты",
        "что ты такое",
        "представься",
    }:
        return reply("identity")

    if text in {
        "что ты умеешь",
        "твои возможности",
        "список команд",
    }:
        return reply("abilities")

    if text in {
        "спасибо",
        "благодарю",
    }:
        return reply("thanks")

    remember_match = re.match(
        r"^(?:запомни(?:,?\s+что)?|запиши)\s+(.+)$",
        raw_text,
        re.IGNORECASE,
    )

    if remember_match:
        fact = remember_match.group(1).strip()
        if memory is None:
            return reply("memory_unavailable")

        if memory.remember(fact):
            return reply("remembered", fact=fact)

        return reply("already_known")

    name_match = re.match(
        r"^(?:меня зовут|моё имя|мое имя)\s+(.+)$",
        raw_text,
        re.IGNORECASE,
    )

    if name_match:
        name = name_match.group(1).strip()
        if memory is not None:
            memory.set_profile("Имя пользователя", name)
        return reply("nice_to_meet", user=name)

    if text in {
        "что ты помнишь",
        "что ты знаешь обо мне",
        "мои данные",
    }:
        if memory is None:
            return reply("memory_unavailable")

        summary = memory.summary()
        return summary or reply("remember_empty")

    if text in {
        "забудь всё",
        "забудь все",
        "очисти память",
    }:
        if memory is None:
            return reply("memory_unavailable")

        memory.forget_all()
        return reply("memory_cleared")

    forget_match = re.match(
        r"^(?:удали из памяти|забудь про|забудь)\s+(.+)$",
        raw_text,
        re.IGNORECASE,
    )

    if forget_match:
        query = forget_match.group(1).strip()
        if memory is None:
            return reply("memory_unavailable")

        removed = memory.forget(query)
        if removed:
            return reply("forgot", fact=removed[0])
        return reply("not_found")

    return None
