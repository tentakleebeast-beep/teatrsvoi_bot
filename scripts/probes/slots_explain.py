#!/usr/bin/env python3
"""Проба E14 на срезе боевой базы: окна политики и голого поиска (FR-D5).

Что делает:

1. читает две выгрузки (только чтение, файлы вне репозитория):

       participant_id|day|hour|is_free|kind     — клетки занятости
       id|display_name[|travel_minutes]         — люди

   команды выгрузки — в `docs/development/201` §12;
2. собирает `marks` по правилу `bool = is_free and kind <> 'uncertain'`; человек
   без отметок попадает в словарь с пустой таблицей;
3. считает голый поиск (`find_windows`) и окна политики
   (`find_policy_windows`), затем применяет порог показа §4.5;
4. печатает окна с составом и знаменателем — числа из спеки §12.

Запуск:

    env -u PYTHONPATH .venv/bin/python scripts/probes/slots_explain.py \
        cells.txt people.txt --policy rehearsal --min-hours 2

Адресов экранов и эндпоинтов в пробе нет: маршруты не нужны, вход — два файла.
"""

from __future__ import annotations

import argparse
import pathlib
import sys
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "services" / "tool-api"))

from app.slots import describe, find_windows, window_visible  # noqa: E402
from app.window_policy import POLICIES, find_policy_windows  # noqa: E402


def read_cells(path: pathlib.Path) -> dict[int, dict[tuple[date, int], bool]]:
    """Клетки: `participant_id|day|hour|is_free|kind` → marks (без людей без отметок)."""
    marks: dict[int, dict[tuple[date, int], bool]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        pid, day, hour, is_free, kind = (line.split("|") + ["", ""])[:5]
        table = marks.setdefault(int(pid), {})
        free = is_free.strip().lower() in ("1", "true", "t", "yes")
        table[(date.fromisoformat(day), int(hour))] = free and kind != "uncertain"
    return marks


def read_people(path: pathlib.Path) -> tuple[dict[int, str], dict[int, int]]:
    """Люди: `id|display_name[|travel_minutes]`."""
    names: dict[int, str] = {}
    travel: dict[int, int] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split("|")
        pid = int(parts[0])
        names[pid] = parts[1] if len(parts) > 1 and parts[1] else str(pid)
        if len(parts) > 2 and parts[2].strip():
            travel[pid] = int(parts[2])
    return names, travel


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cells", type=pathlib.Path)
    parser.add_argument("people", type=pathlib.Path)
    parser.add_argument("--policy", default="rehearsal", choices=sorted(POLICIES))
    parser.add_argument("--min-hours", type=int, default=2)
    args = parser.parse_args(argv)

    marks = read_cells(args.cells)
    names, travel = read_people(args.people)
    # человек без отметок обязан быть в словаре: «нет отметки — не знаю»
    for pid in names:
        marks.setdefault(pid, {})
    days = sorted({day for table in marks.values() for day, _hour in table})
    if not days:
        print("в выгрузке нет ни одной клетки — считать нечего")
        return 1

    required = list(names)
    bare = find_windows(marks, days, min_hours=args.min_hours, limit=1000)
    policy = find_policy_windows(marks, days, required=required, policy=POLICIES[args.policy],
                                 min_hours=args.min_hours, limit=1000, travel=travel)
    visible = [w for w in policy if window_visible(w.confirmed, w.required)]

    print(f"диапазон: {days[0]}–{days[-1]}, людей: {len(required)}, "
          f"политика: {args.policy}, минимум часов: {args.min_hours}")
    print(f"голый поиск: {len(bare)} окон")
    print(f"политика до порога: {len(policy)}, после порога §4.5: {len(visible)}")
    conditional = 0
    for window in visible:
        line = describe(window, names)
        if window.conditional:
            conditional += 1
            line += " [условное]"
        print(f"  {line}")
    print(f"условных окон: {conditional}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
