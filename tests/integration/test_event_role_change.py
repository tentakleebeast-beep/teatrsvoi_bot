"""Роли события: педагог своего тренинга отменяет, чужого — получает 403 (202 §3).

Обоснование: FR-D19, решение владельца V-142/V-143, `docs/development/202` §3,
`docs/architecture/140` (роль педагога).

Проверяется на живом API: `POST /tools/events/cancel` зовёт `_can_change` — то же
правило, что карточка и перенос. Событие без `gcal_event_id` в календарь не ходит,
поэтому заглушка Google здесь не нужна. «Свой тренинг» — тренинг своей дисциплины;
при пустой дисциплине опора — состав события.
"""

from __future__ import annotations

import psycopg
from app.person_key import make_key
from psycopg.rows import dict_row

from tests.conftest import TOKEN, _test_dsn

START = "2026-12-28T18:00:00+04"
END = "2026-12-28T20:00:00+04"


def _participant(conn, chat_id: int, name: str, role: str = "troupe") -> int:
    pid = conn.execute(
        "insert into participant (tg_chat_id, display_name, person_key, role, status) "
        "values (%s, %s, %s, %s, 'active') returning id",
        (chat_id, name, make_key(name), role)).fetchone()["id"]
    conn.execute("insert into participant_role (participant_id, role) values (%s, %s)",
                 (pid, role))
    conn.commit()
    return pid


def _teach(conn, pid: int, code: str) -> None:
    conn.execute("insert into participant_discipline (participant_id, discipline_id, relation) "
                 "select %s, id, 'teacher' from discipline where code = %s "
                 "on conflict (participant_id, discipline_id) "
                 "do update set relation = 'teacher'", (pid, code))
    conn.commit()


def _discipline_id(conn, code: str) -> int:
    return conn.execute("select id from discipline where code = %s", (code,)).fetchone()["id"]


def _plan(conn, created_by: int, *,
          discipline: str | None = None, participants: list[int] | None = None) -> int:
    discipline_id = _discipline_id(conn, discipline) if discipline else None
    row = conn.execute(
        """insert into event_plan (title, kind, starts_at, ends_at, participant_ids,
                                   status, created_by, discipline_id)
           values ('Тренинг ролей', 'training', %s, %s, %s, 'confirmed', %s, %s)
           returning id""",
        (START, END, participants or [], created_by, discipline_id)).fetchone()
    conn.commit()
    return row["id"]


def _headers(chat_id: int) -> dict:
    return {"Authorization": f"Bearer {TOKEN}", "X-Actor-Chat-Id": str(chat_id)}


def _cancel(client, chat_id: int, event_id: int) -> int:
    return client.post("/tools/events/cancel", headers=_headers(chat_id),
                       json={"event_id": event_id}).status_code


def test_педагог_отменяет_тренинг_своей_дисциплины(client):
    """Организатор создал тренинг музыки — педагог музыки отменяет его сам (V-143)."""
    with psycopg.connect(_test_dsn(), row_factory=dict_row) as conn:
        admin = _participant(conn, 781000, "Админ Ролей", role="admin")
        teacher = _participant(conn, 781001, "Мастер Музыки", role="master")
        _teach(conn, teacher, "music")
        event_id = _plan(conn, admin, discipline="music")

    assert _cancel(client, 781001, event_id) == 200

    with psycopg.connect(_test_dsn(), autocommit=True) as conn:
        assert conn.execute("select status from event_plan where id = %s",
                             (event_id,)).fetchone()[0] == "cancelled"


def test_педагог_чужой_дисциплины_получает_403(client):
    """Чужой тренинг чужой дисциплины — `not_your_event`, база не меняется."""
    with psycopg.connect(_test_dsn(), row_factory=dict_row) as conn:
        admin = _participant(conn, 781010, "Админ Чужой", role="admin")
        teacher = _participant(conn, 781011, "Мастер Музыки", role="master")
        _teach(conn, teacher, "music")
        event_id = _plan(conn, admin, discipline="acting")

    answer = client.post("/tools/events/cancel", headers=_headers(781011),
                         json={"event_id": event_id})
    assert answer.status_code == 403
    assert answer.json()["detail"] == "not_your_event"

    with psycopg.connect(_test_dsn(), autocommit=True) as conn:
        assert conn.execute("select status from event_plan where id = %s",
                             (event_id,)).fetchone()[0] == "confirmed"


def test_тренинг_без_дисциплины_отменяет_педагог_в_составе(client):
    """D1.1: дисциплины нет — опора на состав события."""
    with psycopg.connect(_test_dsn(), row_factory=dict_row) as conn:
        admin = _participant(conn, 781020, "Админ Состава", role="admin")
        teacher = _participant(conn, 781021, "Мастер Состава", role="master")
        actor = _participant(conn, 781022, "Актёр Состава")
        _teach(conn, teacher, "music")
        inside = _plan(conn, admin, participants=[teacher, actor])

    assert _cancel(client, 781021, inside) == 200


def test_тренинг_без_дисциплины_чужой_состав_403(client):
    """Педагог не в составе тренинг без дисциплины не меняет."""
    with psycopg.connect(_test_dsn(), row_factory=dict_row) as conn:
        admin = _participant(conn, 781030, "Админ Чужого Состава", role="admin")
        teacher = _participant(conn, 781031, "Мастер Без Состава", role="master")
        actor = _participant(conn, 781032, "Актёр Чужого Состава")
        _teach(conn, teacher, "music")
        event_id = _plan(conn, admin, participants=[actor])

    assert _cancel(client, 781031, event_id) == 403
