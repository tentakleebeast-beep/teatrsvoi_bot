"""`editable` карточки и `_can_change` — одно правило для карточки, переноса и отмены.

Обоснование: FR-D19, `docs/development/190` §3.3, AC-5…AC-7, `docs/development/202` §3.

Правило одно (решение владельца V-142/V-143): менять событие может администратор,
создатель события или педагог этого тренинга. «Свой тренинг» — тренинг своей
дисциплины; если дисциплина у тренинга не названа, опора — состав события.
Карточка не может показать кнопку «Перенести» там, где эндпоинт ответит 403,
поэтому `_editable` получает уже посчитанный ответ `_can_change`.
"""

from __future__ import annotations

import pytest
from app.api import events as events_api
from app.api import webapp_events

OWNER = {"id": 7, "caps": [], "roles": ["troupe"]}
FOREIGN = {"id": 9, "caps": [], "roles": ["troupe"]}
ADMIN = {"id": 1, "caps": ["*"], "roles": ["admin"]}
TEACHER = {"id": 11, "caps": ["schedule.write"], "roles": ["master"]}

#: `event_plan.discipline_id` — id строки `discipline`, а `teacher_disciplines` — коды.
MUSIC_ID, ACTING_ID = 1, 2


class FakeCursor:
    """Ответ одного запроса: строка или «не нашлось»."""

    def __init__(self, row: dict | None) -> None:
        self.row = row

    def fetchone(self) -> dict | None:
        return self.row


class FakeConn:
    """Соединение для двух запросов `_can_change`: дисциплина по id и дисциплины педагога."""

    def __init__(self, taught: dict[int, list[str]]) -> None:
        self.taught = taught
        self.codes = {MUSIC_ID: "music", ACTING_ID: "acting"}

    def execute(self, sql: str, params: tuple) -> FakeCursor:
        if "select code from discipline" in sql:
            code = self.codes.get(params[0])
            return FakeCursor({"code": code} if code else None)
        return FakeCursor({"teacher_disciplines": self.taught.get(params[0])})


def _conn(*, music: bool = True, acting: bool = False) -> FakeConn:
    taught: dict[int, list[str]] = {}
    if music:
        taught[TEACHER["id"]] = ["music"]
    if acting:
        taught[TEACHER["id"]] = ["acting"]
    return FakeConn(taught)


def _training(discipline_id: int | None, created_by: int = 42,
              participants: list[int] | None = None) -> dict:
    return {"kind": "training", "discipline_id": discipline_id, "created_by": created_by,
            "participant_ids": participants or []}


def test_создатель_и_администратор_переносят() -> None:
    """Прежние случаи не сломаны: создатель и администратор — раньше педагога."""
    conn = _conn()
    assert events_api._can_change(conn, _training(MUSIC_ID, created_by=OWNER["id"]), OWNER)
    assert events_api._can_change(conn, _training(MUSIC_ID, created_by=FOREIGN["id"]), ADMIN)
    assert not events_api._can_change(conn, _training(MUSIC_ID, created_by=42), FOREIGN)


def test_педагог_своей_дисциплины_меняет_тренинг() -> None:
    """D1.1: дисциплина тренинга входит в `teacher_disciplines` — свой тренинг."""
    plan = _training(MUSIC_ID, created_by=FOREIGN["id"])
    assert events_api._can_change(_conn(), plan, TEACHER)
    assert webapp_events._editable(True, "confirmed", FOREIGN["id"], "draft", False,
                                   events_api._can_change(_conn(), plan, TEACHER)) == (True, None)


def test_педагог_чужой_дисциплины_не_меняет_тренинг() -> None:
    """D1.1: чужая дисциплина — `not_your_event`, даже если тренинг не чужой роли."""
    plan = _training(ACTING_ID, created_by=FOREIGN["id"])
    assert not events_api._can_change(_conn(), plan, TEACHER)
    assert webapp_events._editable(True, "confirmed", FOREIGN["id"], "draft", False, False) == \
        (False, "not_your_event")


def test_тренинг_без_дисциплины_опирается_на_состав() -> None:
    """D1.1: дисциплины нет — педагог в составе меняет, не в составе — нет."""
    inside = _training(None, created_by=FOREIGN["id"], participants=[TEACHER["id"]])
    outside = _training(None, created_by=FOREIGN["id"], participants=[OWNER["id"]])
    assert events_api._can_change(_conn(), inside, TEACHER)
    assert not events_api._can_change(_conn(), outside, TEACHER)


def test_актёр_в_составе_тренинга_не_становится_педагогом() -> None:
    """Ветка педагога — только у роли `master`: у актёра нет `schedule.write`."""
    plan = _training(None, created_by=FOREIGN["id"], participants=[OWNER["id"]])
    assert not events_api._can_change(_conn(), plan, OWNER)


def test_репетицию_педагог_по_дисциплине_не_меняет() -> None:
    """D1.1 — правило про тренинг: у репетиции дисциплины нет, состав не повод."""
    plan = {"kind": "rehearsal", "discipline_id": MUSIC_ID,
            "created_by": FOREIGN["id"], "participant_ids": [TEACHER["id"]]}
    assert not events_api._can_change(_conn(), plan, TEACHER)


@pytest.mark.parametrize("case,reason", [
    ("cancelled", "cancelled"),
    ("read", "live_calendar"),
    ("human", "human_event"),
    ("missing", "plan_missing"),
    ("foreign", "not_your_event"),
])
def test_причины_отказа_по_порядку(case, reason) -> None:
    """§3.3: причины не складываются — отвечает первая подходящая.

    У людского события причина одна и в боевом календаре (`human_event`, AC-5):
    оно создано в Google, и «боевой календарь» тут ничего не добавляет.
    """
    can_change = case != "foreign"
    if case == "cancelled":
        result = webapp_events._editable(True, "cancelled", 7, "draft", True, can_change)
    elif case == "read":
        result = webapp_events._editable(True, "confirmed", 7, "read", False, can_change)
    elif case == "human":
        result = webapp_events._editable(False, None, None, "read", False, can_change)
    elif case == "missing":
        result = webapp_events._editable(True, None, None, "draft", False, can_change)
    else:
        result = webapp_events._editable(True, "confirmed", 7, "draft", False, can_change)
    assert result == (False, reason)


def test_боевой_календарь_закрыт_для_всех() -> None:
    """AC-7: `calendar=read` — всегда `false` с `live_calendar`, даже при праве."""
    for can_change in (True, False):
        assert webapp_events._editable(True, "confirmed", 7, "read", False, can_change) == \
            (False, "live_calendar")
