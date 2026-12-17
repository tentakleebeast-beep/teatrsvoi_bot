"""
Разбор субъекта запроса к расписанию (docs/architecture/41).

Человек пишет: «найди окна для Наташи и Сэма в Жизни насекомых».
Наташа и Сэм — роли в спектакле, за ними стоят Орлова и Новиков.
Ещё бывает «найдём окна для всех» и «когда больше всего свободных».

Задача модуля — превратить фразу в структуру:
    {
      "mode": "subset" | "all" | "max_free",
      "participant_ids": [...],
      "project_ids": [...],
      "unresolved": ["..."],       # что не удалось сопоставить
      "confidence": 0.0..1.0,
    }

Правило то же, что в каскаде категорий (docs/development/21): решают правила, модель
подключается только если правила не уверены, и выбирает из закрытого списка.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

# --- ключевые слова ---------------------------------------------------------

MAX_FREE_RE = re.compile(
    r"(больше\s+всех|максимум\s+свободн|как\s+можно\s+больше\s+(людей|участников)|"
    r"побольше\s+людей|для\s+тренинг|тренинг\s+для|сбор\s+всей|всем\s+составом)")
ALL_RE = re.compile(r"(для\s+всех|вся\s+труппа|всей\s+трупп|все\s+участники|"
                    r"кто\s+свободен\s+из\s+всех)")

#: Слова дат из фразы: уходят в `date_words` и не считаются непонятым субъектом
#: (docs/development/201 §8). Список закрытый — открытых множеств не оставляем.
DATE_WORDS = frozenset({
    "следующей", "следующая", "следующую", "следующее", "неделе", "неделю",
    "неделя", "недели", "завтра", "послезавтра", "вчера", "сегодня", "утром",
    "днём", "вечером", "понедельник", "понедельника", "вторник", "вторника",
    "среду", "среда", "четверг", "четверга", "пятницу", "пятница", "субботу",
    "суббота", "воскресенье", "января", "февраля", "марта", "апреля", "мая",
    "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря",
    "числа", "месяца", "год", "года", "утро", "день", "дня",
})

#: Стоп-лист типа события: сравнивается по основе (`_close`), а не точным
#: равенством, иначе «репетиции» и «показа» попадают в непонятое (§8).
EVENT_WORDS = (
    "окно", "окна", "окон", "найди", "найти", "когда", "свободен", "свободны",
    "свободна", "час", "часа", "часов", "день", "дня", "для", "всех", "всей",
    "труппы", "тренинг", "сбор", "показ", "репетиция", "встреча", "спектакль",
    "аренда", "прогон", "занятие",
)


def _event_close(left: str, right: str, stem: int = 4) -> bool:
    """Совпадение по основе слова типа события: «тренировки» ≈ «тренинг».

    Обычный `_close` держит разницу длин в один символ — для событий этого мало:
    «тренировки» и «тренинг» расходятся на два, а это одна и та же фраза.
    """
    left, right = (left or "").lower(), (right or "").lower()
    if not left or not right:
        return False
    if min(len(left), len(right)) <= stem:
        return left.startswith(right) or right.startswith(left)
    return left[:stem] == right[:stem]


def _is_noise(token: str, words: Iterable[str]) -> bool:
    """Слово из закрытого списка (даты, тип события) — не субъект запроса."""
    return any(_event_close(token, word) for word in words)


@dataclass
class Person:
    id: int
    name: str
    aliases: list[tuple[str, str, int | None]] = field(default_factory=list)
    # (alias, alias_kind, project_id)


@dataclass
class Project:
    id: int
    name: str


@dataclass
class Subject:
    mode: str = "all"
    participant_ids: list[int] = field(default_factory=list)
    project_ids: list[int] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    confidence: float = 0.0
    hint: str = ""
    #: Понятно ли, для кого искать: «для всех»/имена — да, хвостовая ветка — нет
    explicit: bool = True
    #: Слова дат из фразы (не субъект, docs/development/201 §8)
    date_words: list[str] = field(default_factory=list)


def _norm(text: str) -> str:
    text = (text or "").lower().replace("ё", "е")
    text = re.sub(r"[^а-яa-z0-9\s-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()




def _tokens(text: str) -> list[str]:
    return [t for t in _norm(text).split() if len(t) > 1]


def _close(left: str, right: str, prefix: int = 4) -> bool:
    """
    Совпадение с учётом падежей: «Наташи» ≈ «Наташа», «Сэма» ≈ «Сэм»,
    «Чёрной пурге» ≈ «Чёрная пурга». Сравниваем начало слова: русские окончания
    меняются, основа — нет.
    """
    left, right = (left or "").lower(), (right or "").lower()
    if not left or not right:
        return False
    shortest, longest = sorted((len(left), len(right)))
    if shortest < 3:
        return left == right
    # «Саша»/«Саши» — разница только в окончании, а «Марк»/«Марата» — разные имена
    if longest - shortest > 1:
        return right.startswith(left) if shortest == len(left) else left.startswith(right)
    size = 3 if shortest <= 4 else prefix
    return left[:size] == right[:size]


def _contains_phrase(words: list[str], phrase: str) -> bool:
    """Все значимые слова фразы встречаются в тексте (с учётом падежей)."""
    parts = [t for t in _norm(phrase).split() if len(t) > 2]
    if not parts:
        return False
    return all(any(_close(word, part) for word in words) for part in parts)


def find_projects(text: str, projects: list[Project]) -> list[Project]:
    """Проект упомянут, если в тексте есть все значимые слова его названия."""
    words = _tokens(text)
    return [project for project in projects
            if _contains_phrase(words, project.name)
            or _contains_phrase(words, project.name.split(" ")[-1])]


def find_people(text: str, people: list[Person],
                project_ids: list[int] | None = None,
                noise_words: set[str] | None = None) -> tuple[list[Person], list[str]]:
    """
    Ищет людей по имени, короткому имени и роли.

    Если указан проект, роли других проектов не рассматриваются: «Сэм» в одном
    спектакле и «Сэм» в другом — разные люди. `noise_words` — слова проектов:
    они не субъект запроса и в непонятое не попадают.
    """
    words = _tokens(text)
    scored: dict[int, int] = {}
    unmatched: list[str] = []
    project_ids = project_ids or []
    noise_words = noise_words or set()

    for person in people:
        best = 0
        for alias, kind, project_id in person.aliases:
            if kind == "role" and project_ids and project_id not in project_ids:
                continue
            if _contains_phrase(words, alias):
                # роль и короткое имя весят больше, чем совпадение по фамилии
                weight = 3 if kind == "role" else 2
                best = max(best, weight)
        for part in _tokens(person.name):
            if len(part) > 3 and any(_close(word, part) for word in words):
                best = max(best, 1)
        if best:
            scored[person.id] = best

    for token in _tokens(text):
        if len(token) < 4:
            continue
        if any(_close(token, part) for person in people for part in _tokens(person.name)):
            continue
        if any(_close(token, part) for person in people
               for alias, _, _ in person.aliases for part in _tokens(alias)):
            continue
        if _is_noise(token, EVENT_WORDS) or _is_noise(token, DATE_WORDS) \
                or _is_noise(token, noise_words):
            continue
        unmatched.append(token)

    ordered = [pid for pid, _ in sorted(scored.items(), key=lambda kv: (-kv[1], kv[0]))]
    return [p for p in people if p.id in ordered], unmatched


def parse_subject(text: str, people: list[Person], projects: list[Project],
                  role_hint: str = "") -> Subject:
    """
    Главная функция: фраза → субъект поиска.

    role_hint — роль человека в боте (org/admin/troupe). Организатор по умолчанию
    ищет для всех, актёр — для себя (подставляется вызывающим кодом).
    """
    normalized = _norm(text)
    found_projects = find_projects(text, projects)
    project_ids = [p.id for p in found_projects]
    date_words = list(dict.fromkeys(
        token for token in _tokens(text) if _is_noise(token, DATE_WORDS)))
    # слова названий проектов — не субъект: «в Жизни насекомых» не «не понял»
    noise = {part for project in projects for part in _tokens(project.name)}

    if MAX_FREE_RE.search(normalized):
        return Subject(mode="max_free", project_ids=project_ids,
                       confidence=0.9, hint="максимум свободных людей",
                       explicit=True, date_words=date_words)

    matched, leftover = find_people(text, people, project_ids, noise)

    if matched:
        confidence = 0.95 if len(matched) == 1 else 0.85
        if leftover:
            confidence -= 0.2 * min(len(leftover), 2)
        return Subject(mode="subset", participant_ids=[p.id for p in matched],
                       project_ids=project_ids, unresolved=leftover,
                       confidence=max(confidence, 0.3),
                       hint=", ".join(p.name for p in matched),
                       explicit=True, date_words=date_words)

    if ALL_RE.search(normalized) or not normalized.strip():
        return Subject(mode="all", project_ids=project_ids, confidence=0.8,
                       hint="вся труппа", explicit=True, date_words=date_words)

    return Subject(mode="all", project_ids=project_ids, unresolved=leftover,
                   confidence=0.2, hint="не понял, для кого искать",
                   explicit=False, date_words=date_words)
