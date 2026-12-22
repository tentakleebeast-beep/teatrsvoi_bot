"""Событие уже в боевом календаре: перенос и отмена из бота отказывают (CU-15).

Обоснование: `docs/development/206` §12 (защита от «тихой лжи» после автопереноса),
V-145 и V-146 «б» (правка и отмена своих событий в боевом — отдельная карта).

После автопереноса `event_plan.gcal_event_id` пуст, а `gcal_live_event_id` заполнен.
Без отказа `POST /tools/events/move` и `/cancel` меняли бы только базу: человек видел бы
«перенесено»/«отменено», а событие в Google осталось бы на старом времени или живым.
Отказ — 409 `live_calendar` и **до** любых обращений к Google, уведомлений и записи.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime

import pytest
from app import core
from app.api import events as events_api
from app.errors import ApiError

START = datetime(2026, 12, 24, 19, 0, tzinfo=core.TZ)


class FakeConn:
    """Соединение с одной строкой `event_plan`; любая запись — провал теста."""

    def __init__(self, plan: dict) -> None:
        self.plan = plan
        self.calls: list[str] = []

    def execute(self, sql, params=None):
        text = " ".join(sql.split())
        self.calls.append(text)
        return self

    def fetchone(self):
        return self.plan

    def fetchall(self):
        return []

    def writes(self) -> list[str]:
        return [sql for sql in self.calls
                if sql.startswith(("insert into", "update", "delete"))]


class FakePool:
    def __init__(self, conn: FakeConn) -> None:
        self.conn = conn

    @contextmanager
    def connection(self):
        yield self.conn


class BrokenService:
    """Любое обращение к Google — провал: отказ обязан случиться раньше."""

    def events(self):
        raise AssertionError("до Google дело дойти не должно")


def _plan(**overrides) -> dict:
    plan = {"id": 412, "title": "Жизнь насекомых", "kind": "show", "status": "confirmed",
            "starts_at": START, "ends_at": START.replace(hour=21),
            "location": "stage", "participant_ids": [7, 8], "created_by": 7,
            "gcal_event_id": None, "gcal_calendar_id": "read",
            "gcal_live_event_id": "live-1", "promoted_at": START}
    plan.update(overrides)
    return plan


def _install(monkeypatch, plan: dict) -> tuple[FakeConn, BrokenService]:
    conn = FakeConn(plan)
    service = BrokenService()
    monkeypatch.setattr(core, "pool", FakePool(conn))
    monkeypatch.setattr(core, "_calendar_write", lambda: service)
    monkeypatch.setattr(core, "_calendar", lambda: service)
    return conn, service


def test_перенос_перенесённого_отказывает_живым_календарём(monkeypatch):
    """`/tools/events/move` для плана с боевой копией — 409 `live_calendar`, база цела."""
    conn, _service = _install(monkeypatch, _plan())
    who = {"id": 7, "caps": ["*"], "roles": ["org"]}

    with pytest.raises(ApiError) as caught:
        events_api.events_move(events_api.EventMoveIn(event_id=412, from_hour=20), who)

    assert caught.value.status_code == 409
    assert caught.value.code == "live_calendar"
    assert conn.writes() == [], "отказ пришёл после записи в базу"
    assert not [sql for sql in conn.calls if sql.startswith("insert into notification")]


def test_отмена_перенесённого_отказывает_живым_календарём(monkeypatch):
    """`/tools/events/cancel` для плана с боевой копией — то же: 409 и никаких следов."""
    conn, _service = _install(monkeypatch, _plan())
    who = {"id": 7, "caps": ["*"], "roles": ["org"]}

    with pytest.raises(ApiError) as caught:
        events_api.events_cancel(events_api.EventCancelIn(event_id=412), who)

    assert caught.value.status_code == 409
    assert caught.value.code == "live_calendar"
    assert conn.writes() == [], "отмена записала в базу вместо отказа"
    assert not [sql for sql in conn.calls if sql.startswith("insert into notification")]
    assert not [sql for sql in conn.calls if sql.startswith("insert into audit_event")]


def test_план_без_боевой_копии_проверку_проходит(monkeypatch):
    """Контроль обратной стороны: у обычного черновика отказа нет.

    Проверяется сама функция отказа, а не весь `events_cancel`: дальше по коду нужны
    Google и транзакция, а предмет этого теста — граница «своё уже в боевом».
    """
    assert events_api._live_marker(_plan()) == "live-1"
    assert events_api._live_marker(_plan(gcal_live_event_id=None)) is None
    events_api._refuse_live_calendar(_plan(gcal_live_event_id=None))
