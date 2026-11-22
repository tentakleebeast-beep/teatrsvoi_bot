"""Уборка брошенных загрузок: объекты бакета без строки `file_object` (FR-K4).

Человек получает presigned-ссылку, грузит файл напрямую в хранилище и закрывает экран,
не нажав «Подтвердить». Байты остаются в бакете навсегда: строки нет, квота их не видит,
место занято. Здесь — счётчик (`scan`) и уборка (`sweep`) того, что старше 24 ч.

Три правила, из которых следует всё остальное:

  * сирота — объект **в форме ключа presign**, без строки `file_object` и старше порога;
    строки в корзине, в холоде и с `bucket is null` объект спасают (docs/development/194 §2.3);
  * уборка берёт замок загрузки (7312) до чтения строки — иначе коммит и уборка разойдутся
    и человек получит строку на удалённые байты (§3);
  * стоп-кран: больше 50 кандидатов **и** больше 10 % бакета — прогон отказывается удалять
    и пишет отказ в аудит. `--force` — ручное, осознанное действие человека.

Спецификация: `docs/development/194-fr-k4-orphan-sweep-spec.md`, дизайн — `docs/development/193`.
"""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

from psycopg.rows import tuple_row

from . import core, files_store
from .external import STORAGE_ERRORS

ORPHAN_AGE_HOURS = 24          # порог «брошено»
SWEEP_LIMIT = 500              # сколько объектов максимум удаляет один прогон
REFUSE_ABSOLUTE = 50           # стоп-кран: не больше стольких кандидатов
REFUSE_SHARE = 0.10            # ...или не больше такой доли объектов бакета
# Та же форма, что даёт `files_store.object_key`: `p<id>/<32 hex>` и расширение до 10 знаков.
# Всё остальное в бакете — не наше: чужой ключ или след проверки хранилища.
KEY_RE = re.compile(r"^p\d+/[0-9a-f]{32}(\.[A-Za-z0-9]{1,10})?$")
_OWNER_RE = re.compile(r"^p(\d+)/")

log = logging.getLogger("files_orphans")


# ------------------------------------------------------------------ данные
@dataclass(frozen=True)
class BucketObject:
    key: str
    size: int
    modified: datetime          # tz-aware, из LastModified как есть (UTC)


@dataclass(frozen=True)
class Orphan:
    key: str
    size: int
    modified: datetime
    age_hours: float
    owner_id: int | None        # число из префикса p<id>; None — префикс не разобрался


@dataclass
class ScanResult:
    bucket: str
    scanned: int                # объектов в бакете (все страницы листинга)
    scanned_bytes: int
    in_shape: int               # из них в форме KEY_RE
    outside_shape: int          # остальные — не трогаем никогда
    db_rows: int                # строк file_object с непустым object_key
    db_rows_trash: int          # из них deleted_at is not null
    db_rows_cold: int           # из них cold_at is not null
    unconfirmed: list[Orphan]   # в форме, строки нет, возраст любой — по возрастанию возраста
    orphans: list[Orphan]       # из unconfirmed с age_hours >= hours — по возрастанию возраста
    ages: dict[str, int]        # {"<1ч","<24ч","<7д",">=7д"} по in_shape
    keys_missing: int           # строк с ключом, которых нет в бакете
    keys_missing_cold: int
    elapsed_ms: int
    scanned_at: datetime

    @property
    def orphans_bytes(self) -> int:
        return sum(item.size for item in self.orphans)

    @property
    def unconfirmed_bytes(self) -> int:
        return sum(item.size for item in self.unconfirmed)

    @property
    def share(self) -> float:
        return len(self.orphans) / self.scanned if self.scanned else 0.0

    @property
    def oldest(self) -> Orphan | None:
        return self.orphans[0] if self.orphans else None

    @property
    def by_owner(self) -> dict[int, int]:
        counter = Counter(item.owner_id for item in self.orphans if item.owner_id is not None)
        return dict(sorted(counter.items(), key=lambda pair: (-pair[1], pair[0])))


@dataclass
class SweepResult:
    # Поле добавлено спецификацией §5.5: аудит пишется на `entity_type='storage'` с
    # `entity_id` = имя бакета, а больше взять его неоткуда. В перечне §2 его не было.
    bucket: str
    scanned: int
    candidates: int             # len(orphans) до применения limit
    deleted: int
    bytes: int
    skipped_busy: int
    kept: int                   # строка появилась между листингом и замком
    errors: int                 # отказы хранилища
    refused: bool
    forced: bool
    limit: int
    oldest_days: int | None
    scanned_at: datetime
    by_participant: dict[str, int]


# ------------------------------------------------------------------ листинг и счётчик
def _aware(moment: datetime) -> datetime:
    """S3 отдаёт tz-aware, но подставное хранилище в тестах может дать наивное — считаем UTC."""
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment


def listing(bucket: str | None = None, client=None) -> tuple[list[BucketObject], int]:
    """Все объекты бакета одним листингом. Возвращает (объекты, миллисекунды).

    `client=None` → `files_store.storage()`; `bucket=None` → `files_store.bucket_private()`.
    Пагинатор `list_objects_v2`, страницы по 1000; `LastModified` и `Size` берутся как есть.
    Ничего не пишет.
    """
    bucket = bucket or files_store.bucket_private()
    client = client or files_store.storage()
    started = time.monotonic()
    objects: list[BucketObject] = []
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, PaginationConfig={"PageSize": 1000}):
        for item in page.get("Contents") or []:
            objects.append(BucketObject(key=str(item["Key"]), size=int(item["Size"]),
                                        modified=_aware(item["LastModified"])))
    return objects, int((time.monotonic() - started) * 1000)


def _db_rows(conn) -> list[tuple[str, str | None, datetime | None, datetime | None]]:
    """Весь `file_object` с ключом: `keys_missing` иначе не посчитать (§2.2).

    Своя фабрика строк: вызывающий может открыть соединение с `dict_row`.
    """
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("select object_key, bucket, deleted_at, cold_at from file_object"
                    " where object_key is not null")
        return cur.fetchall()


def _row_saves(rows: dict[str, list[tuple[str | None, datetime | None, datetime | None]]],
               key: str, bucket: str) -> bool:
    """Строка есть, если совпал ключ и бакет; `bucket is null` считаем «строка есть» (§2.3)."""
    for row_bucket, _deleted_at, _cold_at in rows.get(key, ()):
        if row_bucket is None or row_bucket == bucket:
            return True
    return False


def _owner_of(key: str) -> int | None:
    match = _OWNER_RE.match(key)
    return int(match.group(1)) if match else None


def _age_bucket(age_hours: float) -> str:
    if age_hours < 1:
        return "<1ч"
    if age_hours < 24:
        return "<24ч"
    if age_hours < 7 * 24:
        return "<7д"
    return ">=7д"


def scan(conn, *, hours: int = ORPHAN_AGE_HOURS, bucket: str | None = None,
         client=None, now: datetime | None = None) -> ScanResult:
    """Счётчик без удаления. Только чтение: ни замков, ни delete_object."""
    bucket = bucket or files_store.bucket_private()
    moment = _aware(now or datetime.now(timezone.utc))
    objects, elapsed_ms = listing(bucket, client)

    rows = _db_rows(conn)
    by_key: dict[str, list[tuple[str | None, datetime | None, datetime | None]]] = {}
    for key, row_bucket, deleted_at, cold_at in rows:
        by_key.setdefault(key, []).append((row_bucket, deleted_at, cold_at))

    present = {item.key for item in objects}
    ages = {"<1ч": 0, "<24ч": 0, "<7д": 0, ">=7д": 0}
    in_shape = 0
    outside_shape = 0
    unconfirmed: list[Orphan] = []
    for item in objects:
        if not KEY_RE.match(item.key):
            outside_shape += 1
            continue
        in_shape += 1
        age_hours = (moment - item.modified).total_seconds() / 3600
        ages[_age_bucket(age_hours)] += 1
        if _row_saves(by_key, item.key, bucket):
            continue
        unconfirmed.append(Orphan(key=item.key, size=item.size, modified=item.modified,
                                  age_hours=age_hours, owner_id=_owner_of(item.key)))

    unconfirmed.sort(key=lambda item: item.modified)
    orphans = [item for item in unconfirmed if item.age_hours >= hours]
    missing = [row for row in rows if row[0] not in present]
    return ScanResult(
        bucket=bucket,
        scanned=len(objects),
        scanned_bytes=sum(item.size for item in objects),
        in_shape=in_shape,
        outside_shape=outside_shape,
        db_rows=len(rows),
        db_rows_trash=sum(1 for row in rows if row[2] is not None),
        db_rows_cold=sum(1 for row in rows if row[3] is not None),
        unconfirmed=unconfirmed,
        orphans=orphans,
        ages=ages,
        keys_missing=len(missing),
        keys_missing_cold=sum(1 for row in missing if row[3] is not None),
        elapsed_ms=elapsed_ms,
        scanned_at=moment,
    )


# ------------------------------------------------------------------ уборка
def _refused(candidates: int, scanned: int) -> bool:
    """Стоп-кран: удаляем, только если кандидатов ≤ 50 **или** ≤ 10 % объектов бакета."""
    return candidates > REFUSE_ABSOLUTE and candidates > REFUSE_SHARE * scanned


def _delete_object(bucket: str, key: str) -> None:
    """Удалить объект; отказ хранилища — исключение STORAGE_ERRORS наружу (не глотаем).

    `files_store.delete_object` для этого не годится: он ловит ошибку и пишет `ERROR`,
    потому что вызывается из путей ответа человеку. Уборке нужен честный результат.
    """
    files_store.storage().delete_object(Bucket=bucket, Key=key)


def _purge_one(conn, orphan: Orphan, bucket: str) -> str:
    """Один объект в одной транзакции. Возвращает "deleted" | "busy" | "kept" | "failed"."""
    with conn.transaction():
        if not files_store.try_upload_lock(conn, orphan.key):
            return "busy"
        with conn.cursor(row_factory=tuple_row) as cur:
            cur.execute("select 1 from file_object where object_key = %s"
                        " and (bucket = %s or bucket is null)", (orphan.key, bucket))
            row = cur.fetchone()
        if row is not None:
            return "kept"
        try:
            _delete_object(bucket, orphan.key)
        except STORAGE_ERRORS as exc:
            log.error("не удалось удалить %s: %s", orphan.key, exc)
            return "failed"
        log.info("удалён объект %s (%d байт, возраст %.1f ч)",
                 orphan.key, orphan.size, orphan.age_hours)
    return "deleted"


def _write_audit(conn, result: SweepResult, *, action: str) -> None:
    """Одна запись на прогон, своей транзакцией (§5.5)."""
    with conn.transaction():
        core.audit(
            conn, "system", None, action, "storage", result.bucket,
            after={"scanned": result.scanned, "candidates": result.candidates,
                   "deleted": result.deleted, "bytes": result.bytes,
                   "skipped_busy": result.skipped_busy, "kept": result.kept,
                   "errors": result.errors, "oldest_days": result.oldest_days,
                   "forced": result.forced, "by_participant": result.by_participant},
            source={"by": "scripts/files_orphans.py"})


def sweep(conn, *, hours: int = ORPHAN_AGE_HOURS, limit: int = SWEEP_LIMIT,
          force: bool = False, bucket: str | None = None,
          now: datetime | None = None) -> SweepResult:
    """Один прогон уборки. `conn` — соединение в autocommit=True: транзакция на объект (§3)."""
    if not getattr(conn, "autocommit", False):
        raise RuntimeError("sweep требует соединение autocommit=True: транзакция на объект")
    found = scan(conn, hours=hours, bucket=bucket, now=now)
    oldest = found.oldest
    result = SweepResult(
        bucket=found.bucket,
        scanned=found.scanned,
        candidates=len(found.orphans),
        deleted=0,
        bytes=0,
        skipped_busy=0,
        kept=0,
        errors=0,
        refused=False,
        forced=bool(force),
        limit=limit,
        oldest_days=int(oldest.age_hours // 24) if oldest is not None else None,
        scanned_at=found.scanned_at,
        by_participant={},
    )
    if not found.orphans:                        # тихий прогон не пишет ничего
        return result

    refused = _refused(result.candidates, result.scanned)
    if refused and not force:
        result.refused = True
        log.warning("свип остановлен: кандидатов %d из %d (%.1f %%), порог %d объектов "
                    "или %d %% — нужен --force", result.candidates, result.scanned,
                    found.share * 100, REFUSE_ABSOLUTE, int(REFUSE_SHARE * 100))
        _write_audit(conn, result, action="file.orphan.sweep_refused")
        return result

    by_participant: Counter[str] = Counter()
    for orphan in found.orphans[:limit]:         # уже от старых к новым
        outcome = _purge_one(conn, orphan, found.bucket)
        if outcome == "deleted":
            result.deleted += 1
            result.bytes += orphan.size
            if orphan.owner_id is not None:
                by_participant[str(orphan.owner_id)] += 1
        elif outcome == "busy":
            result.skipped_busy += 1
        elif outcome == "kept":
            result.kept += 1
        else:
            result.errors += 1
    result.by_participant = dict(by_participant)
    if result.deleted:
        log.info("свип: проверено %d, кандидатов %d, удалено %d (%d байт), пропущено "
                 "занятых %d, оставлено %d, ошибок %d", result.scanned, result.candidates,
                 result.deleted, result.bytes, result.skipped_busy, result.kept,
                 result.errors)
        _write_audit(conn, result, action="file.orphan.sweep")
    return result
