"""`GET /tools/google/promote`: отчёт автопереноса только для чтения расписания (CU-12).

Обоснование: `docs/development/206` §10.1–§10.2, CU-12; ответы владельца V-145 (отчёт
читает человек) и V-148 (сбой виден в отчёте). Маршрут — чистое чтение: он отдаёт то,
что записал прогон 08:00, и ничего не пишет ни в базу, ни в Google.
"""

from __future__ import annotations

import json

import psycopg

from tests.conftest import TOKEN, _test_dsn


def _headers(chat_id: int) -> dict:
    return {"Authorization": f"Bearer {TOKEN}", "X-Actor-Chat-Id": str(chat_id)}


def _store(report: dict | None) -> None:
    """Положить/убрать отчёт в `app_setting` так же, как это делает прогон."""
    with psycopg.connect(_test_dsn(), autocommit=True) as conn:
        conn.execute("delete from app_setting where key = 'google.promote.report'")
        if report is not None:
            conn.execute("insert into app_setting (key, value) values (%s, %s)",
                         ("google.promote.report", json.dumps(report, ensure_ascii=False)))


def _participant(chat_id: int, name: str) -> int:
    with psycopg.connect(_test_dsn(), autocommit=True) as conn:
        row = conn.execute(
            "insert into participant (tg_chat_id, display_name, person_key, role, status) "
            "values (%s, %s, %s, 'troupe', 'active') returning id",
            (chat_id, name, f"ключ-{chat_id}")).fetchone()
        conn.execute("insert into participant_role (participant_id, role) values (%s, 'troupe')",
                     (row[0],))
        return row[0]


def test_отчёт_отдаётся_с_правом_чтения_расписания(client, auth):
    """Сохранённый JSON возвращается той же формы: экран читает его, а не пересчитывает."""
    report = {"ok": True, "error": None, "started_at": "2026-12-23T08:00:03+04:00",
              "as_of": "2026-12-23T08:00:41+04:00", "dry_run": False,
              "counts": {"promoted": 3, "adopted": 1, "waiting_human": 2, "failed": 1,
                         "live_missing": 0, "skipped_past": 1, "skipped_status": 0,
                         "no_draft": 1},
              "promoted": [], "adopted": [], "waiting_human": [], "failed": [],
              "live_missing": [], "skipped_past": [], "skipped_status": [], "no_draft": []}
    _store(report)

    answer = client.get("/tools/google/promote", headers=auth)

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"ok": True, "report": report}


def test_до_первого_прогона_отчёта_нет(client, auth):
    """`report: null` — прогона ещё не было: нули вместо честного «нет» запрещены."""
    _store(None)

    answer = client.get("/tools/google/promote", headers=auth)

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"ok": True, "report": None}


def test_отчёт_без_права_закрыт(client):
    """Роль без `schedule.read.all` получает 403: отчёт — часть расписания, не общее."""
    participant_id = _participant(791101, "Без Сверки")
    with psycopg.connect(_test_dsn(), autocommit=True) as conn:
        conn.execute("""insert into participant_capability_override
                          (participant_id, capability, allowed, reason)
                        values (%s, 'schedule.read.all', false, 'тест: отчёт закрыт')
                        on conflict (participant_id, capability) do update set allowed = false""",
                     (participant_id,))

    answer = client.get("/tools/google/promote", headers=_headers(791101))

    assert answer.status_code == 403, answer.text
