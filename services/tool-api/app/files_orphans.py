"""Уборка брошенных загрузок: объекты бакета без строки `file_object` (FR-K4).

Человек получает presigned-ссылку, грузит файл напрямую в хранилище и закрывает экран,
не нажав «Подтвердить». Байты остаются в бакете навсегда: строки нет, квота их не видит,
место занято. Здесь — счётчик (`scan`) и уборка (`sweep`) того, что старше 24 ч.

Второй режим (`mode="purge"`, V-129 от 22.12.2026) чистит байты мягко удалённых файлов:
объекты, чьи строки `file_object` помечены `deleted_at` старше 30 дней (FR-K21 обещает
восстановление 30 дней — моложе не трогаем). Строка остаётся со своим `deleted_at`,
объект из бакета исчезает; в аудите — отдельное действие `file.trash.purge`.

Три правила, из которых следует всё остальное:

  * сирота — объект **в форме ключа presign**, без строки `file_object` и старше порога;
    строки в корзине, в холоде и с `bucket is null` объект спасают (docs/development/197 §2.3);
  * уборка берёт замок загрузки (7312) до чтения строки — иначе коммит и уборка разойдутся
    и человек получит строку на удалённые байты (§3);
  * стоп-кран: больше 50 кандидатов **и** больше 10 % бакета — прогон отказывается удалять
    и пишет отказ в аудит. `--force` — ручное, осознанное действие человека.

Алерт админу (V-130 от 22.12.2026): если прогон удалил больше `alert_bytes` (1 ГБ) или
больше `alert_objects` (100) объектов, в очередь `notification` ставится сообщение
действующим админам (`kind="files_sweep"`). Пороги приходят из настроек (`settings.py`,
переменные `FILES_SWEEP_ALERT_BYTES` и `FILES_SWEEP_ALERT_OBJECTS`).

Спецификация: `docs/development/197-fr-k4-orphan-sweep-spec.md`, дизайн — `docs/development/195`.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from psycopg.rows import tuple_row

from . import core, files_store
from .external import STORAGE_ERRORS

ORPHAN_AGE_HOURS = 24          # порог «брошено»
SWEEP_LIMIT = 500              # сколько объектов максимум удаляет один прогон
REFUSE_ABSOLUTE = 50           # стоп-кран: не больше стольких кандидатов
REFUSE_SHARE = 0.10            # ...или не больше такой доли объектов бакета
TRASH_RETENTION_DAYS = 30      # FR-K21: корзина хранит байты 30 дней (V-129)
MODE_ORPHANS = "orphans"       # брошенные загрузки без строки (FR-K4)
MODE_PURGE = "purge"           # байты мягко удалённых файлов старше 30 дней (V-129)
ALERT_BYTES = 1024 ** 3        # V-130: алерт, если прогон удалил больше 1 ГБ
ALERT_OBJECTS = 100            # ...или больше 100 объектов
ALERT_KIND = "files_sweep"     # вид записи `notification` для алерта уборки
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
    deleted_at: datetime | None = None   # для режима purge — отметка корзины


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
    mode: str = MODE_ORPHANS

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
    mode: str = MODE_ORPHANS
    alert_reason: str | None = None   # превышение порога V-130; None — молчим
    alerted: bool = False             # запись в `notification` поставлена админам


# ------------------------------------------------------------------ листинг и счётчик
def _aware(moment: datetime) -> datetime:
    """S3 отдаёт tz-aware, но подставное хранилище в тестах может дать наивное — считаем UTC."""
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment


def _check_mode(mode: str) -> None:
    if mode not in (MODE_ORPHANS, MODE_PURGE):
        raise ValueError(f"неизвестный режим уборки: {mode!r}")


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


def _trash_rows(rows: list[tuple[str, str | None, datetime | None, datetime | None]],
                bucket: str) -> dict[str, datetime]:
    """Ключ → `deleted_at` для строк в корзине этого бакета (или с пустым бакетом, §2.3)."""
    trash: dict[str, datetime] = {}
    for key, row_bucket, deleted_at, _cold_at in rows:
        if deleted_at is None:
            continue
        if row_bucket is not None and row_bucket != bucket:
            continue
        current = trash.get(key)
        if current is None or deleted_at < current:
            trash[key] = deleted_at
    return trash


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
         client=None, now: datetime | None = None,
         mode: str = MODE_ORPHANS, days: int = TRASH_RETENTION_DAYS) -> ScanResult:
    """Счётчик без удаления. Только чтение: ни замков, ни delete_object.

    `mode="orphans"` — брошенные загрузки без строки старше `hours`.
    `mode="purge"` — байты строк в корзине, у которых `deleted_at` старше `days` дней.
    """
    _check_mode(mode)
    bucket = bucket or files_store.bucket_private()
    moment = _aware(now or datetime.now(UTC))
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
    candidates: list[Orphan] = []
    cutoff = moment - timedelta(days=days)
    trash = _trash_rows(rows, bucket) if mode == MODE_PURGE else {}
    for item in objects:
        if not KEY_RE.match(item.key):
            outside_shape += 1
            continue
        in_shape += 1
        age_hours = (moment - item.modified).total_seconds() / 3600
        ages[_age_bucket(age_hours)] += 1
        if mode == MODE_PURGE:
            deleted_at = trash.get(item.key)
            if deleted_at is None or deleted_at > cutoff:
                continue
            candidates.append(Orphan(key=item.key, size=item.size, modified=item.modified,
                                     age_hours=(moment - deleted_at).total_seconds() / 3600,
                                     owner_id=_owner_of(item.key), deleted_at=deleted_at))
            continue
        if _row_saves(by_key, item.key, bucket):
            continue
        unconfirmed.append(Orphan(key=item.key, size=item.size, modified=item.modified,
                                  age_hours=age_hours, owner_id=_owner_of(item.key)))

    if mode == MODE_PURGE:
        candidates.sort(key=lambda item: item.deleted_at or item.modified)
        orphans = candidates
        unconfirmed = []
    else:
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
        mode=mode,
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


def _purge_trash_one(conn, orphan: Orphan, bucket: str, cutoff: datetime) -> str:
    """Один объект корзины в транзакции: строка должна остаться в корзине и быть старше срока.

    `kept` — строку вернули из корзины (`deleted_at` снят) или удалили между листингом и
    замком; байты человека не трогаем. Строка не удаляется: `deleted_at` остаётся следом.
    """
    with conn.transaction():
        if not files_store.try_upload_lock(conn, orphan.key):
            return "busy"
        with conn.cursor(row_factory=tuple_row) as cur:
            cur.execute("select deleted_at from file_object where object_key = %s"
                        " and (bucket = %s or bucket is null)", (orphan.key, bucket))
            rows = cur.fetchall()
        expired = any(row[0] is not None and row[0] <= cutoff for row in rows)
        if not expired:
            return "kept"
        try:
            _delete_object(bucket, orphan.key)
        except STORAGE_ERRORS as exc:
            log.error("не удалось удалить из корзины %s: %s", orphan.key, exc)
            return "failed"
        log.info("удалены байты из корзины %s (%d байт, в корзине с %s)",
                 orphan.key, orphan.size,
                 orphan.deleted_at.strftime("%Y-%m-%d") if orphan.deleted_at else "?")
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


def _human_bytes(value: int) -> str:
    """Байты в человекочитаемом виде: для текста алерта, без лишних знаков."""
    for unit, size in (("ГБ", 1024 ** 3), ("МБ", 1024 ** 2), ("КБ", 1024)):
        if abs(value) >= size:
            return f"{value / size:.1f} {unit}"
    return f"{value} Б"


def _alert_reason(result: SweepResult, alert_bytes: int, alert_objects: int) -> str | None:
    """Причина алерта V-130: что именно превышено; None — пороги не задеты."""
    reasons = []
    if result.bytes > alert_bytes:
        reasons.append(f"байт {result.bytes} > {alert_bytes}")
    if result.deleted > alert_objects:
        reasons.append(f"объектов {result.deleted} > {alert_objects}")
    return "; ".join(reasons) or None


def _admin_ids(conn) -> list[int]:
    """Действующие админы — те же, кому шлёт алерты сторож (`scripts/alerts.admin_ids`)."""
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("""
            select p.id from participant p
            where p.status = 'active' and p.tg_chat_id is not null
              and (exists (select 1 from participant_role r
                            where r.participant_id = p.id and r.role = 'admin'
                              and r.revoked_at is null)
                   or (p.role = 'admin' and not exists (
                         select 1 from participant_role r
                          where r.participant_id = p.id and r.role = 'admin'
                            and r.revoked_at is not null)))""")
        return [int(row[0]) for row in cur.fetchall()]


def alert_text(result: SweepResult, reason: str, *, alert_bytes: int,
               alert_objects: int, action: str) -> tuple[str, str]:
    """Заголовок и тело алерта админу: что удалено, в каком режиме и где смотреть след."""
    mode_label = ("брошенные загрузки (FR-K4)" if result.mode == MODE_ORPHANS
                  else "корзина старше срока (FR-K21)")
    title = "Уборка файлов удалила много"
    body = "\n".join([
        f"Режим: {mode_label}",
        f"Бакет: {result.bucket}",
        f"Удалено: {result.deleted} объектов, {_human_bytes(result.bytes)} ({result.bytes} байт)",
        f"Порог: {alert_objects} объектов или {_human_bytes(alert_bytes)}",
        f"Превышено: {reason}",
        f"Аудит: {action}",
    ])
    return title, body


def _notify_admins(conn, result: SweepResult, reason: str, *, action: str,
                   alert_bytes: int, alert_objects: int) -> bool:
    """Ставит алерт в очередь `notification` действующим админам (V-130).

    Очередь, а не прямой вызов Bot API: тихие часы, лимит в час и повтор — общие
    правила доставки (`scripts/send_notifications.py`). Ключ дедупликации — час и режим:
    повторный прогон в тот же час не дублирует сообщение.
    """
    title, body = alert_text(result, reason, alert_bytes=alert_bytes,
                             alert_objects=alert_objects, action=action)
    payload = json.dumps({"title": title, "body": body, "mode": result.mode,
                          "deleted": result.deleted, "bytes": result.bytes,
                          "reason": reason}, ensure_ascii=False)
    key = f"{ALERT_KIND}:{result.mode}:{result.scanned_at.strftime('%Y%m%d%H')}"
    queued = 0
    with conn.transaction():
        for participant_id in _admin_ids(conn):
            with conn.cursor(row_factory=tuple_row) as cur:
                cur.execute(
                    "insert into notification (recipient_id, kind, payload, dedupe_key,"
                    " scheduled_at) values (%s, %s, %s, %s, now())"
                    " on conflict (dedupe_key, recipient_id) do nothing returning id",
                    (participant_id, ALERT_KIND, payload, key))
                if cur.fetchone() is not None:
                    queued += 1
    if queued:
        log.info("алерт админу поставлен в очередь: %d адм., причина: %s", queued, reason)
    return queued > 0


def sweep(conn, *, hours: int = ORPHAN_AGE_HOURS, limit: int = SWEEP_LIMIT,
          force: bool = False, bucket: str | None = None,
          now: datetime | None = None, mode: str = MODE_ORPHANS,
          days: int = TRASH_RETENTION_DAYS,
          alert_bytes: int = ALERT_BYTES, alert_objects: int = ALERT_OBJECTS) -> SweepResult:
    """Один прогон уборки. `conn` — соединение в autocommit=True: транзакция на объект (§3).

    `mode="orphans"` — FR-K4, `mode="purge"` — V-129 (байты корзины старше `days` дней).
    Стоп-кран и `force` общие для обоих режимов; аудит и алерт у каждого режима свои.
    """
    _check_mode(mode)
    if not getattr(conn, "autocommit", False):
        raise RuntimeError("sweep требует соединение autocommit=True: транзакция на объект")
    moment = _aware(now or datetime.now(UTC))
    cutoff = moment - timedelta(days=days)
    found = scan(conn, hours=hours, bucket=bucket, now=moment, mode=mode, days=days)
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
        mode=mode,
    )
    if not found.orphans:                        # тихий прогон не пишет ничего
        return result

    if mode == MODE_PURGE:
        action, action_refused = "file.trash.purge", "file.trash.purge_refused"
    else:
        action, action_refused = "file.orphan.sweep", "file.orphan.sweep_refused"
    refused = _refused(result.candidates, result.scanned)
    if refused and not force:
        result.refused = True
        log.warning("свип остановлен: кандидатов %d из %d (%.1f %%), порог %d объектов "
                    "или %d %% — нужен --force", result.candidates, result.scanned,
                    found.share * 100, REFUSE_ABSOLUTE, int(REFUSE_SHARE * 100))
        _write_audit(conn, result, action=action_refused)
        return result

    by_participant: Counter[str] = Counter()
    for orphan in found.orphans[:limit]:         # уже от старых к новым
        if mode == MODE_PURGE:
            outcome = _purge_trash_one(conn, orphan, found.bucket, cutoff)
        else:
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
        log.info("свип (%s): проверено %d, кандидатов %d, удалено %d (%d байт), пропущено "
                 "занятых %d, оставлено %d, ошибок %d", mode, result.scanned,
                 result.candidates, result.deleted, result.bytes, result.skipped_busy,
                 result.kept, result.errors)
        _write_audit(conn, result, action=action)
        result.alert_reason = _alert_reason(result, alert_bytes, alert_objects)
        if result.alert_reason:
            result.alerted = _notify_admins(
                conn, result, result.alert_reason, action=action,
                alert_bytes=alert_bytes, alert_objects=alert_objects)
    return result
