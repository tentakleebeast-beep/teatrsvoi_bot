"""Уборка брошенных загрузок на живом dev-бакете (docs/development/194 §8.2).

Полный `sweep` на живом бакете здесь не запускается: на dev это 800+ кандидатов, то есть
либо отказ стоп-крана, либо удаление чужих объектов. Проверяются ровно две вещи, которые
подставное хранилище не докажет: `scan` видит настоящий листинг и ничего не удаляет, а
`_purge_one` удаляет настоящий объект. Порядок «замок → `head_of`» на живом пути доказывает
запрос коммита под чужим замком.

Обоснование: FR-K4 (docs/development/86 §5.1), спецификация — docs/development/194.
"""

from __future__ import annotations

import os
import pathlib
import socket
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse

import psycopg
import pytest
from psycopg.rows import dict_row

from tests.conftest import ADMIN_CHAT, _test_dsn
from tests.integration.test_webapp_profile import BOT_TOKEN, init_data

ROOT = pathlib.Path(__file__).resolve().parents[2]

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)
except ImportError:                     # pragma: no cover
    pass

pytestmark = pytest.mark.skipif(
    not os.getenv("STORAGE_ENDPOINT"), reason="Garage не поднят: STORAGE_ENDPOINT не задан")

PDF = b"%PDF-1.7\n" + b"x" * 128


def _headers(client) -> dict:
    from app import core

    core.BOT_TOKEN = BOT_TOKEN
    with psycopg.connect(_test_dsn()) as conn:
        conn.execute(
            "insert into participant_role (participant_id, role)"
            " select id, 'admin' from participant where tg_chat_id = %s"
            " on conflict do nothing", (ADMIN_CHAT,))
        conn.commit()
    token = client.post("/webapp/auth",
                        json={"init_data": init_data(ADMIN_CHAT)}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def _person_id(chat_id: int = ADMIN_CHAT) -> int:
    """Участник для ключа p<id>/...: в тесте без `client` его ещё никто не создал."""
    with psycopg.connect(_test_dsn()) as conn:
        row = conn.execute(
            "insert into participant (tg_chat_id, display_name, person_key, role, status)"
            " values (%s, 'Уборка файлов', %s, 'troupe', 'active')"
            " on conflict (tg_chat_id) do update"
            " set display_name = participant.display_name returning id",
            (chat_id, f"уборка-файлов-{chat_id}")).fetchone()
        conn.commit()
        return int(row[0])


def _drop(key: str) -> None:
    from app import files_store

    try:
        files_store.storage().delete_object(Bucket=files_store.bucket_private(), Key=key)
    except Exception:                   # noqa: BLE001 — уборка не должна ронять тест
        pass


def test_scan_на_живом_бакете_не_удаляет(test_db) -> None:
    """Сводка считается по настоящему листингу, и листинг до/после совпадает."""
    from app import files_orphans

    before, _ = files_orphans.listing()
    with psycopg.connect(_test_dsn(), autocommit=True, row_factory=dict_row) as conn:
        result = files_orphans.scan(conn)
    after, _ = files_orphans.listing()

    assert result.scanned == len(before) == len(after)
    assert result.scanned_bytes == sum(item.size for item in after)
    assert result.in_shape + result.outside_shape == result.scanned
    assert result.keys_missing <= result.db_rows


def test_свип_удаляет_свой_объект(test_db) -> None:
    """`_purge_one` убирает настоящий объект: после него `head_of` отдаёт None."""
    from app import files_orphans, files_store

    key = files_store.object_key(_person_id(), ".pdf")
    bucket = files_store.bucket_private()
    files_store.storage().put_object(Bucket=bucket, Key=key, Body=PDF,
                                     ContentLength=len(PDF), ContentType="application/pdf")
    try:
        assert files_store.head_of(key) is not None
        orphan = files_orphans.Orphan(key=key, size=len(PDF),
                                      modified=datetime.now(timezone.utc),
                                      age_hours=48.0, owner_id=None)
        with psycopg.connect(_test_dsn(), autocommit=True, row_factory=dict_row) as conn:
            assert files_orphans._purge_one(conn, orphan, bucket) == "deleted"
        assert files_store.head_of(key) is None
    finally:
        _drop(key)


def test_коммит_ждёт_замок_и_отвечает_404(client) -> None:
    """Замок берётся **до** `head_of`: чужой держатель даёт ожидание ~5 с и 404."""
    from app import files_store

    headers = _headers(client)
    key = f"p{_person_id()}/{uuid.uuid4().hex}.pdf"
    holder = psycopg.connect(_test_dsn(), autocommit=True)
    holder.execute("begin")
    holder.execute("select pg_advisory_xact_lock(%s, hashtext(%s))",
                   (files_store.UPLOAD_LOCK_NS, key))
    started = time.monotonic()
    try:
        response = client.post("/webapp/files/commit",
                               json={"object_key": key, "name": "поздно.pdf"},
                               headers=headers)
    finally:
        holder.rollback()
        holder.close()
    waited = time.monotonic() - started

    assert response.status_code == 404
    assert response.json()["code"] == "file_not_uploaded"
    assert response.json()["detail"] == files_store.UPLOAD_NOT_FINISHED
    assert waited >= 4.0, f"замок не ждали: {waited:.2f} с"


def test_обрыв_put_не_создаёт_объекта(client, cleanup) -> None:
    """Недокачанный PUT мусора не оставляет: объекта нет — уборке нечего считать."""
    from app import files_store

    headers = _headers(client)
    presign = client.post("/webapp/files/presign",
                          json={"name": "обрыв.pdf", "mime": "application/pdf",
                                "size": 4096}, headers=headers).json()
    assert presign.get("ok"), presign
    key = presign["object_key"]
    cleanup.append(key)

    url = urlparse(presign["upload_url"])
    connection = socket.create_connection((url.hostname, url.port), timeout=10)
    try:
        target = url.path + (f"?{url.query}" if url.query else "")
        connection.sendall(
            f"PUT {target} HTTP/1.1\r\nHost: {url.hostname}\r\n"
            f"Content-Type: application/pdf\r\nContent-Length: 4096\r\n\r\n".encode()
            + b"x" * 100)
    finally:
        connection.close()
    time.sleep(0.5)

    assert files_store.head_of(key) is None


@pytest.fixture()
def cleanup():
    keys: list[str] = []
    yield keys
    for key in keys:
        _drop(key)
