"""Уборка брошенных загрузок: правила FR-K4 на тестовой БД (docs/development/194 §8.1).

Хранилище подставное: подменены оба seam'а модуля — `files_store.storage` и
`files_store.bucket_private`. Поэтому ни один тест здесь не требует Garage, только
Postgres (его в CI даёт шаг интеграционных тестов).

Обоснование: FR-K4 (docs/development/86 §5.1), спецификация — docs/development/194.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from botocore.exceptions import ClientError
from psycopg.rows import dict_row

from tests.conftest import _test_dsn

BUCKET = "svoi-test"
OWNER = 9001                      # префикс ключа p9001/...: по нему же чистим строки


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _key(ext: str = ".pdf") -> str:
    return f"p{OWNER}/{uuid.uuid4().hex}{ext}"


class FakeStorage:
    """Минимум S3-клиента: листинг с пагинатором, удаление и отказ на заданном ключе."""

    def __init__(self, bucket: str) -> None:
        self.bucket = bucket
        self.objects: dict[str, tuple[int, datetime]] = {}
        self.deleted: list[str] = []
        self.fail: set[str] = set()

    def add(self, key: str, *, size: int = 100, age_hours: float = 0.0) -> str:
        self.objects[key] = (size, _now() - timedelta(hours=age_hours))
        return key

    def get_paginator(self, name: str):
        assert name == "list_objects_v2"
        storage = self

        class _Paginator:
            def paginate(self, **kwargs):
                assert kwargs["Bucket"] == storage.bucket
                contents = [{"Key": key, "Size": size, "LastModified": modified}
                            for key, (size, modified) in sorted(storage.objects.items())]
                return [{"Contents": contents}] if contents else [{}]

        return _Paginator()

    def delete_object(self, Bucket, Key):        # noqa: N803 — имена параметров S3
        assert Bucket == self.bucket
        if Key in self.fail:
            raise ClientError({"Error": {"Code": "InternalError", "Message": "тест"}},
                              "DeleteObject")
        self.deleted.append(Key)
        self.objects.pop(Key, None)


@pytest.fixture()
def conn(test_db):
    """Автокоммитное соединение с БД теста: `sweep` требует именно такое (§2.1)."""
    _cleanup(test_db)
    with psycopg.connect(test_db, autocommit=True, row_factory=dict_row) as connection:
        yield connection
    _cleanup(test_db)


@pytest.fixture()
def fake(monkeypatch):
    from app import files_store

    storage = FakeStorage(BUCKET)
    monkeypatch.setattr(files_store, "storage", lambda: storage)
    monkeypatch.setattr(files_store, "bucket_private", lambda: BUCKET)
    return storage


def _cleanup(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute("delete from file_object where object_key like 'p9%'")


def _row(conn, key: str, *, bucket: str | None = BUCKET, participant_id: int | None = None,
         deleted_at: datetime | None = None, cold_at: datetime | None = None,
         size: int = 100) -> None:
    conn.execute(
        "insert into file_object (participant_id, name, kind, mime, size_bytes, object_key,"
        " bucket, uploaded_via, scope, deleted_at, cold_at)"
        " values (%s, 'файл.pdf', 'text', 'application/pdf', %s, %s, %s, 'webapp',"
        " 'personal', %s, %s)",
        (participant_id, size, key, bucket, deleted_at, cold_at))


def _person(conn, chat_id: int = 900001) -> int:
    row = conn.execute(
        "insert into participant (tg_chat_id, display_name, person_key, role, status)"
        " values (%s, %s, %s, 'troupe', 'active')"
        " on conflict (tg_chat_id) do update set display_name = excluded.display_name"
        " returning id",
        (chat_id, f"Человек {chat_id}", f"человек-{chat_id}")).fetchone()
    return int(row["id"])


def _last_audit_id(conn) -> int:
    """База теста общая на сессию: свои записи аудита считаем от этого номера."""
    return int(conn.execute("select coalesce(max(id), 0) as last from audit_event")
               .fetchone()["last"])


def _audit(conn, action: str, since: int = 0) -> list[dict]:
    rows = conn.execute(
        "select actor_type, entity_type, entity_id, after from audit_event"
        " where action = %s and id > %s order by id", (action, since)).fetchall()
    return [dict(row) for row in rows]


def test_старый_объект_без_строки_удалён(conn, fake) -> None:
    """Основное обещание FR-K4: объект без строки старше суток убирается."""
    from app import files_orphans

    key = fake.add(_key(), age_hours=30)
    result = files_orphans.sweep(conn, hours=24)

    assert result.deleted == 1
    assert result.bytes == 100
    assert fake.deleted == [key]
    assert key not in fake.objects


def test_молодой_объект_без_строки_оставлен(conn, fake) -> None:
    """24 ч — порог, а не «сразу»: свежая загрузка может быть ещё в работе."""
    from app import files_orphans

    key = fake.add(_key(), age_hours=3)
    result = files_orphans.sweep(conn, hours=24)

    assert result.candidates == 0
    assert result.deleted == 0
    assert fake.deleted == []
    assert key in fake.objects


def test_старый_объект_со_строкой_оставлен(conn, fake) -> None:
    """БД — источник истины: возраст строку не отменяет."""
    from app import files_orphans

    key = fake.add(_key(), age_hours=72)
    _row(conn, key, size=100)

    result = files_orphans.sweep(conn, hours=24)

    assert result.deleted == 0
    assert fake.deleted == []
    assert key in fake.objects


def test_объект_в_корзине_оставлен(conn, fake) -> None:
    """`deleted_at` — обратимое удаление (FR-K21): байты ещё нужны человеку."""
    from app import files_orphans

    key = fake.add(_key(), age_hours=72)
    _row(conn, key, deleted_at=_now() - timedelta(days=1))

    assert files_orphans.sweep(conn, hours=24).deleted == 0
    assert key in fake.objects


def test_объект_в_холоде_оставлен(conn, fake) -> None:
    """`cold_at` — строка есть, байтов в бакете нет: удалять нечего и незачем."""
    from app import files_orphans

    key = fake.add(_key(), age_hours=72)
    _row(conn, key, cold_at=_now() - timedelta(days=2))

    assert files_orphans.sweep(conn, hours=24).deleted == 0
    assert key in fake.objects


def test_ключ_вне_формы_оставлен(conn, fake) -> None:
    """Чужой ключ и след проверки хранилища (`a1b2/заметка.md`) не трогаем никогда."""
    from app import files_orphans

    fake.add("_smoke/x.pdf", age_hours=1000)
    fake.add("a1b2/заметка.md", age_hours=1000)

    result = files_orphans.sweep(conn, hours=24)

    assert result.scanned == 2
    assert result.candidates == 0
    assert result.deleted == 0
    assert fake.deleted == []


def test_строка_в_другом_бакете_не_спасает_объект(conn, fake) -> None:
    """Сравнение идёт по паре (ключ, бакет) — §2.3."""
    from app import files_orphans

    key = fake.add(_key(), age_hours=72)
    _row(conn, key, bucket="svoi-other")

    assert files_orphans.sweep(conn, hours=24).deleted == 1
    assert fake.deleted == [key]


def test_строка_с_пустым_бакетом_спасает_объект(conn, fake) -> None:
    """`bucket is null` — нештатная легаси-строка: считаем, что строка есть (§2.3)."""
    from app import files_orphans

    key = fake.add(_key(), age_hours=72)
    _row(conn, key, bucket=None)

    assert files_orphans.sweep(conn, hours=24).deleted == 0
    assert key in fake.objects


def test_стоп_кран_на_60_из_60(conn, fake) -> None:
    """60 кандидатов из 60 объектов — почти наверняка разошлись база и бакет."""
    from app import files_orphans

    for _ in range(60):
        fake.add(_key(), age_hours=48)
    since = _last_audit_id(conn)

    result = files_orphans.sweep(conn, hours=24)

    assert result.candidates == 60
    assert result.refused is True
    assert result.deleted == 0
    assert fake.deleted == []
    refused = _audit(conn, "file.orphan.sweep_refused", since)
    assert len(refused) == 1
    assert refused[0]["actor_type"] == "system"
    assert refused[0]["entity_type"] == "storage"
    assert refused[0]["entity_id"] == BUCKET


def test_force_удаляет_и_пишет_аудит(conn, fake) -> None:
    """`--force` — осознанное действие человека; одна запись аудита на прогон."""
    from app import files_orphans

    for _ in range(60):
        fake.add(_key(), age_hours=48)
    since = _last_audit_id(conn)

    result = files_orphans.sweep(conn, hours=24, force=True)

    assert result.forced is True
    assert result.deleted == 60
    assert len(fake.deleted) == 60
    written = _audit(conn, "file.orphan.sweep", since)
    assert len(written) == 1
    assert written[0]["after"]["deleted"] == 60
    assert written[0]["after"]["forced"] is True


def test_limit_удаляет_самые_старые(conn, fake) -> None:
    """`limit` ограничивает объём работы, а не вердикт стоп-крана."""
    from app import files_orphans

    keys = [fake.add(_key(), age_hours=100 - index * 10) for index in range(5)]
    oldest = keys[:3]                      # 100, 90, 80 часов — самые старые

    result = files_orphans.sweep(conn, hours=24, limit=3)

    assert result.deleted == 3
    assert sorted(fake.deleted) == sorted(oldest)


def test_квота_и_список_не_меняются(conn, fake) -> None:
    """FR-K4: брошенные байты и так не в квоте — прогон не меняет ни `used_bytes`, ни список."""
    from app import files_orphans, files_store

    person = _person(conn)
    kept = fake.add(_key(), age_hours=1)
    _row(conn, kept, participant_id=person)
    fake.add(_key(), age_hours=48)

    used_before = files_store.used_bytes(conn, person)
    list_before = files_store.list_files(conn, person)

    assert files_orphans.sweep(conn, hours=24).deleted == 1

    assert files_store.used_bytes(conn, person) == used_before
    assert [row["id"] for row in files_store.list_files(conn, person)] == \
        [row["id"] for row in list_before]


def test_ноль_удалённых_без_строки_аудита(conn, fake) -> None:
    """Пустой прогон не забивает hash-цепочку аудита."""
    from app import files_orphans

    since = _last_audit_id(conn)

    result = files_orphans.sweep(conn, hours=24)

    written = _audit(conn, "file.orphan.sweep", since) + \
        _audit(conn, "file.orphan.sweep_refused", since)
    assert result.deleted == 0
    assert written == []


def test_сбой_хранилища_не_останавливает_прогон(conn, fake) -> None:
    """Одна недоступная страница бакета не отменяет часовой прогон."""
    from app import files_orphans

    broken = fake.add(_key(), age_hours=48)
    healthy = fake.add(_key(), age_hours=36)
    fake.fail.add(broken)

    result = files_orphans.sweep(conn, hours=24)

    assert result.errors == 1
    assert result.deleted == 1
    assert fake.deleted == [healthy]
    assert broken in fake.objects


def test_scan_ничего_не_удаляет(conn, fake) -> None:
    """`scan` — только чтение: замков и delete_object нет."""
    from app import files_orphans

    fake.add(_key(), age_hours=100)

    result = files_orphans.scan(conn, hours=24)

    assert len(result.orphans) == 1
    assert fake.deleted == []


def test_занятый_ключ_пропускается(conn, fake) -> None:
    """Свип не стоит на чужом коммите: занятый ключ пропускается, объект цел."""
    from app import files_orphans, files_store

    key = fake.add(_key(), age_hours=48)
    holder = psycopg.connect(_test_dsn(), autocommit=True)
    holder.execute("begin")
    holder.execute("select pg_advisory_xact_lock(%s, hashtext(%s))",
                   (files_store.UPLOAD_LOCK_NS, key))
    try:
        result = files_orphans.sweep(conn, hours=24)
    finally:
        holder.rollback()
        holder.close()

    assert result.skipped_busy == 1
    assert result.deleted == 0
    assert key in fake.objects
