"""Закрытие опроса гасит его приглашения в очереди (notifications 284, 16.12.2026).

Проверяется на живой схеме: `start` кладёт приглашения `kind='poll'`, `close`
переводит ещё не отправленные в `cancelled`, а отправленные (`sent`) оставляет
как были — отправленное не отзывается. Отдельно сверяется шлюз: `poll_run` со
статусом `invited` у закрытого опроса получает шаг с `closed=True` и без кнопок,
то есть повторной отправки вопросов нет. Telegram не дёргается: sender подменён.

Обоснование: FR-G18, `docs/development/162-bot-polls.md` §14.2, §14.6, D10.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import psycopg
import send_notifications as sender
from psycopg.rows import dict_row

from tests.conftest import _test_dsn
from tests.integration.polls_helpers import (
    audience,
    create_poll,
    notifications,
    person,
    token,
    tools,
)


def _setup(client):
    """Админ и два получателя-актёра с Telegram — набор «роль troupe»."""
    with psycopg.connect(_test_dsn()) as conn:
        admin = person(conn, 784081, "Закрытие Админ", "admin")
        person(conn, 784082, "Закрытие Первый", "troupe")
        person(conn, 784083, "Закрытие Второй", "troupe")
        conn.commit()
    headers = token(client, 784081)
    poll_id = create_poll(client, headers)
    audience(client, headers, poll_id, rules=[{"kind": "role", "role": "troupe"}])
    return headers, poll_id, admin


def _mark_sent(chat_id: int) -> None:
    """Одна запись уже ушла до закрытия: `sent` — отправленное не отзывается."""
    with psycopg.connect(_test_dsn(), autocommit=True) as conn:
        conn.execute(
            "update notification set status = 'sent', sent_at = now(), attempts = 1 "
            "where kind = 'poll' and recipient_id = "
            "(select id from participant where tg_chat_id = %s)", (chat_id,))


def test_закрытие_отменяет_неотправленные_приглашения(client):
    headers, poll_id, _admin = _setup(client)
    started = client.post("/webapp/polls/start", headers=headers, json={"poll_id": poll_id})
    assert started.status_code == 200, started.text
    assert started.json()["invited"] == 2
    assert {row["status"] for row in notifications()} == {"scheduled"}

    _mark_sent(784082)
    closed = client.post("/webapp/polls/close", headers=headers, json={"poll_id": poll_id})
    assert closed.status_code == 200, closed.text
    assert closed.json()["status"] == "closed"
    assert closed.json()["cancelled_invites"] == 1

    rows = {row["tg_chat_id"]: row for row in notifications()}
    assert rows[784082]["status"] == "sent", "отправленное приглашение вернули в очередь"
    assert rows[784082]["sent_at"] is not None
    assert rows[784083]["status"] == "cancelled"
    assert rows[784083]["sent_at"] is None
    assert rows[784083]["last_error"] == "опрос закрыт организатором"

    # Отменённую запись рассылка не видит: очередь больше ничего не обещает.
    with psycopg.connect(_test_dsn(), row_factory=dict_row) as conn:
        stats = sender.deliver(
            conn, datetime.now(UTC) + timedelta(hours=1), apply_changes=True,
            sender=lambda *_, **__: (True, ""), out=lambda *_: None)
    assert stats["ready"] == 0 and stats["sent"] == 0


def test_шлюз_закрытого_опроса_не_ведёт_по_шагам(client):
    """`invited` у закрытого опроса: шаг отвечает `closed`, кнопок не появляется."""
    headers, poll_id, _admin = _setup(client)
    client.post("/webapp/polls/start", headers=headers, json={"poll_id": poll_id})
    run_id = next(row["payload"]["run_id"] for row in notifications()
                  if row["tg_chat_id"] == 784082)

    closed = client.post("/webapp/polls/close", headers=headers, json={"poll_id": poll_id})
    assert closed.status_code == 200, closed.text

    step = client.get(f"/tools/polls/step?run_id={run_id}", headers=tools(784082))
    assert step.status_code == 200, step.text
    body = step.json()
    assert body["ok"] is True
    assert body["step"]["closed"] is True
    assert body["step"]["done"] is False
    # Закрытый опрос — одно сообщение без кнопок (§5.4): клавиатуры в шаге нет.
    assert "markup" not in body["step"]
