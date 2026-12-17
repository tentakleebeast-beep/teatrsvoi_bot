"""Объяснение пустого ответа поиска окон (FR-D5, docs/development/201 §5).

Проверяем закрытый список причин, обязательный текст, блокеры и ближайшее
окно; модуль обязан остаться чистой функцией без БД.
"""

from datetime import date

from app.slot_explain import REASONS, build, nearest_free, pick_reason
from app.window_policy import PolicyWindow

MON = date(2026, 11, 23)
TUE = date(2026, 11, 24)


def window(day, start, end, present=(), absent=(), unknown=()):
    return PolicyWindow(day=day, from_hour=start, to_hour=end,
                        present=tuple(present), absent=tuple(absent),
                        unknown=tuple(unknown), kind="rehearsal")


def marks_for(people, day, free_hours=()):
    """Отметки: перечисленные люди свободны в часы, остальные без отметок."""
    table = {}
    for pid in people:
        table[pid] = {(day, hour): True for hour in free_hours}
    return table


def test_каждый_код_даёт_текст():
    """FR-D5: у каждого кода причины есть непустой текст (спека 201 §5.1)."""
    marks = marks_for(range(1, 4), MON, range(18, 20))
    days = [MON]
    required = [1, 2, 3]

    def build_code(code):
        return build(code, marks=marks, days=days, people={1: "Первый"},
                     windows=[], probe_floor=[], probe_short=[], required=required,
                     resolved=None, min_hours=2, day_start=8, day_end=23,
                     extra_text="Занятость зала неизвестна." if code == "venue_unknown" else None)

    seen = 0
    for code in REASONS:
        text = build_code(code)["text"]
        # venue_unknown — с своей строкой аренды, остальные собираются модулем
        assert text, f"код {code} остался без текста"
        seen += 1
    assert seen == len(REASONS)


def test_причина_порога_считает_need():
    """FR-D5: текст too_few_present называет «n из N» и «не меньше need»."""
    marks = marks_for(range(1, 6), MON, range(18, 20))
    for pid in range(6, 13):
        marks[pid] = {}
    best = window(MON, 18, 20, present=(1, 2, 3, 4, 5),
                  unknown=(6, 7, 8, 9, 10, 11, 12))
    explain = build("too_few_present", marks=marks, days=[MON], people={},
                    windows=[], probe_floor=[best], probe_short=[], required=list(range(1, 13)),
                    resolved=None, min_hours=2, day_start=8, day_end=23)
    line = explain["text"][0]
    assert "5 из 12" in line
    assert "не меньше 6" in line, "need = max(2, ⌈12/2⌉) = 6"


def test_блокеров_не_больше_трёх():
    """FR-D5: блокеры сортируются по числу занятых часов, не больше трёх."""
    marks = {
        1: {(MON, hour): False for hour in range(8, 20)},   # 12 занятых часов
        2: {(MON, hour): False for hour in range(8, 15)},   # 7
        3: {(MON, hour): False for hour in range(8, 12)},   # 4
        4: {(MON, hour): False for hour in range(8, 10)},   # 2
    }
    explain = build("all_busy", marks=marks, days=[MON],
                    people={1: "Анна", 2: "Борис", 3: "Вера", 4: "Глеб"},
                    windows=[], probe_floor=[], probe_short=[], required=[1, 2, 3, 4],
                    resolved=None, min_hours=2, day_start=8, day_end=23)
    blockers = explain["blockers"]
    assert len(blockers) == 3
    assert [item["name"] for item in blockers] == ["Анна", "Борис", "Вера"]
    assert blockers[0]["busy_hours"] == 12


def test_ближайшее_свободное_настоящее():
    """FR-D5: nearest_free — первый по времени реальный блок из отметок."""
    probe = [window(TUE, 20, 22, present=(1, 2)),
             window(MON, 18, 19, present=(1, 2))]
    assert nearest_free(probe) == {"day": "2026-11-23", "from_hour": 18,
                                   "to_hour": 19, "hours": 1}
    assert nearest_free([]) is None


def test_объяснение_без_базы():
    """FR-D5: сборщик объяснений — чистая функция, БД не импортирует."""
    import pathlib

    source = pathlib.Path(__file__).resolve().parents[2] / "services" / "tool-api" / "app" / "slot_explain.py"
    text = source.read_text(encoding="utf-8")
    for forbidden in ("psycopg", "app.core", "from .core", "pool"):
        assert forbidden not in text


def test_причина_no_marks_на_пустом_диапазоне():
    """FR-D5: пустой диапазон — no_marks, а не «окон нет» без причины."""
    marks = {1: {}, 2: {}}
    reason = pick_reason(windows=[], probe_floor=[], probe_short=[], marks=marks,
                         days=[MON, TUE], required=[1, 2], resolved=None)
    assert reason == "no_marks"
    explain = build(reason, marks=marks, days=[MON, TUE], people={},
                    windows=[], probe_floor=[], probe_short=[], required=[1, 2],
                    resolved=None, min_hours=2, day_start=8, day_end=23)
    assert explain["text"] and explain["code"] == "no_marks"
