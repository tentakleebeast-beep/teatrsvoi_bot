"""
Политики поиска окон: строгость зависит от типа события (docs/architecture/42).

Разные события требуют разного:

  аренда     — занятость студийцев не важна, нужен свободный зал;
  спектакль  — критична занятость всех занятых в нём актёров, опаздывать нельзя;
  репетиция  — обязательные участники должны быть с начала, остальные могут подойти;
  тренинг    — кем-то можно пожертвовать: он просто пропустит занятие.

Плюс общее правило: к занятости добавляется дорога до театра (по умолчанию час).
Человек, занятый до 19:00, реально может начать в 20:00.

Сетка часов и границы дня — общие с остальным поиском окон (`app/rules.py`),
иначе политика и голый поиск давали бы разные окна на одних данных
(docs/architecture/40 §2).

Правило часа одно на весь поиск: `slots.hour_verdict` (docs/development/201 §3).
Своей копии `_status` здесь больше нет — она импортируется, чтобы «годится ли час»
не разъехалось на три определения.

Модуль чистый: никакой БД, только структуры.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Any

from .rules import WORK_DAY_END, WORK_DAY_START
from .slots import FREE, Marks, _status, hour_verdict, window_conditional

DAY_START = WORK_DAY_START
DAY_END = WORK_DAY_END          # граница «до», не включается: последняя клетка 23:00–24:00

BUSY, UNKNOWN = "busy", "unknown"

#: Порог окон большинства — те же числа, что у показа окна целиком
#: (ответ владельца V-139, docs/development/201 §4.5, §7.2).
MIN_PEOPLE = 2
MIN_SHARE = 0.5


@dataclass(frozen=True)
class WindowPolicy:
    """Насколько строго проверяем людей для этого типа события."""

    kind: str
    ignores_people: bool = False       # зал важнее людей (аренда)
    allow_late: bool = False           # можно начинать без части участников
    allow_absent: bool = False         # кто-то может пропустить совсем
    min_present_share: float = 1.0     # какую долю участников нужно в начале
    travel_hours: int = 1              # дорога до театра, в часах

    @property
    def title(self) -> str:
        return {"rental": "аренда", "rental_staff": "аренда с персоналом",
                "show": "спектакль", "rehearsal": "репетиция",
                "training": "тренинг", "meeting": "встреча"}.get(self.kind, self.kind)


POLICIES: dict[str, WindowPolicy] = {
    # зал сдаётся независимо от того, кто из труппы занят
    # аренда без персонала: смотрим только зал, люди не важны
    "rental": WindowPolicy("rental", ignores_people=True, allow_late=True,
                           allow_absent=True, min_present_share=0.0, travel_hours=0),
    # аренда, где нужны свои люди (сопровождение, администратор события)
    "rental_staff": WindowPolicy("rental_staff", ignores_people=False, allow_late=False,
                                 allow_absent=False, min_present_share=1.0, travel_hours=1),
    # показ: все занятые в спектакле обязаны быть с начала
    "show": WindowPolicy("show", allow_late=False, allow_absent=False,
                         min_present_share=1.0, travel_hours=1),
    # репетиция: обязательные с начала, факультативные подходят позже
    "rehearsal": WindowPolicy("rehearsal", allow_late=True, allow_absent=False,
                              min_present_share=1.0, travel_hours=1),
    # тренинг: можно потерять часть людей
    "training": WindowPolicy("training", allow_late=True, allow_absent=True,
                             min_present_share=0.6, travel_hours=1),
    "meeting": WindowPolicy("meeting", allow_late=True, allow_absent=True,
                            min_present_share=0.7, travel_hours=1),
}

DEFAULT_POLICY = POLICIES["rehearsal"]


def policy_for(kind: str | None) -> WindowPolicy:
    return POLICIES.get((kind or "").strip().lower(), DEFAULT_POLICY)


# --- дорога до театра -------------------------------------------------------

DEFAULT_TRAVEL_MINUTES = 60
# «уже в театре» (аренда, хоз.работы) — дорога не тратится вовсе


def travel_hours(travel_minutes: int) -> int:
    """
    Минуты в пути → сдвиг по часовой сетке.

    До 30 минут человек успевает внутри того же часа, 31–90 — теряет час,
    больше 90 — два. Данные о занятости часовые, точнее дробить нечего.
    """
    if travel_minutes <= 30:
        return 0
    if travel_minutes <= 90:
        return 1
    return 2


def day_known(marks: Marks, pid: int, day: date) -> bool:
    """Есть ли у человека хоть одна отметка (любая) в этот день.

    Отличает «нет отметок вовсе» (не знаю, требует подтверждения) от
    «отметки есть, свободного времени нет» (не сможет) — docs/development/201 §4.1.
    """
    table = marks.get(pid)
    if not table:
        return False
    return any(cell_day == day for cell_day, _hour in table)


def available_from(marks: Marks, pid: int, day: date,
                   travel_minutes: int = DEFAULT_TRAVEL_MINUTES,
                   theatre_hours: dict[int, set[tuple[date, int]]] | None = None) -> int | None:
    """
    С какого часа человек реально может начать в этот день.

    Дорога нужна всегда: свободен с 18:00 — значит в театре к 19:00 (если ехать час).
    Исключение — если он в это время уже в театре (аренда, хоз.работы):
    тогда дороги нет.

    `None` значит «свободного отрезка нет» в двух случаях — «отметок в дне нет»
    и «отметки есть, но свободного часа нет». Различает их вызывающий по
    `day_known`: первый — «не знаю», второй — «не сможет».
    """
    table = marks.get(pid)
    if not table:
        return None

    shift = travel_hours(travel_minutes)
    in_theatre = (theatre_hours or {}).get(pid, set())

    # ищем первый непрерывный свободный отрезок дня и его конец
    run_start: int | None = None
    run_end: int | None = None
    for hour in range(DAY_START, DAY_END):
        if table.get((day, hour)):
            if run_start is None:
                run_start = hour
            run_end = hour + 1
        elif run_start is not None:
            break

    if run_start is None or run_end is None:
        return None

    # был в театре в предыдущий час — уже на месте
    if (day, run_start - 1) in in_theatre:
        return run_start

    shifted = run_start + shift
    # доехать нужно успеть внутри свободного отрезка
    return shifted if shifted < run_end and shifted < DAY_END else None


# --- окна с учётом политики -------------------------------------------------

@dataclass(frozen=True)
class PolicyWindow:
    day: date
    from_hour: int
    to_hour: int
    present: tuple[int, ...] = ()          # будут с самого начала
    joining: tuple[tuple[int, int], ...] = ()   # (кто, с какого часа)
    absent: tuple[int, ...] = ()           # не смогут вовсе
    unknown: tuple[int, ...] = ()          # нет данных
    kind: str = "rehearsal"

    @property
    def hours(self) -> int:
        return self.to_hour - self.from_hour

    @property
    def ok(self) -> bool:
        return self.from_hour < self.to_hour

    @property
    def confirmed(self) -> int:
        return len(self.present) + len(self.joining)

    @property
    def required(self) -> int:
        return self.confirmed + len(self.absent) + len(self.unknown)

    @property
    def conditional(self) -> bool:
        return window_conditional(len(self.unknown), self.required)

    def as_dict(self) -> dict[str, Any]:
        return {"day": self.day.isoformat(), "from_hour": self.from_hour,
                "to_hour": self.to_hour, "hours": self.hours,
                "present": list(self.present),
                "joining": [{"id": pid, "from_hour": hour} for pid, hour in self.joining],
                "absent": list(self.absent), "unknown": list(self.unknown),
                "confirmed": self.confirmed, "required": self.required,
                "conditional": self.conditional, "kind": self.kind}


def _person_place(marks: Marks, pid: int, day: date, start: int,
                  begin: int | None, policy: WindowPolicy,
                  optional: bool) -> str:
    """Куда попадает участник в окне: present | joining | absent | unknown (§4.2)."""
    if begin is None:
        return UNKNOWN if not day_known(marks, pid, day) else "absent"
    if begin <= start:
        return "present"
    if optional or policy.allow_late or policy.allow_absent:
        return "joining"
    return "absent"


def find_policy_windows(marks: Marks,
                        days: list[date],
                        required: list[int],
                        optional: list[int] | None = None,
                        policy: WindowPolicy = DEFAULT_POLICY,
                        min_hours: int = 2,
                        day_start: int = DAY_START,
                        day_end: int = DAY_END,
                        limit: int = 3,
                        travel: dict[int, int] | None = None,
                        theatre_hours: dict[int, set[tuple[date, int]]] | None = None
                        ) -> list[PolicyWindow]:
    """
    Окна по правилам события.

    required — те, без кого событие не имеет смысла (актёры показа, ядро репетиции).
    optional — остальные: могут подойти позже или пропустить.

    «Нет отметки в этот день» — это `unknown`, окно не рвётся; «отметки есть,
    свободного времени нет» — `absent`, рвётся по-прежнему (§4.2).
    """
    optional = optional or []
    if int(min_hours) < 1:
        return []
    if policy.ignores_people:
        # Аренда без персонала считается по залу (`app/venue.py`), а не здесь.
        # Раньше на этом месте выдавалось окно 08:00–10:00 на каждый день —
        # «свободно» при полностью неизвестной занятости зала. Это выдумка:
        # вызывающий обязан посчитать зал и, если данных нет, честно сказать
        # «неизвестно», а не показать окно (docs/architecture/40 §4).
        return []

    if not required and not optional:
        return []

    everyone = list(dict.fromkeys(list(required) + list(optional)))
    windows: list[PolicyWindow] = []

    for day in days:
        starts = {pid: available_from(
            marks, pid, day,
            (travel or {}).get(pid, DEFAULT_TRAVEL_MINUTES),
            theatre_hours) for pid in everyone}

        for start in range(day_start, day_end - min_hours + 1):
            present, joining, absent, unknown = [], [], [], []

            for pid in required:
                begin = starts[pid]
                place = _person_place(marks, pid, day, start, begin, policy,
                                      optional=False)
                if place == "present":
                    present.append(pid)
                elif place == "joining" and begin is not None:
                    joining.append((pid, begin))
                elif place == "absent":
                    absent.append(pid)
                else:
                    unknown.append(pid)

            for pid in optional:
                begin = starts[pid]
                place = _person_place(marks, pid, day, start, begin, policy,
                                      optional=True)
                if place == "present":
                    present.append(pid)
                elif place == "joining" and begin is not None:
                    joining.append((pid, begin))
                elif place == "absent":
                    absent.append(pid)
                else:
                    unknown.append(pid)

            if absent and not policy.allow_absent:
                continue
            if absent and policy.allow_absent:
                # доля считается от тех, о ком мы знаем, а не от молчащих (§4.3)
                known = [pid for pid in everyone if pid not in unknown]
                if not known:
                    continue
                if (len(known) - len(absent)) / len(known) < policy.min_present_share:
                    continue
            required_known = [pid for pid in required if pid not in unknown]
            if not required_known:
                continue
            if len(present) < max(1, int(len(required_known) * policy.min_present_share)):
                continue

            # час держится, пока кто-то ЯВНО свободен и никто не занят:
            # промолчавший участник окно не рвёт (docs/development/201 §3.3)
            run_end = _run_end(marks, day,
                               [pid for pid in required if pid not in absent],
                               start, day_end)
            if run_end - start < min_hours:
                continue

            windows.append(PolicyWindow(
                day=day, from_hour=start, to_hour=run_end,
                present=tuple(sorted(present)),
                joining=tuple(sorted((pid, hour) for pid, hour in joining if hour < run_end)),
                absent=tuple(sorted(absent)), unknown=tuple(sorted(unknown)),
                kind=policy.kind))

    # сначала убираем вложенные варианты (длинные окна должны идти первыми),
    # потом сортируем по качеству состава
    windows.sort(key=lambda w: (w.day.toordinal(), -w.hours, w.from_hour))
    unique = _drop_nested(windows)
    unique.sort(key=lambda w: (len(w.absent), len(w.joining), -w.hours,
                               not (w.from_hour >= 18), w.day.toordinal(), w.from_hour))
    return unique[:limit]


def find_majority_windows(marks: Marks,
                          days: list[date],
                          required: list[int] | None = None,
                          min_hours: int = 2,
                          min_people: int = MIN_PEOPLE,
                          min_share: float = MIN_SHARE,
                          day_start: int = DAY_START,
                          day_end: int = DAY_END,
                          limit: int = 10) -> list[PolicyWindow]:
    """
    Окна большинства для режима «максимум свободных» (docs/development/201 §7).

    Ядро окна — те, кто явно свободен в часе начала; оно растёт, пока все
    участники ядра свободны. Ядро ниже `max(min_people, ⌈min_share × N⌉)` —
    окно не строится. `unknown` — кто в блоке не сказал ничего, `absent` — кто
    занят или свободен только в части блока («не сможет на всё окно»).
    """
    required = list(required) if required is not None else sorted(marks)
    if not required or int(min_hours) < 1:
        return []
    need = max(int(min_people), math.ceil(float(min_share) * len(required)))
    hours = list(range(max(day_start, 0), min(day_end, 24)))
    windows: list[PolicyWindow] = []

    for day in days:
        for start in hours:
            core = [pid for pid in required if _status(marks, pid, day, start) == FREE]
            if len(core) < need:
                continue
            end = start
            for hour in range(start, min(day_end, 24)):
                if all(_status(marks, pid, day, hour) == FREE for pid in core):
                    end = hour + 1
                else:
                    break
            if end - start < min_hours:
                continue

            absent, unknown = [], []
            for pid in required:
                if pid in core:
                    continue
                marks_in_block = [_status(marks, pid, day, hour)
                                  for hour in range(start, end)]
                if all(status == UNKNOWN for status in marks_in_block):
                    unknown.append(pid)
                else:
                    absent.append(pid)

            windows.append(PolicyWindow(
                day=day, from_hour=start, to_hour=end,
                present=tuple(sorted(core)), joining=(),
                absent=tuple(sorted(absent)), unknown=tuple(sorted(unknown)),
                kind="max_free"))

    windows = _drop_nested_by_confirmed(windows)
    windows.sort(key=lambda w: (-w.confirmed, len(w.unknown), -w.hours,
                                not (w.from_hour >= 18), w.day.toordinal(), w.from_hour))
    return windows[:limit]


def _drop_nested_by_confirmed(windows: list[PolicyWindow]) -> list[PolicyWindow]:
    """Окно внутри другого окна того же дня с не меньшим числом подтверждённых — лишнее (§7.3)."""
    kept: list[PolicyWindow] = []
    for window in windows:
        covered = any(
            other is not window and other.day == window.day
            and other.from_hour <= window.from_hour
            and other.to_hour >= window.to_hour
            and other.confirmed >= window.confirmed
            for other in windows)
        if not covered:
            kept.append(window)
    return kept


def _drop_nested(windows: list[PolicyWindow]) -> list[PolicyWindow]:
    """
    Убирает варианты, которые целиком лежат внутри другого окна того же дня
    и при этом не лучше его по составу.

    Окно «21:00–23:00, все на месте» внутри «19:00–23:00, один подойдёт позже» —
    это другой вариант, его оставляем: начать позже, но полным составом.
    """
    kept: list[PolicyWindow] = []
    for window in windows:
        worse_or_equal = any(
            other.day == window.day
            and other.from_hour <= window.from_hour
            and other.to_hour >= window.to_hour
            and other is not window
            and (len(other.absent), len(other.joining)) <= (len(window.absent),
                                                             len(window.joining))
            for other in kept)
        if not worse_or_equal:
            kept.append(window)
    return kept


def _run_end(marks: Marks, day: date, pids: list[int], start: int, day_end: int) -> int:
    """До какого часа окно держится: пока вердикт часа для группы — free.

    Промолчавший участник окно не рвёт (час остаётся «free», если кто-то явно
    свободен); рвёт явный «занят» или час, про который молчат все, — CLOSED.
    """
    if not pids:
        return start
    end = start
    for hour in range(start, day_end):
        if hour_verdict(marks, pids, day, hour) != FREE:
            break
        end = hour + 1
    return end
