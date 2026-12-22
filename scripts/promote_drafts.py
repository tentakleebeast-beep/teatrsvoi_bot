#!/usr/bin/env python3
"""Автоперенос черновика в боевой календарь (V-145…V-148, docs/development/206).

Тот же код, что у суточного таймера `svoi-calendar-promote.timer` (08:00 Europe/Samara):
копирует неизменённые черновики бота в боевой календарь, чистит черновик, пишет отчёт
в `app_setting['google.promote.report']` и уведомляет организатора о сбое.

  python scripts/promote_drafts.py            # показать, кого бот возьмёт утром; ни записи,
                                              # ни обращений к Google
  python scripts/promote_drafts.py --apply    # прогон как у таймера

Пакетного переноса «перенести всё сейчас» нет (206 §17): `--apply` — это тот же
однопроходный прогон, а не кнопка. Код выхода: 0 — прогон прошёл, 1 — отчёт с ошибкой
(нет прав на боевой календарь и т.п.), 2 — нет ключа сервисного аккаунта.
"""

from __future__ import annotations

import json

import psycopg
from _cli import add_tool_api_path, add_write_mode, apply_env, dsn, parser, writes
from psycopg.rows import dict_row

apply_env()
add_tool_api_path()

from app import calendar_promote, core  # noqa: E402


def _print_plan(plan: dict) -> None:
    ready = plan.get("ready") or []
    waiting = plan.get("waiting") or []
    skipped = plan.get("skipped") or []
    print(f"к переносу утром: {len(ready)}")
    for item in ready[:20]:
        print(f"  {item['plan_id']} {item.get('title')} — {item.get('starts_at')}")
    print(f"ждёт человека: {len(waiting)}")
    for item in waiting[:20]:
        print(f"  {item['plan_id']} {item.get('title')} — {item.get('reason')}")
    print(f"пропущено: {len(skipped)}")
    for item in skipped[:20]:
        print(f"  {item['plan_id']} {item.get('title')} — {item.get('reason')}")


def _print_report(report: dict) -> None:
    counts = report.get("counts") or {}
    print(f"отчёт от {report.get('as_of')} (dry_run={report.get('dry_run')})")
    print(f"  ok={report.get('ok')} error={report.get('error')}")
    for key in calendar_promote.CATEGORIES:
        print(f"  {key}: {counts.get(key, 0)}")


def main() -> int:
    ap = parser(__doc__ or "Автоперенос черновика в боевой календарь")
    add_write_mode(ap, apply_help="выполнить перенос (так работает таймер)")
    apply_changes = writes(ap.parse_args())

    with psycopg.connect(dsn(), row_factory=dict_row) as conn:
        if not apply_changes:
            _print_plan(calendar_promote.plan_run(conn))
            print("\n(dry-run: ничего не записано, Google не вызывался)")
            return 0
        if not core.GOOGLE_SA_JSON:
            print("нет ключа сервисного аккаунта (GOOGLE_SA_JSON)")
            return 2
        report = calendar_promote.run(conn, live_service=core._calendar(),
                                      draft_service=core._calendar_write(), dry_run=False)
        # Отчёт об ошибке тоже сохраняется (206 §10.1): экран не должен показывать
        # прошлый успех как текущий, поэтому коммитим и неудачный прогон.
        conn.commit()
        _print_report(report)
        if report.get("promoted") or report.get("adopted"):
            print(json.dumps({"promoted": report.get("promoted"),
                              "adopted": report.get("adopted")},
                             ensure_ascii=False, default=str))
    ok = bool(report.get("ok")) and not report.get("error")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
