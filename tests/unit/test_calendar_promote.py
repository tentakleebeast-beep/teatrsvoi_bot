"""Автоперенос черновика в боевой календарь: только свои, только неизменённые (206 §15–§16).

Обоснование: ответы владельца V-145…V-148 (`docs/reports/74-questions.md` строки 155–158),
спецификация `docs/development/206` §4–§11, критерии приёмки CU-1…CU-11.

Каждый тест — в терминах вызовов подменённого клиента Google и состояния строки
`event_plan`: «работает правильно» не проверяется, проверяются адрес вызова, тело
`insert`, `sendUpdates`, число строк `notification` и поля плана после прогона.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from app import calendar_promote, core, google_targets
from app.errors import ApiError

from tests.conftest import google_error

#: Событие «завтра»: прогон 23.12.2026 в 08:00 его берёт, а создано оно 22.12.
START = datetime(2026, 12, 24, 19, 0, tzinfo=core.TZ)
END = datetime(2026, 12, 24, 21, 30, tzinfo=core.TZ)
NOW = datetime(2026, 12, 23, 8, 0, tzinfo=core.TZ)
CREATED = datetime(2026, 12, 22, 10, 0, tzinfo=core.TZ)

TYPES = [{"code": "show", "letter": "С", "title": "Спектакль", "color_id": 11,
          "sort_order": 10, "is_active": True}]


class FakeConn:
    """Соединение без БД: планы, аудит, типы и журнал поставленных уведомлений."""

    def __init__(self, plans: list[dict], audits: list[dict] | None = None,
                 admins: list[dict] | None = None) -> None:
        self.plans = plans
        self.audits = audits or []
        self.admins = admins or []
        self.calls: list[tuple[str, tuple]] = []
        self.seen_notifications: set[tuple] = set()
        self._last = ""

    def execute(self, sql, params=None):
        self._last = " ".join(sql.split())
        self.calls.append((self._last, params or ()))
        return self

    def fetchall(self):
        text = self._last
        if "from calendar_event_type" in text:
            return TYPES
        if text.startswith("select id, title, kind, status"):
            return self.plans
        if "from audit_event" in text:
            return self.audits
        if "role = 'admin'" in text:
            return self.admins
        return []

    def fetchone(self):
        if self._last.startswith("insert into notification"):
            _, params = self.calls[-1]
            key = (params[3], params[0])
            if key in self.seen_notifications:
                return None
            self.seen_notifications.add(key)
            return {"id": len(self.seen_notifications)}
        return None

    def audits_written(self) -> list[str]:
        return [params[3] for sql, params in self.calls
                if sql.startswith("insert into audit_event") and len(params) > 3]

    def notices(self) -> list[tuple]:
        return [(sql, params) for sql, params in self.calls
                if sql.startswith("insert into notification")]

    def updated_plans(self) -> list[tuple]:
        return [(sql, params) for sql, params in self.calls
                if sql.startswith("update event_plan")]


class FakeRequest:
    def __init__(self, answer: dict | None = None, error: Exception | None = None) -> None:
        self.answer = answer or {}
        self.error = error

    def execute(self):
        if self.error:
            raise self.error
        return self.answer


class FakeEvents:
    """Журнал `events.*` и `calendarList.get` одного календаря."""

    def __init__(self, items: list[dict], *, role: str = "writer",
                 insert_error: Exception | None = None, insert_id: str = "live-1") -> None:
        self.items = items
        self.role = role
        self.insert_error = insert_error
        self.insert_id = insert_id
        self.inserts: list[dict] = []
        self.deleted: list[tuple[str, str]] = []
        self.updated: list[tuple[str, str]] = []
        self.listed: list[dict] = []

    def list(self, **params):
        self.listed.append(params)
        return FakeRequest({"items": self.items})

    def insert(self, calendarId=None, body=None, **kwargs):
        self.inserts.append({"calendar": calendarId, "body": body, **kwargs})
        return FakeRequest({"id": self.insert_id}, self.insert_error)

    def delete(self, calendarId=None, eventId=None, **_kwargs):
        self.deleted.append((calendarId, eventId))
        return FakeRequest({})

    def update(self, calendarId=None, eventId=None, body=None, **_kwargs):
        self.updated.append((calendarId, eventId))
        return FakeRequest({"id": eventId})


class FakeCalendarList:
    def __init__(self, role: str | None) -> None:
        self.role = role

    def get(self, calendarId=None):
        return FakeRequest({"accessRole": self.role} if self.role else {})


class FakeService:
    def __init__(self, events: FakeEvents) -> None:
        self._events = events
        self._calendar_list = FakeCalendarList(events.role)

    def events(self):
        return self._events

    def calendarList(self):
        return self._calendar_list


def _plan(**overrides) -> dict:
    plan = {"id": 412, "title": "Жизнь насекомых", "kind": "show", "status": "confirmed",
            "starts_at": START, "ends_at": END, "location": "Сцена",
            "created_by": 7, "participant_ids": [7, 8], "gcal_event_id": "draft-1",
            "gcal_calendar_id": "draft", "gcal_live_event_id": None,
            "promoted_at": None, "created_at": CREATED}
    plan.update(overrides)
    return plan


def _draft(plan_id: int = 412, *, start: datetime = START, summary: str = "[С] Жизнь насекомых",
           **private_extra) -> dict:
    private = {"svoi_event_id": str(plan_id), "svoi_kind": "show",
               "svoi_source": "tool-api", "svoi_venue": "stage", **private_extra}
    return {"id": "draft-1", "summary": summary, "status": "confirmed",
            "start": {"dateTime": start.isoformat(), "timeZone": "Europe/Samara"},
            "end": {"dateTime": END.isoformat(), "timeZone": "Europe/Samara"},
            "location": "Сцена", "extendedProperties": {"private": private}}


def _run(monkeypatch, conn: FakeConn, *, live: list[dict] | None = None,
         drafts: list[dict] | None = None, role: str = "writer",
         insert_error: Exception | None = None, dry_run: bool = False):
    monkeypatch.setattr(core, "CALENDAR_ID_READ", "live-calendar")
    monkeypatch.setattr(core, "CALENDAR_ID_DRAFT", "draft-calendar")
    monkeypatch.setattr(google_targets, "google_mode", lambda _conn=None: "transitional")
    live_events = FakeEvents(live or [], role=role, insert_error=insert_error)
    draft_events = FakeEvents(drafts or [])
    report = calendar_promote.run(conn, live_service=FakeService(live_events),
                                  draft_service=FakeService(draft_events),
                                  dry_run=dry_run, now=NOW)
    return report, live_events, draft_events


def test_перенос_вставляет_в_боевой_с_меткой_и_без_приглашений(monkeypatch):
    """CU-2, CU-3: тело `insert` несёт метку плана, все приватные свойства и ни одного
    приглашения; `sendUpdates="none"`, иначе Google разошлёт письма участникам."""
    conn = FakeConn([_plan()])
    report, live, _draft_events = _run(monkeypatch, conn, drafts=[_draft()])

    assert report["counts"]["promoted"] == 1, report
    assert len(live.inserts) == 1, live.inserts
    sent = live.inserts[0]
    assert sent["calendar"] == "live-calendar", "перенос ушёл не в боевой календарь"
    assert sent["sendUpdates"] == "none", "Google разошлёт приглашения вместо бота"
    body = sent["body"]
    private = body["extendedProperties"]["private"]
    assert private["svoi_event_id"] == "412"
    assert private["svoi_kind"] == "show" and private["svoi_venue"] == "stage"
    assert "attendees" not in body, "участники — не дело переноса"
    assert body["summary"] == "[С] Жизнь насекомых"


def test_описание_из_черновика_переносится(monkeypatch):
    """CU-4, V-149: `description` живёт только в Google, поэтому едет из черновика."""
    conn = FakeConn([_plan()])
    draft = _draft()
    draft["description"] = "Сбор труппы в 18:30"
    _report, live, _ = _run(monkeypatch, conn, drafts=[draft])

    assert live.inserts[0]["body"]["description"] == "Сбор труппы в 18:30"


def test_перенос_чистит_черновик_и_помечает_план(monkeypatch):
    """CU-5: черновик удалён один раз, план помнит боевую копию и момент переноса."""
    conn = FakeConn([_plan()])
    report, _live, drafts = _run(monkeypatch, conn, drafts=[_draft()])

    assert drafts.deleted == [("draft-calendar", "draft-1")]
    update_sql, params = conn.updated_plans()[0]
    assert "gcal_live_event_id" in update_sql and "promoted_at" in update_sql
    assert params[0] == "live-1" and params[3] == 412
    assert "event.promote" in conn.audits_written()
    assert report["promoted"][0]["live_event_id"] == "live-1"


def test_повторный_прогон_не_вставляет_второй_раз(monkeypatch):
    """CU-6: план с `promoted_at` в кандидаты не попадает — второго `insert` нет."""
    conn = FakeConn([_plan(gcal_event_id=None, gcal_calendar_id="read",
                           gcal_live_event_id="live-1", promoted_at=NOW)])
    live_items = [{"id": "live-1", "status": "confirmed",
                   "extendedProperties": {"private": {"svoi_event_id": "412"}}}]
    report, live, _ = _run(monkeypatch, conn, live=live_items)

    assert live.inserts == [], "событие уже перенесено — дубль создавать нельзя"
    assert report["counts"]["promoted"] == 0


def test_маркер_уже_в_боевом_усыновляется_без_вставки(monkeypatch):
    """CU-6: метка нашлась в боевом (сбой между `insert` и `UPDATE`) — усыновление."""
    conn = FakeConn([_plan()])
    live_items = [{"id": "live-9", "status": "confirmed",
                   "extendedProperties": {"private": {"svoi_event_id": "412"}}}]
    report, live, drafts = _run(monkeypatch, conn, live=live_items, drafts=[_draft()])

    assert live.inserts == [], "усыновление не вставляет второе событие"
    assert drafts.deleted == [("draft-calendar", "draft-1")]
    assert conn.updated_plans()[0][1][0] == "live-9"
    assert "event.promote_adopted" in conn.audits_written()
    assert report["counts"]["adopted"] == 1


def test_чужое_событие_в_черновом_не_переносится(monkeypatch):
    """CU-1: в черновом окне только чужое событие — наш план остаётся без переноса."""
    conn = FakeConn([_plan()])
    report, live, _ = _run(monkeypatch, conn, drafts=[_draft(plan_id=999)])

    assert live.inserts == [], "перенос по чужому событию запрещён"
    assert report["counts"]["no_draft"] == 1


def test_событие_без_строки_в_базе_не_переносится(monkeypatch):
    """CU-1: метка-сирота в черновом — не повод что-то писать, плана нет."""
    conn = FakeConn([])
    report, live, _ = _run(monkeypatch, conn, drafts=[_draft(plan_id=777)])

    assert live.inserts == [] and report["counts"]["promoted"] == 0


def test_созданное_сегодня_ждёт_следующего_утра(monkeypatch):
    """CU-7, V-147: `created_at` сегодня — окно правки ещё открыто, переноса нет."""
    conn = FakeConn([_plan(created_at=datetime(2026, 12, 23, 4, 5, tzinfo=core.TZ))])
    report, live, _ = _run(monkeypatch, conn, drafts=[_draft()])

    assert live.inserts == []
    assert report["counts"]["promoted"] == 0


def test_созданное_вчера_вечером_переносится(monkeypatch):
    """CU-7: созданное вчера в 23:55 попадает в сегодняшний прогон 08:00."""
    conn = FakeConn([_plan(created_at=datetime(2026, 12, 22, 23, 55, tzinfo=core.TZ))])
    report, live, _ = _run(monkeypatch, conn, drafts=[_draft()])

    assert report["counts"]["promoted"] == 1
    assert len(live.inserts) == 1


def test_прошедшее_событие_пропускается(monkeypatch):
    """CU-7: начало в прошлом — `skipped_past`, 0 `insert`."""
    conn = FakeConn([_plan(starts_at=datetime(2026, 12, 22, 19, 0, tzinfo=core.TZ),
                           ends_at=datetime(2026, 12, 22, 21, 0, tzinfo=core.TZ))])
    report, live, _ = _run(monkeypatch, conn, drafts=[_draft()])

    assert live.inserts == []
    assert report["counts"]["skipped_past"] == 1


def test_отменённое_не_переносится(monkeypatch):
    """CU-7: `status=cancelled` — `skipped_status`, событие остаётся человеку."""
    conn = FakeConn([_plan(status="cancelled")])
    report, live, _ = _run(monkeypatch, conn, drafts=[_draft()])

    assert live.inserts == []
    assert report["counts"]["skipped_status"] == 1


def test_перенесённое_после_создания_ждёт_человека(monkeypatch):
    """CU-8: аудит `event.move` новее `created_at` — событие менялось, бот не трогает."""
    conn = FakeConn([_plan()], audits=[{"entity_id": "412",
                                        "changed_at": CREATED + timedelta(hours=2)}])
    report, live, _ = _run(monkeypatch, conn, drafts=[_draft()])

    assert live.inserts == [], "менявшееся событие переносит человек"
    assert report["waiting_human"][0]["reason"] == "changed"


def test_правка_черновика_в_google_ждёт_человека(monkeypatch):
    """CU-8: время в черновике разошлось с базой — правку в Google бот не перетирает."""
    conn = FakeConn([_plan()])
    moved = _draft(start=START + timedelta(hours=1))
    report, live, _ = _run(monkeypatch, conn, drafts=[moved])

    assert live.inserts == []
    assert report["waiting_human"][0]["plan_id"] == 412


def test_перекраска_не_считается_изменением(monkeypatch):
    """CU-8: другой `colorId` — действие бота по настройке типа, а не правка события."""
    conn = FakeConn([_plan()])
    recolored = _draft()
    recolored["colorId"] = "11"
    report, live, _ = _run(monkeypatch, conn, drafts=[recolored])

    assert report["counts"]["promoted"] == 1
    assert live.inserts[0]["body"]["colorId"] == "11"


def test_сбой_вставки_уведомляет_организатора_и_оставляет_черновик(monkeypatch):
    """CU-9, V-148: отказ Google — черновик жив, план не помечен, организатор в курсе."""
    conn = FakeConn([_plan()])
    report, live, drafts = _run(monkeypatch, conn, drafts=[_draft()],
                                insert_error=google_error(403))

    assert drafts.deleted == [], "при сбое вставки черновик остаётся человеку"
    assert conn.updated_plans() == []
    assert report["failed"][0]["code"] == "forbidden"
    notice_sql, params = conn.notices()[0]
    assert params[1] == "event_promote_failed"
    assert params[0] == 7, "сообщение — организатору события"
    assert params[3] == "event:412:promote_failed:forbidden"
    assert "event.promote_failed" in conn.audits_written()


def test_повторный_тот_же_сбой_не_дублирует_уведомление(monkeypatch):
    """CU-9: второй прогон с тем же кодом пробует снова, но молчит (ключ дедупа)."""
    conn = FakeConn([_plan()])
    _run(monkeypatch, conn, drafts=[_draft()], insert_error=google_error(503))
    _report, live, _ = _run(monkeypatch, conn, drafts=[_draft()],
                            insert_error=google_error(503))

    assert len(live.inserts) == 1, "попытка повторяется каждый день"
    assert len(conn.seen_notifications) == 1, "второе сообщение о том же сбое — спам"


def test_нет_прав_останавливает_прогон_до_записи(monkeypatch):
    """CU-10: без роли «Редактор» — 0 пишущих вызовов, `no_access` и одно сообщение."""
    conn = FakeConn([_plan()])
    report, live, drafts = _run(monkeypatch, conn, drafts=[_draft()], role="reader")

    assert live.inserts == [] and drafts.deleted == []
    assert live.listed == [], "без прав незачем читать боевой календарь"
    assert report["error"] == "no_access"
    assert len(conn.notices()) == 1
    assert conn.notices()[0][1][1] == "event_promote_no_access"
    assert conn.notices()[0][1][3] == "promote:no_access:2026-12-23"
    assert "event.promote_no_access" in conn.audits_written()


def test_удалённое_в_боевом_не_восстанавливается(monkeypatch):
    """CU-11: событие удалили в боевом после переноса — бот не создаёт его заново."""
    conn = FakeConn([_plan(gcal_event_id=None, gcal_calendar_id="read",
                           gcal_live_event_id="gone", promoted_at=CREATED)])
    report, live, _ = _run(monkeypatch, conn, live=[])

    assert live.inserts == [], "удалённое человеком не восстанавливаем"
    assert report["counts"]["live_missing"] == 1
    assert conn.notices()[0][1][3] == "event:412:live_missing"
    assert "event.live_missing" in conn.audits_written()


def test_чужое_событие_в_боевом_не_трогается_даже_при_совпадении_времени(monkeypatch):
    """CU-1: в боевом есть событие с тем же временем и названием, но без метки.

    Бот создаёт свою копию с меткой (это и есть перенос), но не правит и не удаляет
    чужое событие: ни `update`, ни `patch`, ни `delete` по его id не уходит.
    """
    conn = FakeConn([_plan()])
    foreign = {"id": "foreign-1", "summary": "[С] Жизнь насекомых", "status": "confirmed",
               "start": {"dateTime": START.isoformat()},
               "end": {"dateTime": END.isoformat()},
               "extendedProperties": {"private": {"чужое": "да"}}}
    report, live, _ = _run(monkeypatch, conn, live=[foreign], drafts=[_draft()])

    touched = {event for _calendar, event in live.updated + live.deleted}
    assert "foreign-1" not in touched, "чужое событие боевого календаря тронуто"
    assert live.updated == [] and live.deleted == []
    assert report["counts"]["promoted"] == 1
    assert live.inserts[0]["body"]["extendedProperties"]["private"]["svoi_event_id"] == "412"


def test_dry_run_ничего_не_пишет(monkeypatch):
    """Ручной прогон без `--apply`: отчёт строится, Google и база не меняются."""
    conn = FakeConn([_plan()])
    report, live, drafts = _run(monkeypatch, conn, drafts=[_draft()], dry_run=True)

    assert live.inserts == [] and drafts.deleted == []
    assert conn.updated_plans() == []
    assert not [sql for sql, _ in conn.calls if sql.startswith("insert into app_setting")]
    assert report["counts"]["promoted"] == 1


def test_событие_без_черновика_в_базе_не_переносится():
    """`plan_run` без Google: план без `gcal_event_id` — `no_draft`, а не догадка."""
    conn = FakeConn([_plan(gcal_event_id=None)])
    plan = calendar_promote.plan_run(conn, now=NOW)

    assert plan["ready"] == []
    assert plan["skipped"][0]["reason"] == "no_draft"


def test_план_прогона_отделяет_ждущих_и_готовых():
    """`plan_run` — то, что человек видит до `--apply`: готовые и ожидающие причины."""
    conn = FakeConn([_plan(), _plan(id=413, title="Репетиция",
                                    created_at=datetime(2026, 12, 23, 4, 5,
                                                        tzinfo=core.TZ))])
    plan = calendar_promote.plan_run(conn, now=NOW)

    assert [item["plan_id"] for item in plan["ready"]] == [412]
    assert plan["waiting"][0]["reason"] == "created_today"


def test_нет_адреса_боевого_календаря_останавливает_прогон(monkeypatch):
    """Адрес календаря не настроен — отчёт с кодом, ни одного вызова Google."""
    conn = FakeConn([_plan()])
    monkeypatch.setattr(core, "CALENDAR_ID_READ", "")
    report = calendar_promote.run(conn, live_service=FakeService(FakeEvents([])),
                                  draft_service=FakeService(FakeEvents([])), now=NOW)

    assert report["ok"] is False
    assert report["error"] == "write_target_unset"


def test_метка_не_совпала_с_планом_не_пишется(monkeypatch):
    """CU-1: тело вставки собирается только с меткой `str(plan.id)`; иначе — ошибка."""
    draft = _draft()
    with pytest.raises(ApiError) as caught:
        calendar_promote._promote_body(draft, 999)
    assert caught.value.code == "not_bot_event"
