import json
import re
import threading
import time
from pathlib import Path

from app.paths import DATA_DIR

DEFAULT_PATH = DATA_DIR / "memory.json"

_STOPWORDS = {
    "а", "без", "бы", "в", "во", "для", "до", "его", "ее", "если",
    "есть", "же", "за", "и", "из", "или", "как", "ко", "к", "ли", "мне",
    "мы", "на", "над", "не", "ни", "но", "ну", "о", "об", "от", "по",
    "под", "при", "с", "со", "так", "то", "у", "что", "это", "я",
    "the", "a", "an", "and", "for", "in", "is", "of", "on", "or", "to",
}


def _terms(text):
    words = re.findall(
        r"[\w\-]+",
        str(text or "").lower().replace("ё", "е"),
    )
    return [
        word
        for word in words
        if len(word) >= 3 and word not in _STOPWORDS
    ]


def _score(terms, text):
    haystack = str(text or "").lower().replace("ё", "е")
    score = 0
    for term in terms:
        if term in haystack:
            score += 2
        elif len(term) >= 4 and term[:4] in haystack:
            score += 1
    return score


def _trigrams(text):
    """Символьные триграммы для мягкого поиска без эмбеддингов.

    Помогают находить факты при опечатках и смене формы слова
    («встреча» → «встречу»), не требуя тяжёлых моделей.
    """

    cleaned = str(text or "").lower().replace("ё", "е")
    cleaned = re.sub(r"[^\w]+", " ", cleaned)
    grams = set()
    for token in cleaned.split():
        padded = f" {token} "
        if len(padded) <= 3:
            grams.add(padded)
            continue
        for index in range(len(padded) - 2):
            grams.add(padded[index:index + 3])
    return grams


def _similarity(left, right):
    if not left or not right:
        return 0.0
    overlap = len(left & right)
    if not overlap:
        return 0.0
    return overlap / len(left | right)


class Memory:

    def __init__(self, path=None, max_facts=50):
        self.path = Path(path) if path else DEFAULT_PATH
        self.max_facts = max(1, int(max_facts or 50))
        self._lock = threading.Lock()
        self._data = self._load()

    def _load(self):
        if not self.path.exists():
            return {"facts": [], "profile": {}}

        try:
            with self.path.open("r", encoding="utf-8") as file:
                data = json.load(file)
        except (OSError, ValueError):
            return {"facts": [], "profile": {}}

        if not isinstance(data, dict):
            return {"facts": [], "profile": {}}

        facts = data.get("facts")
        profile = data.get("profile")

        return {
            "facts": [
                str(fact).strip()
                for fact in facts
                if str(fact).strip()
            ] if isinstance(facts, list) else [],
            "profile": profile if isinstance(profile, dict) else {},
        }

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)

        temp_path = self.path.with_suffix(".tmp")
        with temp_path.open("w", encoding="utf-8") as file:
            json.dump(
                self._data,
                file,
                ensure_ascii=False,
                indent=2,
            )

        temp_path.replace(self.path)

    def remember(self, fact):
        fact = str(fact or "").strip()
        if not fact:
            return False

        with self._lock:
            existing = {
                item.casefold()
                for item in self._data["facts"]
            }

            if fact.casefold() in existing:
                return False

            self._data["facts"].append(fact)
            self._data["facts"] = self._data["facts"][
                -self.max_facts:
            ]
            self._save()

        return True

    def forget_all(self):
        with self._lock:
            self._data = {"facts": [], "profile": {}}
            self._save()

    def forget(self, query):
        """Удаляет факты, совпадающие с запросом.

        Возвращает список удалённых фактов.
        """

        terms = _terms(query)
        if not terms:
            return []

        with self._lock:
            kept = []
            removed = []
            for fact in self._data["facts"]:
                if _score(terms, fact) >= 2 * len(terms) or all(
                    term in str(fact).lower() for term in terms[:3]
                ):
                    removed.append(fact)
                else:
                    kept.append(fact)
            if removed:
                self._data["facts"] = kept
                self._save()
            return removed

    def purge(self, query=None, profile_keys=None, indexes=None,
              keep_last=None, dry_run=True, backup=True):
        """Безопасная очистка памяти с предпросмотром.

        query        — удалить факты, совпадающие с запросом (как forget);
        profile_keys — удалить перечисленные ключи профиля;
        indexes      — удалить факты по номерам (нумерация с 1);
        keep_last    — оставить только N последних фактов;
        dry_run      — True: ничего не менять, только показать план;
        backup       — перед записью сохранить копию memory.json.

        Возвращает словарь с планом/результатом.
        """

        plan = {
            "dry_run": bool(dry_run),
            "facts": [],
            "profile": [],
            "backup": None,
            "changed": False,
        }

        with self._lock:
            facts = list(self._data["facts"])
            profile = dict(self._data["profile"])

            remove_facts = set()

            terms = _terms(query) if query else []
            if terms:
                for fact in facts:
                    if _score(terms, fact) >= 2 * len(terms) or all(
                        term in str(fact).lower() for term in terms[:3]
                    ):
                        remove_facts.add(fact)

            for raw in indexes or []:
                try:
                    position = int(raw)
                except (TypeError, ValueError):
                    continue
                if 1 <= position <= len(facts):
                    remove_facts.add(facts[position - 1])

            if keep_last is not None:
                try:
                    keep = max(0, int(keep_last))
                except (TypeError, ValueError):
                    keep = 0
                if keep < len(facts):
                    remove_facts.update(facts[: len(facts) - keep])

            remove_profile = [
                key for key in (profile_keys or []) if key in profile
            ]

            plan["facts"] = [f for f in facts if f in remove_facts]
            plan["profile"] = remove_profile

            if not plan["facts"] and not plan["profile"]:
                return plan

            plan["changed"] = True
            if dry_run:
                return plan

            if backup and self.path.exists():
                stamp = time.strftime("%Y%m%d-%H%M%S")
                target = self.path.with_name(
                    f"{self.path.stem}.backup-{stamp}{self.path.suffix}"
                )
                try:
                    target.write_text(
                        self.path.read_text(encoding="utf-8"),
                        encoding="utf-8",
                    )
                    plan["backup"] = str(target)
                except OSError:
                    plan["backup"] = None

            self._data["facts"] = [
                fact for fact in facts if fact not in remove_facts
            ]
            for key in remove_profile:
                self._data["profile"].pop(key, None)
            self._save()

        return plan

    def set_profile(self, key, value):
        key = str(key or "").strip()
        if not key:
            return False

        with self._lock:
            self._data["profile"][key] = str(value or "").strip()
            self._save()

        return True

    def facts(self):
        with self._lock:
            return list(self._data["facts"])

    def profile(self):
        with self._lock:
            return dict(self._data["profile"])

    def search(self, query, limit=10):
        terms = _terms(query)
        if not terms and len(str(query or "").strip()) < 3:
            return []
        with self._lock:
            facts = list(self._data["facts"])
            profile = dict(self._data["profile"])

        scored = []
        query_grams = _trigrams(query)

        def add(text):
            score = _score(terms, text)
            similarity = _similarity(query_grams, _trigrams(text))
            if score or similarity >= 0.18:
                scored.append((score + similarity * 6.0, text))

        for key, value in profile.items():
            add(f"{key}: {value}")
        for fact in facts:
            add(fact)

        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            text for _, text in scored[: max(1, int(limit or 10))]
        ]

    def summary(self):
        with self._lock:
            facts = list(self._data["facts"])
            profile = dict(self._data["profile"])

        lines = []

        for key, value in profile.items():
            if value:
                lines.append(f"{key}: {value}.")

        for fact in facts:
            lines.append(f"- {fact}.")

        if not lines:
            return ""

        return "Сведения о пользователе и прошлых запросах:\n" + "\n".join(
            lines
        )
