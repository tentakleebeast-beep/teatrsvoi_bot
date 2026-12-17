"""`POST /tools/google/refresh`: право чтения не удаляет черновики (202 §5, §7 п.2).

Обоснование: `docs/development/202` §5 и §7 (предложение 2), `docs/development/186` §5.3,
V-132 (роль `troupe` читает расписание с миграции 076).

Прогон `calendar.read` без `dry_run` чистит черновики перенесённых событий
(`calendar_sync.scan` → `_clean_draft`), поэтому он требует `schedule.write`
дополнительно к `schedule.read.all`. Экран «Сверить» всегда шлёт `dry_run: true`,
и для него чтения достаточно.
"""

from __future__ import annotations

import psycopg
from app.person_key import make_key
from psycopg.rows import dict_row

from tests.conftest import TOKEN, _test_dsn


class FakeRequest:
    def __init__(self, answer: dict) -> None:
        self.answer = answer

    def execute(self) -> dict:
        return self.answer


class FakeEvents:
    """Боевой календарь пуст: проверяются права, а не расхождения."""

    def list(self, **_params):
        return FakeRequest({"items": []})


class FakeService:
    def events(self) -> FakeEvents:
        return FakeEvents()


def _participant(chat_id: int, name: str, role: str) -> None:
    with psycopg.connect(_test_dsn(), row_factory=dict_row) as conn:
        pid = conn.execute(
            "insert into participant (tg_chat_id, display_name, person_key, role, status) "
            "values (%s, %s, %s, %s, 'active') returning id",
            (chat_id, name, make_key(name), role)).fetchone()["id"]
        conn.execute("insert into participant_role (participant_id, role) values (%s, %s)",
                     (pid, role))
        conn.commit()


def _headers(chat_id: int) -> dict:
    return {"Authorization": f"Bearer {TOKEN}", "X-Actor-Chat-Id": str(chat_id)}


def _refresh(client, monkeypatch, chat_id: int, dry_run: bool) -> int:
    from app import core as api

    monkeypatch.setattr(api, "CALENDAR_ID_READ", "live-calendar")
    monkeypatch.setattr(api, "CALENDAR_ID_DRAFT", "draft-calendar")
    monkeypatch.setattr(api, "_calendar", lambda: FakeService())
    monkeypatch.setattr(api, "_calendar_write", lambda: FakeService())
    answer = client.post("/tools/google/refresh", headers=_headers(chat_id), json={
        "sources": ["calendar.read"], "dry_run": dry_run,
        "window": {"from": "2026-12-01", "to": "2026-12-31"},
    })
    return answer.status_code


def test_актёр_читает_только_сухим_прогоном(client, monkeypatch):
    """`troupe`: чтение и `dry_run: true` — 200; прогон с чисткой — 403."""
    _participant(791001, "Актёр Сверки", "troupe")
    assert _refresh(client, monkeypatch, 791001, dry_run=True) == 200
    assert _refresh(client, monkeypatch, 791001, dry_run=False) == 403


def test_педагог_имеет_запись_и_чистит(client, monkeypatch):
    """`master`: `schedule.write` есть с 061 — оба режима 200."""
    _participant(791002, "Мастер Сверки", "master")
    assert _refresh(client, monkeypatch, 791002, dry_run=True) == 200
    assert _refresh(client, monkeypatch, 791002, dry_run=False) == 200


def test_администратор_имеет_оба_режима(client, monkeypatch):
    _participant(791003, "Админ Сверки", "admin")
    assert _refresh(client, monkeypatch, 791003, dry_run=True) == 200
    assert _refresh(client, monkeypatch, 791003, dry_run=False) == 200
