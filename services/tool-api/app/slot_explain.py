"""
Объяснение пустого ответа поиска окон (docs/development/201 §5).

Модуль чистый: без БД, сети и модели. Вход — те же `marks`, которыми считались
окна, поэтому объяснение не делает своего запроса и не может разойтись с числом
окон. `build` зовут все три ветви `schedule_slots` (политика, «максимум
свободных», голая): экран и чат печатают одни тексты, а не свои.

Коды причины (`pick_reason`) — закрытый список §5.1:
`no_marks`, `all_busy`, `too_short`, `too_few_present`, `subject_assumed`
и `venue_unknown` (аренда, считается до всего этого).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import date
from typing import Any

#: Закрытый список причин (docs/development/201 §5.1).
REASONS = ("no_marks", "all_busy", "too_short", "too_few_present",
           "subject_assumed", "venue_unknown")

#: Сколько блокеров показываем и сколько часов у каждого называем.
BLOCKERS_LIMIT = 3
BLOCKER_HOURS = 3
#: Сколько непонятых слов называем в строке «Не понял».
WORDS_LIMIT = 3
WORDS_LINE_LIMIT = 120


def _hours_of(window: Any) -> int:
    return window.to_hour - window.from_hour


def any_marks(marks: dict, days: Iterable[date], required: Iterable[int]) -> bool:
    """Есть ли хоть одна отметка (любая клетка) у участников расчёта за диапазон."""
    wanted = set(days)
    for pid in required:
        table = marks.get(pid) or {}
        if any(day in wanted for day, _hour in table):
            return True
    return False


def counts(marks: dict, days: Iterable[date], required: Iterable[int]) -> dict[str, int]:
    """Сводка по участникам расчёта: сколько их, кто отметился, у кого нет свободы."""
    wanted = set(days)
    total = len(list(required))
    confirmed = 0
    busy = 0
    for pid in required:
        table = marks.get(pid) or {}
        cells = [value for (day, _hour), value in table.items() if day in wanted]
        if cells:
            confirmed += 1
            if not any(value for value in cells):
                busy += 1
    return {"required": total, "confirmed": confirmed,
            "unknown": total - confirmed, "busy": busy}


def _busy_cells(marks: dict, days: Iterable[date], pid: int) -> list[tuple[date, int]]:
    wanted = set(days)
    table = marks.get(pid) or {}
    return sorted((day, hour) for (day, hour), value in table.items()
                  if day in wanted and value is False)


def blockers(marks: dict, days: Iterable[date], people: dict[int, str],
             required: Iterable[int]) -> list[dict[str, Any]]:
    """Кто чаще всех занят в диапазоне — не больше трёх, с первыми часами (§5.2)."""
    rows = []
    for pid in required:
        cells = _busy_cells(marks, days, pid)
        if cells:
            rows.append((len(cells), people.get(pid, str(pid)), pid, cells))
    rows.sort(key=lambda row: (-row[0], row[1]))
    return [{"id": pid, "name": name, "busy_hours": hours,
             "busy_at": [{"day": day.isoformat(), "hour": hour}
                         for day, hour in cells[:BLOCKER_HOURS]]}
            for hours, name, pid, cells in rows[:BLOCKERS_LIMIT]]


def nearest_free(probe_short: list[Any]) -> dict[str, Any] | None:
    """Первый по времени блок из расчёта `min_hours=1`, а не лучший по качеству."""
    if not probe_short:
        return None
    first = min(probe_short, key=lambda w: (w.day.toordinal(), w.from_hour))
    return {"day": first.day.isoformat(), "from_hour": first.from_hour,
            "to_hour": first.to_hour, "hours": _hours_of(first)}


def _assumed(resolved: dict | None) -> bool:
    """Фраза не разобрана: «считал по всей труппе» надо сказать прямо (V-140)."""
    if not resolved:
        return False
    if resolved.get("explicit", True):
        return False
    if not resolved.get("unresolved"):
        return False
    return float(resolved.get("confidence", 1) or 0) < 0.5


def _unresolved_words(resolved: dict | None) -> list[str]:
    """Непонятые слова без слов дат: «на следующей неделе» — не субъект (§8)."""
    if not resolved:
        return []
    dates = set(resolved.get("date_words") or [])
    return [word for word in (resolved.get("unresolved") or []) if word not in dates]


def _troupe_line(required: list[int]) -> str:
    return (f"Считал по всей труппе ({len(required)}): "
            f"в запросе не нашёл, для кого.")


def _not_understood_line(resolved: dict | None) -> str:
    words = _unresolved_words(resolved)[:WORDS_LIMIT]
    line = "Не понял: " + ", ".join(f"«{word}»" for word in words)
    return line[:WORDS_LINE_LIMIT]


def _fmt_day(day: date) -> str:
    return f"{day:%d.%m}"


def _reason_texts(code: str, *, marks, days, people, probe_floor, probe_short,
                  required, min_hours: int, day_start: int, day_end: int,
                  need: int | None = None, extra_text: str | None = None) -> list[str]:
    """Строки причины по закрытому списку кодов (§5.1)."""
    total = len(required)
    if code in ("venue_unknown",) or extra_text:
        return [extra_text] if extra_text else []
    if code == "no_marks":
        first, last = min(days), max(days)
        span = _fmt_day(first) if first == last else f"{_fmt_day(first)}–{_fmt_day(last)}"
        return [f"За {span} не отметился никто из {total}. Окна не из чего строить."]
    if code == "all_busy":
        return [f"Свободного часа нет: с {day_start:02d}:00 до {day_end:02d}:00 "
                f"в каждом часе кто-то занят."]
    if code == "too_short":
        if not probe_short:
            return ["Свободного блока нужной длины не нашлось."]
        best = max(probe_short, key=lambda w: (_hours_of(w), -w.day.toordinal(),
                                               -w.from_hour))
        return [f"Свободно максимум {_hours_of(best)} ч: {_fmt_day(best.day)} "
                f"{best.from_hour:02d}:00–{best.to_hour:02d}:00. "
                f"Просили {min_hours} ч."]
    if code == "too_few_present":
        best = max(probe_floor, key=lambda w: (w.confirmed, -w.day.toordinal(),
                                               -w.from_hour)) if probe_floor else None
        confirmed = best.confirmed if best else 0
        window_required = best.required if best else total
        want = need if need is not None else max(2, math.ceil(window_required / 2))
        return [f"В лучшем окне подтверждено {confirmed} из {window_required}: "
                f"нужно не меньше {want} (половина участников и не меньше двух). "
                f"Попросите людей заполнить занятость."]
    return []


def pick_reason(*, windows, probe_floor, probe_short, marks, days, required,
                resolved) -> str | None:
    """Причина пустого ответа с приоритетом §5.1.

    Окна непусты → `subject_assumed`, если фраза не разобрана, иначе None.
    Пусты → первая подходящая причина: no_marks → too_few_present → all_busy → too_short.
    """
    if windows:
        return "subject_assumed" if _assumed(resolved) else None
    if not any_marks(marks, days, required):
        return "no_marks"
    if probe_floor:
        return "too_few_present"
    if probe_short:
        return "too_short"
    return "all_busy"


def build(code: str | None, *,
          marks: dict,
          days: list[date],
          people: dict[int, str],
          windows: list[Any],
          probe_floor: list[Any],
          probe_short: list[Any],
          required: list[int],
          resolved: dict | None,
          min_hours: int,
          day_start: int,
          day_end: int,
          need: int | None = None,
          extra_text: str | None = None) -> dict[str, Any]:
    """Собрать `explain` для ответа: код, тексты, ближайшее окно, блокеры, сводка.

    `text` непуст всегда, когда `windows` пуст; при непустых окнах — пуст,
    кроме случая «считал по всей труппе» (V-140).
    """
    if code is not None and code not in REASONS:
        raise ValueError(f"unknown_reason: {code} (docs/development/201 §5.1)")
    text: list[str] = []
    assumed = _assumed(resolved)
    if assumed:
        text.append(_troupe_line(required))
        words_line = _not_understood_line(resolved)
        if words_line != "Не понял: ":
            text.append(words_line)
    if code and code != "venue_unknown":
        text.extend(_reason_texts(code, marks=marks, days=days, people=people,
                                  probe_floor=probe_floor, probe_short=probe_short,
                                  required=required, min_hours=min_hours,
                                  day_start=day_start, day_end=day_end, need=need))
    if extra_text:
        text.append(extra_text)
    if not windows and not text:
        text.append("Окон не нашлось, и причину собрать не удалось.")

    return {
        "code": code,
        "text": text,
        "nearest_free": None if code == "venue_unknown" else nearest_free(probe_short),
        "blockers": blockers(marks, days, people, required)
                    if code == "all_busy" else [],
        "counts": counts(marks, days, required),
    }
