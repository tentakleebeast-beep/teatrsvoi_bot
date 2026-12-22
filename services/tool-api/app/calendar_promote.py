"""Автоперенос черновика в боевой календарь (V-145…V-148, docs/development/206).

Зачем. До этой карты перенос черновика в боевой календарь делал человек руками, а бот
только прибирал черновик после этого (`calendar_sync._clean_draft`). Владелец ответил
V-145 «бот переносит сам, человек читает отчёт»: суточное задание в 08:00 Europe/Samara
копирует неизменённые черновики в боевой календарь, удаляет черновик и пишет отчёт.

Правила (206 §4–§10):

* «своё» событие — только с приватной меткой `svoi_event_id`, равной `str(plan.id)`;
  чужое событие бот не правит, не удаляет и не переносит никогда (V-146);
* переносится событие, которое **не менялось с создания** (V-147): нет аудита
  `event.move`/`event.cancel` новее `created_at` и нет расхождения черновика Google
  с базой (`calendar_sync._changes`); `colorId` и `description` изменением не считаются;
* берутся планы `confirmed`, созданные **раньше сегодняшней полуночи**, с началом
  не в прошлом; прошедшие и отменённые остаются человеку строкой отчёта;
* тело `events.insert` собирается из черновика по whitelist, с `sendUpdates="none"`:
  приглашения рассылает бот своим каналом, второе письмо от Google — дефект;
* перед вставкой бот смотрит метку в прочитанном окне боевого календаря и **усыновляет**
  найденное (`adopted`) — это защита от дублей при сбое между `insert` и `UPDATE`
  и путь для переноса человеком;
* без роли «Редактор» на боевом календаре прогон останавливается до первого пишущего
  вызова (`no_access`), одно агрегированное сообщение в сутки;
* успех молчит — его читают в отчёте `app_setting['google.promote.report']`
  (`GET /tools/google/promote`, блок на экране «Сверка»).

Границы карты: пакетного переноса нет, правка и отмена перенесённого события —
отдельная карта (до неё `events_cancel`/`events_move` отвечают 409 `live_calendar`).

Тесты: `tests/unit/test_calendar_promote.py`.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from app import calendar_sync, core, event_notify, event_types, google_targets
from app.errors import ApiError
from app.external import GOOGLE_API_ERRORS

#: Ключ `app_setting`, под которым лежит последний отчёт прогона (206 §10.1). Тот же
#: приём, что у отметок чтения календаря: без новой таблицы и без миграции под отчёт.
REPORT_KEY = "google.promote.report"

#: Предел элементов в категории отчёта: остальное считается в `<категория>_more`.
ITEMS_LIMIT = calendar_sync.ITEMS_LIMIT

#: Категории отчёта (206 §10.1) — ровно строки блока «Перенос в боевой».
CATEGORIES = ("promoted", "adopted", "waiting_human", "failed", "live_missing",
              "skipped_past", "skipped_status", "no_draft")

#: Роли Google, дающие право записи в боевой календарь. Тот же набор, что в
#: `scripts/google_rights.WRITER_ROLES`: `writerWithoutPrivateAccess` своим событием
#: распоряжается, и `insert` такого события проходит.
WRITER_ROLES = frozenset({"owner", "organizer", "writer", "writerWithoutPrivateAccess"})

#: Поля черновика, которые копируются в боевое событие (206 §7.1). Всё остальное —
#: ответ Google (`id`, `etag`, `created`, `updated`, `iCalUID`, `sequence`, `status`).
COPY_FIELDS = ("summary", "description", "location", "start", "end", "colorId",
               "transparency", "visibility")

#: Коды уведомлений — те же, что в `docs/development/57` (таблица маршрутов).
KIND_FAILED = "event_promote_failed"
KIND_NO_ACCESS = "event_promote_no_access"
KIND_LIVE_MISSING = "event_live_missing"

TITLE_FAILED = "Событие не перенесено в боевой календарь"
TITLE_NO_ACCESS = "Бот не может переносить события в боевой календарь"
TITLE_LIVE_MISSING = "Событие пропало из боевого календаря"

#: Причина отказа словами: по коду ошибки, а не по тексту исключения (206 §9.2).
REASONS = {
    "no_access": "у бота нет прав на боевой календарь",
    "forbidden": "у бота нет прав на боевой календарь",
    "insufficient_permissions": "у бота нет прав на боевой календарь",
    "quota": "Google ограничил частоту запросов",
    "rate_limit": "Google ограничил частоту запросов",
    "unavailable": "боевой календарь недоступен",
    "backend_error": "боевой календарь недоступен",
    "timeout": "боевой календарь недоступен",
}

#: Поля строки плана, которые нужны прогону. Читаются по именам: соединение ядра
#: отдаёт словарь, стенд unit-теста — кортеж в этом же порядке.
PLAN_FIELDS = ("id", "title", "kind", "status", "starts_at", "ends_at", "location",
               "created_by", "participant_ids", "gcal_event_id", "gcal_calendar_id",
               "gcal_live_event_id", "promoted_at", "created_at")


def _value(row, key: str, index: int):
    """Поле строки по имени (словарь) или по номеру (кортеж)."""
    try:
        return row[key]
    except (TypeError, KeyError, IndexError):
        try:
            return row[index]
        except (TypeError, IndexError):
            return None


def _plan(row) -> dict:
    """Строка `event_plan` в словарь: соединение ядра даёт словарь, тест — кортеж."""
    if isinstance(row, dict):
        return {name: row.get(name) for name in PLAN_FIELDS}
    return {name: _value(row, name, index) for index, name in enumerate(PLAN_FIELDS)}


def _to_dt(value) -> datetime | None:
    """Момент из базы или Google в осведомлённый datetime (`None` — не разобрали)."""
    return calendar_sync._to_dt(value)


def _reason(code: str | None) -> str:
    return REASONS.get(str(code or ""), "Google отклонил запись")


def _error_code(exc: Exception) -> str:
    """Код ошибки Google для отчёта и ключа дедупа (206 §9.2)."""
    status = getattr(getattr(exc, "resp", None), "status", None)
    if status in (401, 403):
        return "forbidden"
    if status == 429:
        return "rate_limit"
    if status == 408:
        return "timeout"
    if isinstance(status, int) and status >= 500:
        return "unavailable"
    return "backend_error"


def _marker(event: dict) -> str:
    """Значение метки `svoi_event_id` события Google строкой (пусто — метки нет)."""
    return str(calendar_sync._private(event).get("svoi_event_id") or "").strip()


def _by_marker(events: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for event in events:
        marker = _marker(event)
        if marker:
            out.setdefault(marker, event)
    return out


def _add(report: dict, key: str, item: dict) -> None:
    """Положить элемент в категорию, считая полное число для `counts` и `*_more`."""
    report["counts"][key] += 1
    bucket = report[key]
    if len(bucket) < ITEMS_LIMIT:
        bucket.append(item)
    else:
        report[f"{key}_more"] += 1


def _save(conn, report: dict) -> None:
    """Записать отчёт в `app_setting`: экран читает его, а не итог прошлого прогона."""
    conn.execute("""insert into app_setting (key, value) values (%s, %s)
                    on conflict (key) do update set value = excluded.value""",
                 (REPORT_KEY, json.dumps(report, ensure_ascii=False, default=str)))


def read_report(conn) -> dict | None:
    """Последний отчёт прогона. `None` — прогона ещё не было (экран говорит словами)."""
    row = conn.execute("select value from app_setting where key = %s",
                       (REPORT_KEY,)).fetchone()
    if row is None:
        return None
    raw = _value(row, "value", 0)
    try:
        parsed = json.loads(str(raw or ""))
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _plans(conn) -> list[dict]:
    """Строки событий, о которых может быть речь: у бота есть черновик или боевая копия."""
    rows = conn.execute("""
        select id, title, kind, status, starts_at, ends_at, location, created_by,
               participant_ids, gcal_event_id, gcal_calendar_id, gcal_live_event_id,
               promoted_at, created_at
        from event_plan
        where gcal_event_id is not null or gcal_live_event_id is not null
        order by starts_at""").fetchall()
    return [_plan(row) for row in rows or []]


def _changed(conn) -> dict[str, datetime]:
    """Правки событий через бота: одна выборка на прогон, а не по событию (206 §5.1)."""
    rows = conn.execute("""
        select entity_id, max(ts) as changed_at
        from audit_event
        where entity_type = 'event_plan'
          and action in ('event.move', 'event.cancel')
        group by entity_id""").fetchall() or []
    out: dict[str, datetime] = {}
    for row in rows:
        moment = _to_dt(_value(row, "changed_at", 1))
        entity = _value(row, "entity_id", 0)
        if entity is not None and moment is not None:
            out[str(entity)] = moment
    return out


def _edited_after_creation(plan: dict, changed: dict[str, datetime]) -> bool:
    """Правили ли событие через бота после создания (признак «а» §5.1)."""
    moment = changed.get(str(plan.get("id")))
    created = _to_dt(plan.get("created_at"))
    if moment is None or created is None:
        return False
    return moment > created


def access_role(service, calendar_id: str) -> str | None:
    """Роль сервисного аккаунта на календаре по `calendarList.accessRole`.

    Пробного события в боевом календаре не создаём даже ради проверки прав
    (V-120 «б», `docs/development/190` I-7): роль — это ответ Google о правах,
    а не измерение записью.
    """
    try:
        answer = service.calendarList().get(calendarId=calendar_id).execute() or {}
    except GOOGLE_API_ERRORS:
        return None
    return str(answer.get("accessRole") or "").strip() or None


def plan_run(conn, now: datetime | None = None) -> dict:
    """Что прогон сделает с планами, по одной базе: без Google и без записи (206 §6).

    Нужен `scripts/promote_drafts.py` без `--apply`: человек видит, кого бот возьмёт
    утром, и почему остальные ждут его самого. Перекраска, `description` и правка
    денег в «менялось ли» не входят (`docs/development/206` §5.2).
    """
    moment = (now or datetime.now(core.TZ)).astimezone(core.TZ)
    today = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    changed = _changed(conn)
    ready: list[dict] = []
    waiting: list[dict] = []
    skipped: list[dict] = []
    for plan in _plans(conn):
        if plan.get("promoted_at") is not None:
            continue
        item = {"plan_id": plan["id"], "title": plan.get("title"),
                "kind": plan.get("kind"), "starts_at": plan.get("starts_at")}
        status = str(plan.get("status") or "")
        starts = _to_dt(plan.get("starts_at"))
        created = _to_dt(plan.get("created_at"))
        if status != "confirmed":
            skipped.append({**item, "reason": "skipped_status"})
        elif starts is None or starts < today:
            skipped.append({**item, "reason": "skipped_past"})
        elif not plan.get("gcal_event_id"):
            skipped.append({**item, "reason": "no_draft"})
        elif created is not None and created >= today:
            waiting.append({**item, "reason": "created_today"})
        elif _edited_after_creation(plan, changed):
            waiting.append({**item, "reason": "changed"})
        else:
            ready.append(item)
    return {"ready": ready, "waiting": waiting, "skipped": skipped}


def _promote_body(draft: dict, plan_id: int) -> dict:
    """Тело `events.insert` из черновика по whitelist (206 §7.1).

    Метка внутри тела обязана быть `str(plan.id)`: пишущий вызов в боевой календарь
    возможен только для своего события (CU-1), и проверка стоит здесь, у самой записи.
    """
    body: dict = {}
    for field in COPY_FIELDS:
        if draft.get(field):
            body[field] = draft[field]
    private = dict(calendar_sync._private(draft))
    if private.get("svoi_event_id") != str(plan_id):
        raise ApiError(409, "not_bot_event: метка события не совпала с планом",
                       code="not_bot_event")
    body["extendedProperties"] = {"private": private}
    return body


def drop_draft(draft_service, plan: dict, live_event: dict | None = None) -> bool:
    """Удалить **черновик** события. Боевое событие не трогается никогда.

    404/410 — ожидаемый исход: черновик уже удалён (человеком или прошлым прогоном,
    упавшим между `insert` и `UPDATE`). Одна реализация чистки на перенос и на сверку
    (`calendar_sync._clean_draft` — тонкая обёртка над этой функцией).
    """
    event_id = plan.get("gcal_event_id")
    if not event_id:
        return False
    try:
        draft_id = google_targets.resolve("calendar.draft")
        draft_service.events().delete(calendarId=draft_id, eventId=event_id).execute()
    except GOOGLE_API_ERRORS:
        return False
    except ApiError:
        return False
    return True


def mark_promoted(conn, plan: dict, live_event: dict, *, adopted: bool,
                  moment: datetime) -> None:
    """Пометить план перенесённым: боевая копия, момент, черновик убран (206 §7.3 шаг 6)."""
    conn.execute("""update event_plan
                       set gcal_live_event_id = %s, promoted_at = %s,
                           gcal_event_id = null, gcal_calendar_id = %s
                     where id = %s""",
                 (str(live_event.get("id") or ""), moment, calendar_sync.LIVE_MARK,
                  plan.get("id")))
    # actor_type «google»/«timer» в схеме нет (001_schema.sql:355): перенос — работа
    # бота без человека, поэтому пишется как система.
    core.audit(conn, "system", None, "event.promote_adopted" if adopted else "event.promote",
               "event_plan", str(plan.get("id")),
               before={"gcal_event_id": plan.get("gcal_event_id"),
                       "gcal_calendar_id": plan.get("gcal_calendar_id")},
               after={"live_event_id": live_event.get("id"),
                      "promoted_at": moment.isoformat(), "adopted": adopted})


def _author_recipients(conn, plan: dict) -> list[int]:
    """Кому сообщать о событии: организатору, а если его нет — администраторам."""
    if plan.get("created_by"):
        return [int(plan["created_by"])]  # type: ignore[arg-type]
    rows = conn.execute("select id from participant where role = 'admin' "
                        "and status = 'active'").fetchall() or []
    return sorted({int(_value(row, "id", 0)) for row in rows})


def _moment_text(plan: dict) -> str:
    moment = _to_dt(plan.get("starts_at"))
    if moment is None:
        return ""
    return moment.astimezone(core.TZ).strftime("%d.%m.%Y в %H:%M")


def _notify_failed(conn, plan: dict, code: str, title_ru: str) -> int:
    """Сбой одного события — организатору; повтор с тем же кодом молчит (V-148)."""
    body = (f"{title_ru} «{plan.get('title')}» {_moment_text(plan)} остаётся в черновом "
            f"календаре: {_reason(code)}. Перенесите его в Google вручную или дождитесь "
            "следующей попытки.")
    payload = {"event_id": plan.get("id"), "title": TITLE_FAILED, "body": body,
               "kind": plan.get("kind"), "date": (plan.get("starts_at") or "")[:10]
               if isinstance(plan.get("starts_at"), str) else None,
               "code": code, "reason": _reason(code)}
    return event_notify.queue(conn, KIND_FAILED, _author_recipients(conn, plan), payload,
                              f"event:{plan.get('id')}:promote_failed:{code}")


def _notify_no_access(conn, plans: list[dict], moment: datetime) -> int:
    """Нет роли «Редактор» на боевом: одно сообщение в сутки на получателя (206 §9.1)."""
    ids = sorted({pid for plan in plans for pid in _author_recipients(conn, plan)})
    body = ("Нет доступа к боевому календарю: сервисному аккаунту нужно право «Редактор». "
            f"Ждут переноса: {len(plans)}. Пока доступа нет, бот ничего не меняет.")
    payload = {"title": TITLE_NO_ACCESS, "body": body, "waiting": len(plans),
               "code": "no_access"}
    return event_notify.queue(conn, KIND_NO_ACCESS, ids, payload,
                              f"promote:no_access:{moment.astimezone(core.TZ):%Y-%m-%d}")


def _notify_live_missing(conn, plan: dict, title_ru: str) -> int:
    """Событие удалили в боевом после переноса: бот не восстанавливает, но говорит."""
    body = (f"{title_ru} «{plan.get('title')}» {_moment_text(plan)} удалено в боевом "
            "календаре после переноса. Бот его не восстанавливает: если событие нужно, "
            "создайте его заново.")
    payload = {"event_id": plan.get("id"), "title": TITLE_LIVE_MISSING, "body": body,
               "kind": plan.get("kind"), "code": "live_missing"}
    return event_notify.queue(conn, KIND_LIVE_MISSING, _author_recipients(conn, plan),
                              payload, f"event:{plan.get('id')}:live_missing")


def _item(plan: dict, **extra) -> dict:
    return {"plan_id": plan.get("id"), "title": plan.get("title"),
            "kind": plan.get("kind"), **extra}


def _skeleton(moment: datetime, dry_run: bool) -> dict:
    report: dict = {"ok": True, "error": None, "started_at": moment.isoformat(),
                    "as_of": None, "dry_run": dry_run,
                    "counts": {key: 0 for key in CATEGORIES}}
    for key in CATEGORIES:
        report[key] = []
        report[f"{key}_more"] = 0
    return report


def _finish(conn, report: dict, moment: datetime, *, dry_run: bool) -> dict:
    """Отчёт сохраняется всегда — включая прогон с ошибкой (206 §10.1)."""
    report["as_of"] = datetime.now(core.TZ).isoformat()
    if not dry_run:
        _save(conn, report)
    return report


def run(conn, *, live_service, draft_service, dry_run: bool = False,
        now: datetime | None = None) -> dict:
    """Один прогон переноса: preflight, чтение, перенос, отчёт (206 §7.3).

    `dry_run=True` ничего не пишет — ни в Google, ни в базу, ни в отчёт: ручной прогон
    `scripts/promote_drafts.py` без `--apply` показывает то же, что сделает таймер.
    """
    moment = (now or datetime.now(core.TZ)).astimezone(core.TZ)
    today = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    report = _skeleton(moment, dry_run)
    plans = _plans(conn)
    titles = event_types.titles(conn)

    # --- preflight: адреса календарей и роль «Редактор» (206 §11) --------------
    try:
        live_id = google_targets.resolve(google_targets.LIVE_CALENDAR)
        google_targets.resolve("calendar.draft")
    except ApiError as exc:
        report["ok"] = False
        report["error"] = exc.code
        return _finish(conn, report, moment, dry_run=dry_run)

    pending = [plan for plan in plans
               if plan.get("promoted_at") is None and plan.get("gcal_event_id")]
    role = access_role(live_service, live_id)
    if role not in WRITER_ROLES:
        report["error"] = "no_access"
        if not dry_run:
            _notify_no_access(conn, pending, moment)
            core.audit(conn, "system", None, "event.promote_no_access", "app_setting",
                       REPORT_KEY, after={"role": role, "waiting": len(pending)})
        return _finish(conn, report, moment, dry_run=dry_run)

    # --- окно чтения: от сегодняшней полуночи до конца самого позднего события ---
    ahead = [plan for plan in plans
             if (_to_dt(plan.get("starts_at")) or today) >= today]
    ends = [_to_dt(plan.get("ends_at")) or _to_dt(plan.get("starts_at")) for plan in ahead]
    known = [item for item in ends if item is not None]
    time_to = (max(known) if known else today) + timedelta(days=1)

    live_events: list[dict] = []
    draft_events: list[dict] = []
    if ahead:
        try:
            live_events = calendar_sync.read_window(
                live_service, google_targets.read_id("calendar.read"), today, time_to)
            if pending:
                draft_events = calendar_sync.read_window(
                    draft_service, google_targets.resolve("calendar.draft"), today, time_to)
        except ApiError as exc:
            report["ok"] = False
            report["error"] = exc.code
            return _finish(conn, report, moment, dry_run=dry_run)

    live_by_marker = _by_marker(live_events)
    drafts_by_marker = _by_marker(draft_events)
    changed = _changed(conn)

    for plan in plans:
        plan_id = str(plan.get("id"))
        promoted = plan.get("promoted_at") is not None
        starts = _to_dt(plan.get("starts_at"))

        # --- уже в боевом: удалили руками — не восстанавливаем (206 §9.3) -----
        if promoted:
            if starts is not None and starts < today:
                continue
            if plan_id not in live_by_marker:
                _add(report, "live_missing", _item(plan))
                if not dry_run:
                    core.audit(conn, "system", None, "event.live_missing", "event_plan",
                               plan_id, after={"live_event_id": plan.get("gcal_live_event_id")})
                    _notify_live_missing(conn, plan, titles.get(str(plan.get("kind")), "Событие"))
            continue

        if not plan.get("gcal_event_id"):
            continue

        status = str(plan.get("status") or "")
        if status != "confirmed":
            _add(report, "skipped_status", _item(plan, status=status))
            continue
        if starts is None or starts < today:
            _add(report, "skipped_past", _item(plan))
            continue
        created = _to_dt(plan.get("created_at"))
        if created is not None and created >= today:
            continue                      # создано сегодня — ждёт следующего утра

        draft = drafts_by_marker.get(plan_id)
        if draft is None:
            _add(report, "no_draft", _item(plan))
            continue

        live_event = live_by_marker.get(plan_id)
        if live_event is not None:
            _add(report, "adopted", _item(plan, live_event_id=live_event.get("id")))
            if not dry_run:
                drop_draft(draft_service, plan, live_event)
                mark_promoted(conn, plan, live_event, adopted=True, moment=moment)
            continue

        if _edited_after_creation(plan, changed) or calendar_sync._changes(draft, plan, titles):
            _add(report, "waiting_human", _item(plan, reason="changed"))
            continue

        if dry_run:
            # Ручной прогон без `--apply` ничего не пишет в Google: показывает, что
            # сделает таймер, и на этом останавливается.
            _add(report, "promoted", _item(plan, start=(plan.get("starts_at") or None),
                                           live_event_id=None))
            continue

        try:
            body = _promote_body(draft, int(plan["id"]))
            created_event = live_service.events().insert(
                calendarId=live_id, body=body, sendUpdates="none").execute() or {}
        except GOOGLE_API_ERRORS as exc:
            code = _error_code(exc)
            _add(report, "failed", _item(plan, code=code, text=_reason(code)))
            if not dry_run:
                core.audit(conn, "system", None, "event.promote_failed", "event_plan",
                           plan_id, after={"code": code})
                _notify_failed(conn, plan, code, titles.get(str(plan.get("kind")), "Событие"))
            continue
        except ApiError as exc:
            _add(report, "failed", _item(plan, code=exc.code, text=_reason(exc.code)))
            if not dry_run:
                core.audit(conn, "system", None, "event.promote_failed", "event_plan",
                           plan_id, after={"code": exc.code})
            continue

        _add(report, "promoted", _item(plan, start=(plan.get("starts_at") or None),
                                       live_event_id=created_event.get("id")))
        if not dry_run:
            drop_draft(draft_service, plan, created_event)
            mark_promoted(conn, plan, created_event, adopted=False, moment=moment)

    return _finish(conn, report, moment, dry_run=dry_run)
