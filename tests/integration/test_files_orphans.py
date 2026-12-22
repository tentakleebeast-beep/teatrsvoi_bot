"""Уборка брошенных загрузок: правила FR-K4 на тестовой БД (docs/development/197 §8.1).

Хранилище подставное: подменены оба seam'а модуля — `files_store.storage` и
`files_store.bucket_private`. Поэтому ни один тест здесь не требует Garage, только
Postgres (его в CI даёт шаг интеграционных тестов).

Обоснование: FR-K4 (docs/development/86 §5.1), спецификация — docs/development/197.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from botocore.exceptions import ClientError
from psycopg.rows import dict_row

from tests.conftest import _test_dsn

BUCKET = "svoi-test"
OWNER = 9001                      # префикс ключа p9001/...: по нему же чистим строки


def _now() -> datetime:
    return datetime.now(UTC)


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
        connection.execute("delete from notification where kind = 'files_sweep'")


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


def _admin(conn, chat_id: int = 900099) -> int:
    """Действующий админ для алерта V-130 (участник с ролью admin)."""
    person = _person(conn, chat_id)
    conn.execute(
        "insert into participant_role (participant_id, role) values (%s, 'admin')"
        " on conflict do nothing", (person,))
    return person


def _files_sweep_notifications(conn) -> list[dict]:
    rows = conn.execute(
        "select recipient_id, kind, payload, dedupe_key from notification"
        " where kind = 'files_sweep' order by id").fetchall()
    return [dict(row) for row in rows]


def _deleted_at(conn, key: str) -> datetime | None:
    row = conn.execute(
        "select deleted_at from file_object where object_key = %s", (key,)).fetchone()
    assert row is not None, "строка file_object не должна исчезать"
    return row["deleted_at"]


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


# ------------------------------------------------------------------ V-129: корзина 30 дней
def test_корзина_29_дней_не_тронута(conn, fake) -> None:
    """FR-K21 обещает восстановление 30 дней: мягко удалённый 29 дней назад цел."""
    from app import files_orphans

    key = fake.add(_key(), age_hours=29 * 24)
    _row(conn, key, deleted_at=_now() - timedelta(days=29))
    since = _last_audit_id(conn)

    result = files_orphans.sweep(conn, mode="purge")

    assert result.candidates == 0
    assert result.deleted == 0
    assert fake.deleted == []
    assert key in fake.objects
    assert _audit(conn, "file.trash.purge", since) == []
    assert _audit(conn, "file.orphan.sweep", since) == []


def test_корзина_31_день_удалена(conn, fake) -> None:
    """Старше 30 дней: байты уходят, строка с `deleted_at` остаётся, аудит — `purge`."""
    from app import files_orphans

    key = fake.add(_key(), age_hours=31 * 24)
    deleted_at = _now() - timedelta(days=31)
    _row(conn, key, deleted_at=deleted_at)
    since = _last_audit_id(conn)

    result = files_orphans.sweep(conn, mode="purge")

    assert result.deleted == 1
    assert result.bytes == 100
    assert fake.deleted == [key]
    assert key not in fake.objects
    assert _deleted_at(conn, key) == deleted_at
    purge = _audit(conn, "file.trash.purge", since)
    assert len(purge) == 1
    assert purge[0]["after"]["deleted"] == 1
    assert _audit(conn, "file.orphan.sweep", since) == []


def test_живой_файл_в_purge_не_тронут(conn, fake) -> None:
    """Режим корзины трогает только `deleted_at is not null`."""
    from app import files_orphans

    key = fake.add(_key(), age_hours=72)
    _row(conn, key)                                  # deleted_at is null

    result = files_orphans.sweep(conn, mode="purge")

    assert result.candidates == 0
    assert result.deleted == 0
    assert key in fake.objects


def test_purge_стоп_кран_и_force(conn, fake) -> None:
    """Стоп-кран работает и в режиме корзины; `--force` — единственный обход."""
    from app import files_orphans

    for _ in range(60):
        key = fake.add(_key(), age_hours=31 * 24)
        _row(conn, key, deleted_at=_now() - timedelta(days=31))
    since = _last_audit_id(conn)

    refused = files_orphans.sweep(conn, mode="purge")

    assert refused.refused is True
    assert refused.deleted == 0
    assert fake.deleted == []
    refused_audit = _audit(conn, "file.trash.purge_refused", since)
    assert len(refused_audit) == 1
    assert _audit(conn, "file.orphan.sweep_refused", since) == []

    after_refuse = _last_audit_id(conn)
    result = files_orphans.sweep(conn, mode="purge", force=True)

    assert result.forced is True
    assert result.deleted == 60
    assert len(fake.deleted) == 60
    written = _audit(conn, "file.trash.purge", after_refuse)
    assert len(written) == 1
    assert written[0]["after"]["deleted"] == 60
    assert written[0]["after"]["forced"] is True


# ------------------------------------------------------------------ V-130: алерт админу
def test_алерт_при_превышении_порога_объектов(conn, fake) -> None:
    """Уборка удалила больше порога объектов — админу поставлено уведомление."""
    from app import files_orphans

    admin = _admin(conn)
    for _ in range(3):
        key = fake.add(_key(), age_hours=31 * 24)
        _row(conn, key, deleted_at=_now() - timedelta(days=31))

    result = files_orphans.sweep(conn, mode="purge", alert_objects=2, alert_bytes=10 ** 12)

    assert result.deleted == 3
    assert result.alert_reason is not None
    assert result.alerted is True
    rows = _files_sweep_notifications(conn)
    assert len(rows) == 1
    assert rows[0]["recipient_id"] == admin
    payload = rows[0]["payload"]
    assert payload["deleted"] == 3
    assert payload["mode"] == "purge"
    assert payload["title"] and payload["body"]
    assert "file.trash.purge" in payload["body"]


def test_алерт_по_байтам_в_режиме_сирот(conn, fake) -> None:
    """Второй порог — байты; алерт общий для обоих режимов уборки."""
    from app import files_orphans

    admin = _admin(conn)
    fake.add(_key(), size=200, age_hours=48)

    result = files_orphans.sweep(conn, hours=24, alert_bytes=100, alert_objects=100)

    assert result.deleted == 1
    assert result.alert_reason is not None
    assert result.alerted is True
    rows = _files_sweep_notifications(conn)
    assert [row["recipient_id"] for row in rows] == [admin]
    assert rows[0]["payload"]["bytes"] == 200
    assert "file.orphan.sweep" in rows[0]["payload"]["body"]


def test_ниже_порога_алерт_молчит(conn, fake) -> None:
    """Ровно по порогу (не больше) — сообщения нет; пороги считаются строго «больше»."""
    from app import files_orphans

    _admin(conn)
    for _ in range(2):
        key = fake.add(_key(), size=100, age_hours=31 * 24)
        _row(conn, key, deleted_at=_now() - timedelta(days=31))

    result = files_orphans.sweep(conn, mode="purge", alert_objects=2, alert_bytes=200)

    assert result.deleted == 2
    assert result.alert_reason is None
    assert result.alerted is False
    assert _files_sweep_notifications(conn) == []


def test_пороги_алерта_читаются_из_окружения() -> None:
    """V-130: умолчания 1 ГБ и 100 объектов, значение из env перекрывает их."""
    from app.settings import Settings

    defaults = Settings.from_env({})
    assert defaults.files_sweep_alert_bytes == 1024 ** 3
    assert defaults.files_sweep_alert_objects == 100

    custom = Settings.from_env({"FILES_SWEEP_ALERT_BYTES": "2048",
                                "FILES_SWEEP_ALERT_OBJECTS": "7"})
    assert custom.files_sweep_alert_bytes == 2048
    assert custom.files_sweep_alert_objects == 7
