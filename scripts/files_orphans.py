#!/usr/bin/env python3
"""Уборка брошенных загрузок (FR-K4, docs/development/197) и корзины (V-129, FR-K21).

    python scripts/files_orphans.py --status      # сводка, ничего не удаляя
    python scripts/files_orphans.py --dry-run     # сводка + список + вердикт стоп-крана
    python scripts/files_orphans.py               # прогон (так его зовёт таймер)
    python scripts/files_orphans.py --force       # прогон вопреки стоп-крану: рука человека
    python scripts/files_orphans.py --purge       # второй режим: байты корзины старше 30 дней

Сирота — объект бакета в форме ключа presign, у которого нет строки `file_object` и
который лежит дольше `--hours` (по умолчанию 24 ч). Стоп-кран: прогон отказывается
удалять, если кандидатов больше 50 **и** больше 10 % объектов бакета — знак, что база
и бакет разошлись не по вине забытой загрузки.

Режим `--purge` (V-129 от 22.12.2026) чистит байты мягко удалённых файлов: объекты,
чьи строки `file_object` помечены `deleted_at` старше 29..30 дней (`TRASH_RETENTION_DAYS = 30`).
Строка остаётся, объект в бакете исчезает, аудит — `file.trash.purge`.

Алерт админу (V-130): если прогон удалил больше `FILES_SWEEP_ALERT_BYTES` (1 ГБ) или
больше `FILES_SWEEP_ALERT_OBJECTS` (100) объектов, в очередь `notification` ставится
сообщение действующим админам.

Коды выхода: 0 — удалено сколько-то или удалять нечего; 2 — сработал стоп-кран
(нужен человек); 1 — отказ хранилища или ошибка БД, прогон не выполнен.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

import psycopg
from _cli import add_tool_api_path, apply_env, dsn
from psycopg.rows import dict_row

apply_env()
add_tool_api_path()

from app import core, files_orphans, files_store  # noqa: E402

THRESHOLD = (f"порог {files_orphans.REFUSE_ABSOLUTE} объектов "
             f"или {int(files_orphans.REFUSE_SHARE * 100)} %")


def _verdict(result) -> bool:
    """Тот же вердикт, что применит `sweep`: True — прогон откажется удалять."""
    return files_orphans._refused(len(result.orphans), result.scanned)


def _print_status(result, hours: int, *, days: int = files_orphans.TRASH_RETENTION_DAYS) -> None:
    """Блок §5.2 спецификации: сводка без удаления."""
    print(f"бакет: {result.bucket}")
    print(f"объектов в бакете: {result.scanned}, байт: {result.scanned_bytes}")
    live = max(result.db_rows - result.db_rows_trash - result.db_rows_cold, 0)
    print(f"строк file_object с ключом: {result.db_rows} (живых {live}, "
          f"в корзине {result.db_rows_trash}, в холоде {result.db_rows_cold})")
    print(f"листинг занял: {result.elapsed_ms} мс")
    print(f"объектов вне формы ключа presign (не трогаем): {result.outside_shape}")
    if result.mode == files_orphans.MODE_PURGE:
        print(f"кандидатов на чистку корзины (старше {days} дн): {len(result.orphans)}, "
              f"байт: {result.orphans_bytes}")
    else:
        print(f"без строки в форме p<id>/<uuid>: {len(result.unconfirmed)}, "
              f"из них старше {hours} ч: {len(result.orphans)}, байт: {result.orphans_bytes}")
    print(f"возраст (в форме): {result.ages}")
    oldest = result.oldest
    if oldest is None:
        print("самая старая сирота: нет")
    else:
        moment = oldest.modified.strftime("%Y-%m-%d %H:%M UTC")
        print(f"самая старая сирота: {oldest.key} от {moment}, "
              f"возраст {int(oldest.age_hours)} ч")
    owners = list(result.by_owner.items())[:5]
    print(f"по владельцам (топ-5): {owners}")
    stopped = _verdict(result)
    tail = "остановлено" if stopped else "пройдёт"
    print(f"кандидатов к удалению: {len(result.orphans)} из {result.scanned} "
          f"({result.share * 100:.1f} %) — стоп-кран: {tail} ({THRESHOLD})")
    print(f"ключей в БД, которых нет в бакете: {result.keys_missing} "
          f"(из них холодных {result.keys_missing_cold})")


def _print_dry_run(result, limit: int) -> None:
    """Строки §5.3: вердикт и не больше `limit` ключей."""
    stopped = _verdict(result)
    share = f"{result.share * 100:.1f} %"
    if stopped:
        print(f"вердикт: остановлено — {len(result.orphans)} из {result.scanned} ({share}), "
              f"{THRESHOLD}; нужен --force")
    else:
        print(f"вердикт: пройдёт — {len(result.orphans)} из {result.scanned} ({share}), "
              f"{THRESHOLD}")
    print(f"к удалению (старые первыми, --limit {limit}): {len(result.orphans)}")
    for orphan in result.orphans[:limit]:
        when = orphan.deleted_at or orphan.modified
        print(f"  {when.strftime('%Y-%m-%d %H:%M')}  {orphan.key}  "
              f"{orphan.size} байт")
    left = len(result.orphans) - limit
    if left > 0:
        print(f"  … и ещё {left} сверх --limit")


def _print_sweep(result) -> None:
    print(f"свип: проверено {result.scanned}, кандидатов {result.candidates}, "
          f"удалено {result.deleted} ({result.bytes} байт), пропущено занятых "
          f"{result.skipped_busy}, оставлено {result.kept}, ошибок {result.errors}")
    if result.refused:
        share = (result.candidates / result.scanned * 100) if result.scanned else 0.0
        print(f"свип остановлен: кандидатов {result.candidates} из {result.scanned} "
              f"({share:.1f} %), {THRESHOLD} — нужен --force")
    if result.alert_reason:
        tail = "уведомление поставлено в очередь" if result.alerted else "админов нет"
        print(f"порог алерта превышен: {result.alert_reason} — {tail}")


def _storage_message(exc: BaseException) -> str:
    if isinstance(exc, files_store.FileRejected):
        return str(exc)
    return f"хранилище не ответило: {exc}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Уборка брошенных загрузок (FR-K4) и корзины (FR-K21)")
    parser.add_argument("--status", action="store_true", help="сводка и выход")
    parser.add_argument("--dry-run", action="store_true", help="сводка, список и вердикт")
    parser.add_argument("--hours", type=int, default=files_orphans.ORPHAN_AGE_HOURS,
                        help="порог возраста сироты, часов")
    parser.add_argument("--days", type=int, default=files_orphans.TRASH_RETENTION_DAYS,
                        help="срок корзины для --purge, дней")
    parser.add_argument("--limit", type=int, default=files_orphans.SWEEP_LIMIT,
                        help="сколько объектов максимум удалить")
    parser.add_argument("--force", action="store_true", help="игнорировать стоп-кран")
    parser.add_argument("--purge", action="store_true",
                        help="второй режим: чистить байты корзины старше срока")
    parser.add_argument("--json", action="store_true", help="те же данные машинно")
    args = parser.parse_args(argv)
    mode = files_orphans.MODE_PURGE if args.purge else files_orphans.MODE_ORPHANS

    try:
        with psycopg.connect(dsn(), autocommit=True, row_factory=dict_row) as conn:
            if args.status or args.dry_run:
                found = files_orphans.scan(conn, hours=args.hours, mode=mode, days=args.days)
                if args.json:
                    print(json.dumps(asdict(found), ensure_ascii=False,
                                     sort_keys=True, default=str))
                else:
                    _print_status(found, args.hours, days=args.days)
                    if args.dry_run:
                        _print_dry_run(found, args.limit)
                return 0

            result = files_orphans.sweep(
                conn, hours=args.hours, limit=args.limit, force=args.force,
                mode=mode, days=args.days,
                alert_bytes=core.settings.files_sweep_alert_bytes,
                alert_objects=core.settings.files_sweep_alert_objects)
            if args.json:
                print(json.dumps(asdict(result), ensure_ascii=False,
                                 sort_keys=True, default=str))
            else:
                _print_sweep(result)
            return 2 if result.refused else 0
    except files_store.FileRejected as exc:
        if exc.code == "storage_unavailable":
            print("хранилище не настроено: STORAGE_ENDPOINT не задан", file=sys.stderr)
        else:
            print(f"хранилище отказало: {exc}", file=sys.stderr)
        return 1
    except files_orphans.STORAGE_ERRORS as exc:
        print(_storage_message(exc), file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        print(f"ошибка БД: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
