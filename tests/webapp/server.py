"""Стенд Mini App для браузерных тестов: настоящие страницы + детерминированные ответы API.

Зачем отдельный сервер, а не прод: тесты должны быть быстрыми, без базы, без сети и
без секретов, но при этом отдавать те же HTML и те же /webapp/tg.js, /webapp/shell.js,
что и боевой tool-api. Поэтому страницы берутся из `app.webapp_page`, а данные —
из фикстур ниже.

Запуск вручную (посмотреть глазами):

    .venv/bin/python -m uvicorn tests.webapp.server:app --port 8765

Токен: любой запрос к данным требует `Authorization: Bearer test-token`, иначе 401 —
именно так проверяется тихое обновление токена в shell.js.
"""

from __future__ import annotations

import asyncio
import base64
import json
import pathlib
import struct
import sys
from urllib.parse import quote

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "tool-api"))

from app import file_kind  # noqa: E402
from app import webapp_page as pages  # noqa: E402
from app.pages import files as files_pages  # noqa: E402
from app.pages import home as home_pages  # noqa: E402
from app.pages import polls as polls_pages  # noqa: E402
from app.pages import polls_answer as polls_answer_pages  # noqa: E402
from app.pages import polls_edit as polls_edit_pages  # noqa: E402
from app.pages import polls_mine as polls_mine_pages  # noqa: E402
from app.pages import polls_results as polls_results_pages  # noqa: E402
from app.pages import services as services_page  # noqa: E402
from app.webapp import MANAGEMENT, PERSONAL, sections_for  # noqa: E402

STATIC = ROOT / "services" / "tool-api" / "app" / "static"
VALID_TOKEN = "test-token"

# Страницы отдаются как константы — ровно как в бою после 05b7d2b: HTML публичный,
# права приходят данными. Подпись «Управление» ставит webapp-shell.js по /webapp/nav.
PAGE_ROUTES = {
    "/webapp": pages.PAGE,
    "/webapp/tx": pages.TX_PAGE,
    "/webapp/week": pages.WEEK_PAGE,
    "/webapp/week/summary": pages.SUMMARY_PAGE,
    "/webapp/week/month": pages.MONTH_PAGE,
    "/webapp/money": pages.MONEY_PAGE,
    "/webapp/person": pages.PERSON_PAGE,
    "/webapp/feedback": pages.FEEDBACK_PAGE,
    "/webapp/slots": pages.SLOTS_PAGE,
    "/webapp/admin/t/people": pages.PEOPLE_PAGE,
    "/webapp/admin/t/dues": pages.DUES_ADMIN_PAGE,
    "/webapp/admin/t/rights": pages.RIGHTS_PAGE,
    "/webapp/admin/t/archive": pages.ARCHIVE_PAGE,
    "/webapp/admin/t/audit": pages.AUDIT_PAGE,
    "/webapp/admin/t/agent": pages.AGENT_PAGE,
    "/webapp/admin/t/notifications": pages.NOTIFICATION_DEFAULTS_PAGE,
    "/webapp/admin/t/invites": pages.INVITES_PAGE,
    "/webapp/admin/t/feedback": pages.FEEDBACK_QUEUE_PAGE,
    "/webapp/home": home_pages.HOME_PAGE,
    "/webapp/notifications": pages.NOTIFICATIONS_PAGE,
    "/webapp/dues": pages.DUES_PAGE,
    "/webapp/broadcast": pages.BROADCAST_PAGE,
    "/webapp/ui": pages.UI_KIT_PAGE,
    "/webapp/reconcile": pages.RECONCILE_PAGE,
    "/webapp/services": services_page.SERVICES_PAGE,
    "/webapp/files": files_pages.FILES_PAGE,
    "/webapp/folder": files_pages.FOLDER_PAGE,
    "/webapp/file": files_pages.FILE_PAGE,
    "/webapp/notes": pages.NOTES_PAGE,
    # E8: опросы — список, конструктор, сводка (docs/development/162 §14.5).
    "/webapp/polls": polls_pages.POLLS_PAGE,
    "/webapp/polls/edit": polls_edit_pages.POLL_EDIT_PAGE,
    "/webapp/polls/results": polls_results_pages.POLL_RESULTS_PAGE,
    # E8-D4: свои прохождения и экран вопроса (docs/development/164 §12.1).
    "/webapp/polls/mine": polls_mine_pages.POLLS_MINE_PAGE,
    "/webapp/polls/answer": polls_answer_pages.POLLS_ANSWER_PAGE,
    "/webapp/more": home_pages.MORE_PAGE,
    # E6-2: проекты — список и карточка (docs/development/196 §6).
    "/webapp/projects": pages.PROJECTS_PAGE,
    "/webapp/project": pages.PROJECT_CARD_PAGE,
    # E5 (docs/development/190 §3, §5, §6): карточка события, сверка календаря,
    # настройка типов и цветов.
    "/webapp/event": pages.EVENT_CARD_PAGE,
    "/webapp/events/reconcile": pages.EVENTS_RECONCILE_PAGE,
    "/webapp/admin/t/event-types": pages.EVENT_TYPES_PAGE,
}

DAYS = [
    {"day": "2026-10-26", "marked": True, "status": "busy", "from": "12:00", "to": "15:00",
     "note": "", "text": "занят с 12:00 до 15:00", "exact": True},
    {"day": "2026-10-27", "marked": True, "status": "busy", "from": "00:00", "to": "24:00",
     "note": "", "text": "занят весь день", "exact": True},
    {"day": "2026-10-28", "marked": False, "status": None, "from": None, "to": None,
     "note": "", "text": None, "exact": True},
    {"day": "2026-10-29", "marked": True, "status": "free", "from": "18:00", "to": "24:00",
     "note": "", "text": "свободен с 18:00", "exact": True},
    {"day": "2026-10-30", "marked": True, "status": "busy", "from": "10:00", "to": "14:00",
     "note": "репетиция", "text": "занят с 10:00 до 14:00", "exact": True},
    {"day": "2026-10-31", "marked": False, "status": None, "from": None, "to": None,
     "note": "", "text": None, "exact": True},
    {"day": "2026-11-01", "marked": False, "status": None, "from": None, "to": None,
     "note": "", "text": None, "exact": True},
]

CATEGORIES = {
    "income": ["Взносы студийцев", "Возвраты", "Донат", "Курсы", "Подарок",
               "Продажа билетов", "Прочее (доход)", "Аренда (доход)"],
    "expense": ["Аренда помещения", "Гонорары и доли", "Закупки к спектаклям",
                "Коммунальные платежи", "Прочее", "Расходники и хозтовары",
                "Реквизит и костюмы", "Реклама и полиграфия", "Ремонт и содержание",
                "Тренинги и занятия", "Фото/видео"],
}

PERSON = {
    "display_name": "Тестовый Участник",
    "person_key": "тестов",
    "roles": ["troupe"],
    "phone": "+7 900 000-00-00",
    "aliases": [{"alias": "тест", "alias_kind": "short"}],
    "travel_minutes": 60,
    "tariff": {"tariff": 5000},
}

app = FastAPI()


def _authorized(request: Request) -> bool:
    header = request.headers.get("authorization", "")
    return header.lower() == f"bearer {VALID_TOKEN}"


def _guard(request: Request):
    if not _authorized(request):
        return JSONResponse({"detail": "token_expired"}, status_code=401)
    return None


# Роль на стенде задаётся заголовком: `X-SVOI-Role: participant` — участник без
# права `schedule.read.all` (сводки занятости нет), иначе организатор. Один стенд
# проверяет оба пути, когда роль определяется правами (FR-H9, карта t_70a6d8e5).
ROLE_HEADER = "x-svoi-role"

# Право `notify.send` есть только у администратора (`db/init/057`, FR-G2), поэтому
# заголовок с любой другой ролью стенд считает «без права на рассылку»
# (карта t_41a4ef6d).
NO_NOTIFY_SEND_ROLES = {"participant", "org", "master", "troupe"}


def _is_participant(request: Request) -> bool:
    return (request.headers.get(ROLE_HEADER) or "").strip().lower() == "participant"


# «Файлы студии» после V-152 есть у всех четырёх ролей: `files.access` выдан и труппе.
# Роль без права осталась только через личное исключение (`participant_capability_override
# allowed=false`), поэтому отказ стенд показывает отдельным заголовком
# `X-SVOI-No-Files: 1` — иначе его нечем проверить (docs/development/205 §7 п. 5).
NO_FILES_ACCESS_ROLES = {"participant"}
NO_FILES_HEADER = "x-svoi-no-files"


def _files_guard(request: Request):
    """Ответ стенда для маршрутов файлов: 401 без токена, 403 без `files.access`."""
    denied = _guard(request)
    if denied is not None:
        return denied
    no_right = request.headers.get(NO_FILES_HEADER, "").strip() == "1"
    if no_right or _role_of(request) in NO_FILES_ACCESS_ROLES:
        return JSONResponse({"ok": False, "code": "capability_required",
                            "detail": "capability required: files.access"}, status_code=403)
    return None


def _files_data(payload: dict):
    """Ответ стенда для чтения файлов: тот же `_data`, но с проверкой `files.access`."""
    async def handler(request: Request):
        denied = _files_guard(request)
        return denied if denied is not None else JSONResponse(payload)
    return handler


def _lacks_notify_send(request: Request) -> bool:
    return (request.headers.get(ROLE_HEADER) or "").strip().lower() in NO_NOTIFY_SEND_ROLES


for path, html in PAGE_ROUTES.items():
    app.add_api_route(path, (lambda html=html: HTMLResponse(html)), methods=["GET"])


CSS_FILE = pathlib.Path(__file__).resolve().parents[2] / "services" / "tool-api" / "app" / "static" / "webapp-ui.css"


@app.get("/webapp/ui.css", response_class=PlainTextResponse)
def ui_css():
    return PlainTextResponse(CSS_FILE.read_text(encoding="utf-8"), media_type="text/css")


@app.get("/webapp/tg.js")
def tg_sdk() -> Response:
    return Response((STATIC / "telegram-web-app.js").read_text(encoding="utf-8"),
                    media_type="application/javascript")


@app.get("/webapp/shell.js")
def shell_js() -> Response:
    return Response((STATIC / "webapp-shell.js").read_text(encoding="utf-8"),
                    media_type="application/javascript")


@app.get("/webapp/logo.png")
def logo_png() -> Response:
    """Знак шапки Главной. Без него в браузерных тестах всегда работал бы фолбэк."""
    return Response((STATIC / "logo-svoi-word.png").read_bytes(),
                    media_type="image/png",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.post("/webapp/auth")
async def auth(request: Request) -> JSONResponse:
    body = await request.json()
    if not (body or {}).get("init_data"):
        return JSONResponse({"ok": False, "error": "init_data_missing"}, status_code=401)
    return JSONResponse({"ok": True, "token": VALID_TOKEN})


def _data(payload: dict):
    async def handler(request: Request):
        denied = _guard(request)
        return denied if denied is not None else JSONResponse(payload)
    return handler


app.add_api_route("/webapp/categories", _data({
    "ok": True,
    "categories": sorted(CATEGORIES["income"] + CATEGORIES["expense"]),
    "by_direction": CATEGORIES,
}), methods=["GET"])

app.add_api_route("/webapp/my", _data({
    "ok": True, "month": "2026-10", "name": "Тестовый Участник",
    "days": [d["day"] for d in DAYS], "cells": {}, "dues": 5000, "paid": 5000,
}), methods=["GET"])

# Журнал запросов занятости. Браузерный сценарий автосохранения проверяет по нему
# порядок: запись уходит при закрытии листа, а переключение недели ждёт её
# (docs/reports/124 §3, З1/З8; план 126, Ш-03). Данные недели не меняются —
# иначе стенд поехал бы под другими тестами.
WEEK_EVENTS: list[tuple[str, dict]] = []

#: Дни, «загруженные из листа» в этом прогоне стенда: `GET /week` отдаёт их
#: отмеченными, чтобы браузерный сценарий видел настоящее последствие загрузки
#: (и «Вернуть» шёл путём `clear` + запись снимка, как в `149` §6.3).
SHEET_LOADED: dict[str, str] = {}

TEMPLATE_DAYS = [
    {"weekday": 0, "status": "busy", "from": None, "to": "15:00", "note": "",
     "text": "занят до 15:00"},
    {"weekday": 2, "status": "free", "from": "18:00", "to": None, "note": "",
     "text": "свободен с 18:00"},
]


@app.get("/webapp/availability/week")
def availability_week(request: Request, start: str | None = None) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    WEEK_EVENTS.append(("GET", {"start": start}))
    days = []
    for item in DAYS:
        if item["day"] in SHEET_LOADED:
            days.append({**item, "marked": True, "status": "busy", "from": "00:00",
                         "to": "24:00", "note": "", "text": SHEET_LOADED[item["day"]]})
        else:
            days.append(item)
    return JSONResponse({
        "ok": True, "start": "2026-10-26", "title": "26 октября — 01 ноября",
        "participant_id": 30, "female": False, "days": days, "note": "",
    })


@app.post("/webapp/availability/week")
async def availability_week_save(request: Request) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    WEEK_EVENTS.append(("POST", body))
    return JSONResponse({"ok": True, "start": body.get("start"),
                         "days": len(body.get("days") or []), "hours": 16})


@app.post("/webapp/availability/template/from-week")
async def availability_template_from_week(request: Request) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    WEEK_EVENTS.append(("TEMPLATE_FROM_WEEK", body))
    return JSONResponse({"ok": True, "filled": len(TEMPLATE_DAYS), "days": TEMPLATE_DAYS})


@app.post("/webapp/availability/template/apply")
async def availability_template_apply(request: Request) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    WEEK_EVENTS.append(("TEMPLATE_APPLY", body))
    if body.get("apply"):
        return JSONResponse({"ok": True, "applied": True, "start": body.get("start"),
                             "hours": 16, "days": TEMPLATE_DAYS, "skipped": []})
    return JSONResponse({"ok": True, "applied": False, "start": body.get("start"),
                         "days": [{"day": "2026-10-26", "text": "занят до 15:00"},
                                  {"day": "2026-10-28", "text": "свободен с 18:00"}],
                         "skipped": []})


@app.get("/webapp/availability/sheet/preview")
def availability_sheet_preview(request: Request) -> JSONResponse:
    """Своя колонка из общего листа (Э5, docs/development/149 §4.2).

    Фиксированные дни недели стенда 26.10–01.11.2026: два новых, два совпавших,
    один расходится, один пуст в листе, один не разобран — по ним браузерный
    сценарий проверяет все состояния дня и подписи переключателей.

    Форма ответа — та же, что у настоящего сервера: совпавшие дни приходят
    в `days` (их отбрасывает экран, а не сервер), `counts.same` их считает.
    Иначе браузерный тест зеленел бы на payload, которого сервер не отдаёт.
    """
    denied = _guard(request)
    if denied is not None:
        return denied
    WEEK_EVENTS.append(("SHEET_PREVIEW", {"start": request.query_params.get("start")}))
    return JSONResponse({
        "ok": True, "start": "2026-10-26", "title": "26 октября — 01 ноября",
        "source": {"spreadsheet": "Расписание студийцы", "tab": "студийцы"},
        "person": {"id": 30, "name": "Тестовый Участник", "column": "K"},
        "days": [
            {"day": "2026-10-26", "weekday": "Пн", "sheet_text": "свободен",
             "sheet_state": "free", "db_text": "занят с 12:00 до 15:00", "db_state": "busy",
             "state": "differs"},
            {"day": "2026-10-27", "weekday": "Вт", "sheet_text": "занят весь день",
             "sheet_state": "busy", "db_text": "занят весь день", "db_state": "busy",
             "state": "same"},
            {"day": "2026-10-28", "weekday": "Ср", "sheet_text": "занят весь день",
             "sheet_state": "busy", "db_text": None, "db_state": "empty", "state": "new"},
            {"day": "2026-10-29", "weekday": "Чт", "sheet_text": "",
             "sheet_state": "empty", "db_text": "свободен с 18:00", "db_state": "free",
             "state": "sheet_empty"},
            {"day": "2026-10-30", "weekday": "Пт", "sheet_text": "свободен",
             "sheet_state": "free", "db_text": "свободен", "db_state": "free",
             "state": "same"},
            {"day": "2026-10-31", "weekday": "Сб", "sheet_text": "свободен",
             "sheet_state": "free", "db_text": None, "db_state": "empty", "state": "new"},
            {"day": "2026-11-01", "weekday": "Вс", "sheet_text": "?",
             "sheet_state": "uncertain", "db_text": None, "db_state": "empty",
             "state": "unparsed"},
        ],
        "counts": {"same": 2, "new": 2, "differs": 1, "sheet_empty": 1, "unparsed": 1},
    })


@app.post("/webapp/availability/sheet/load")
async def availability_sheet_load(request: Request) -> JSONResponse:
    """Загрузка выбранных дней из листа (Э5, §4.4): пишем только то, что выбрали."""
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    WEEK_EVENTS.append(("SHEET_LOAD", body))
    days = body.get("days") or []
    for day in days:
        SHEET_LOADED[day] = "занят весь день"
    return JSONResponse({
        "ok": True, "applied": True, "start": body.get("start"),
        "days": [{"day": day, "action": "загружен", "text": "занят весь день"}
                 for day in days],
        "skipped": [],
    })


@app.post("/__reset")
def reset_events() -> dict:
    """Сброс журнала стенда перед браузерным сценарием."""
    WEEK_EVENTS.clear()
    SLOTS_EVENTS.clear()
    FEEDBACK_EVENTS.clear()
    SHEET_LOADED.clear()
    FOLDER_ORDER_CALLS.clear()
    LINK_CALLS.clear()
    # Дисциплины и роли V-037: состояние и журналы тел запросов — к исходному.
    DISCIPLINES_STATE.clear()
    ROLES_STATE.clear()
    ROLES_STATE.update({1: ["admin"], 2: ["troupe"], 30: ["troupe"]})
    GRANT_EVENTS.clear()
    DISCIPLINE_EVENTS.clear()
    # Активные коды: выпуск и отзыв меняют фикстуру панели (карта t_806a633e).
    reset_invites()
    # Заметки: создание и удаление меняют список экрана.
    reset_notes()
    return {"ok": True}


# Поиск окон: две области (С6, docs/architecture/40 §4). Стенд отвечает по типу
# из запроса, чтобы браузерный тест видел разницу: репетиция — окна по людям,
# аренда — свободный зал, и никаких людей в карточке.
SLOTS_EVENTS: list[tuple[str, dict]] = []

# Окна стенда по форме сервера (docs/development/201 §9.4): состав и знаменатель
# окна, поля `conditional`, непустые `absent` и `unknown`. Первое окно обычное
# («свободны 2 из 4», а не 3), второе — условное (половина неотметившихся).
WINDOWS_PEOPLE = [
    {"day": "2026-10-29", "from_hour": 19, "to_hour": 21, "hours": 2,
     "present": [30, 31], "joining": [], "absent": [32], "unknown": [33],
     "confirmed": 2, "required": 4, "conditional": False},
    {"day": "2026-10-30", "from_hour": 20, "to_hour": 22, "hours": 2,
     "present": [30, 32], "joining": [], "absent": [], "unknown": [31, 33],
     "confirmed": 2, "required": 4, "conditional": True},
]
WINDOWS_PEOPLE_TEXT = [
    "чт 29.10 19:00–21:00 (2 ч), свободны 2 из 4, не смогут: Третий Участник, "
    "не отметились: Четвёртый Участник",
    "пт 30.10 20:00–22:00 (2 ч), свободны 2 из 4, условное — не отметились 2 из 4, "
    "не отметились: Второй Участник, Четвёртый Участник",
]


@app.get("/webapp/slots/people")
def slots_people(request: Request) -> JSONResponse:
    """Кого можно выбрать в критериях.

    Участнику стенд отвечает 403, как продакшен роли без `schedule.slots`
    (`core._webapp_require` в `api/schedule.py`): один стенд проверяет оба пути
    экрана — с правом и без (карта t_f802d135).
    """
    denied = _guard(request)
    if denied is not None:
        return denied
    if _is_participant(request):
        return JSONResponse({"detail": "capability required: schedule.slots"},
                            status_code=403)
    return JSONResponse({
        "ok": True,
        # Четыре человека: условное окно требует чётного `required >= 4`
        # (docs/development/201 §4.5.1, §9.4).
        "people": [{"id": 30, "display_name": "Тестовый Участник", "self": True},
                   {"id": 31, "display_name": "Второй Участник", "self": False},
                   {"id": 32, "display_name": "Третий Участник", "self": False},
                   {"id": 33, "display_name": "Четвёртый Участник", "self": False}],
        "my_disciplines": _disciplines_of(30),
        "warnings": _warnings_of(30, "self"),
    })


@app.post("/webapp/slots/find")
async def slots_find(request: Request) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    SLOTS_EVENTS.append(("FIND", body))
    if (body.get("policy") or "rehearsal") == "rental":
        return JSONResponse({
            "ok": True, "mode": "venue", "policy": "rental",
            "policy_title": "аренда (Студия)",
            "windows": [{"day": "2026-10-28", "from_hour": 8, "to_hour": 14, "hours": 6},
                        {"day": "2026-10-28", "from_hour": 16, "to_hour": 23, "hours": 7}],
            "text": ["ср 28.10 08:00–14:00 (6 ч)", "ср 28.10 16:00–23:00 (7 ч)"],
            "venue": {"venue": "studio", "name": "Студия", "source": "events",
                      "applied": True, "busy": 1},
            "reason": "",
        })
    # Пустой результат приезжает из `?from=` (механизм `prefill`, §9.4 п. 4)
    if (body.get("date_from") or "") == "2026-11-30":
        return JSONResponse({
            "ok": True, "mode": "policy", "policy": "rehearsal", "policy_title": "репетиция",
            "windows": [], "text": [], "reason": "all_busy",
            "explain": {
                "code": "all_busy",
                "text": ["Свободного часа нет: с 08:00 до 23:00 в каждом часе кто-то занят.",
                         "Чаще всех заняты: Тестовый Участник (14 ч)."],
                "nearest_free": None, "blockers": [
                    {"id": 30, "name": "Тестовый Участник", "busy_hours": 14,
                     "busy_at": [{"day": "2026-11-30", "hour": 8}]}],
                "counts": {"required": 4, "confirmed": 2, "unknown": 2, "busy": 0},
            },
            "venue": {},
        })
    if body.get("mode") == "max_free":
        # Режим отдаёт те же окна большинства, что сервер (§7.4, §9.4 п. 5)
        return JSONResponse({
            "ok": True, "mode": "max_free",
            "hours": [{"day": "2026-10-30", "hour": 20, "free": 2, "marked": 2,
                       "total": 4, "unknown": 2, "free_ids": [30, 32], "busy_ids": []}],
            "windows": [WINDOWS_PEOPLE[1]],
            "text": ["пт 30.10 20:00 — свободны 2 из 4, не отметились 2", WINDOWS_PEOPLE_TEXT[1]],
            "reason": None,
            "explain": {"code": None, "text": [], "nearest_free": None, "blockers": [],
                        "counts": {"required": 4, "confirmed": 2, "unknown": 2, "busy": 0}},
        })
    return JSONResponse({
        "ok": True, "mode": "policy", "policy": "rehearsal", "policy_title": "репетиция",
        "travel_minutes": {"30": 60},
        "windows": WINDOWS_PEOPLE,
        "text": WINDOWS_PEOPLE_TEXT,
        "venue": {},
    })

app.add_api_route("/webapp/person/info", _data({
    "ok": True, "data": PERSON, "month": {"settled": False, "charged": True},
}), methods=["GET"])


# Назначение из окна (С1): экран зовёт те же preview/assign, что и чат. Стенд
# отвечает карточкой, чтобы браузерный тест проверил поля запроса — в частности,
# что тип события берётся из выбранной области, а не подменяется репетицией.
@app.post("/webapp/preview")
async def webapp_preview(request: Request) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    SLOTS_EVENTS.append(("PREVIEW", body))
    return JSONResponse({
        "ok": True, "proposal_id": 7, "warnings": [], "errors": [],
        "input_error": False, "can_assign": True,
        "card": {"kind": body.get("kind") or "rehearsal", "kind_title": "Тренинг",
                 "title": "Тестовый Участник", "date": body.get("date") or "2026-10-29",
                 "weekday": "четверг", "from_hour": body.get("from_hour") or 19,
                 "to_hour": body.get("to_hour") or 21, "venue": "stage",
                 "venue_name": "Сцена", "participants": [{"id": 30, "name": "Тестовый Участник"}],
                 "directors": [], "ambiguity": {}},
    })


@app.post("/webapp/assign")
async def webapp_assign(request: Request) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    SLOTS_EVENTS.append(("ASSIGN", body))
    return JSONResponse({"ok": True, "event_id": 99, "gcal_event_id": None,
                         "in_calendar": False, "notified": 1, "card": {}})


@app.post("/webapp/person/tariff")
async def person_tariff(request: Request):
    """Сохранение тарифа карточки участника (docs/development/81 §4).

    Отказ воспроизводим: сумма от миллиона приходит разбором полей FastAPI —
    ровно тот случай, на котором страница раньше печатала «undefined».
    """
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    tariff = body.get("tariff")
    if tariff is not None and float(tariff) >= 1_000_000:
        return JSONResponse({"detail": [{"loc": ["body", "tariff"],
                                         "msg": "Input should be a valid number",
                                         "type": "float_parsing"}]}, status_code=422)
    return JSONResponse({"ok": True, "participant_id": body.get("participant_id"),
                         "display_name": PERSON["display_name"],
                         "dues_tariff": tariff, "dues_tariff_from": "2026-12-01"})


# Разбор агентных сессий (A-5): одна сессия со шагом — экран рисует вопрос,
# шаги и ответ, не завязываясь на живую базу.
app.add_api_route("/webapp/admin/agent", _data({
    "ok": True, "limit": 50, "total": 1,
    "sessions": [{
        "id": 1, "ts": "2026-11-01T09:15:00+04:00", "participant_id": 30,
        "question": "сколько денег пришло в ноябре",
        "answer": "В ноябре пришло 120 000 руб.",
        "status": "answer", "step_count": 1, "tokens": 250, "latency_ms": 1800,
        "steps": [{"step": 1, "tool": "read_budget", "args": {"period": "2026-11"},
                   "ok": True, "error": None, "latency_ms": 15}],
    }],
}), methods=["GET"])

@app.get("/webapp/nav")
def nav(request: Request) -> JSONResponse:
    """Признаки оболочки по правам: подпись вкладки, строка сводки, кнопка сверки, возможности.

    `caps` добавлены картой t_f279a0eb: оболочка прячет по ним элементы с
    `data-svoi-cap`, и без этого ключа браузерный тест не видел ни одного скрытия —
    стенд отвечал «всё можно» любой роли. Список берётся из той же матрицы, что
    отдаёт «Управление → Права» (`ADMIN_OVERVIEW.blocks.rights.matrix`), чтобы два
    набора прав в стенде не разъезжались; роль без заголовка — сервисный токен
    (`*`, видит всё), как и было до карты.

    `screens` стенд намеренно не отдаёт: оболочка по нему уводит на «Главную», а
    тесты открывают ролью без права экран, чтобы проверить отказ самого экрана
    (`/webapp/broadcast`, `/webapp/person` и другие).
    """
    participant = _is_participant(request)
    return JSONResponse({"ok": True, "staff": not participant,
                         "summary": not participant, "reconcile": not participant,
                         "caps": _caps_of(request)})


def _caps_of(request: Request) -> list[str]:
    """Возможности роли стенда: из матрицы прав, а не отдельным списком."""
    role = (request.headers.get(ROLE_HEADER) or "").strip().lower()
    if role not in {"admin", "org", "master", "troupe", "participant"}:
        return ["*"]
    wanted = "troupe" if role == "participant" else role
    for row in ADMIN_OVERVIEW["blocks"]["rights"]["matrix"]:
        if row["role"] == wanted:
            return list(row["caps"])
    return []

HOME_DATA = ({
    "ok": True, "name": "Тестовый Админ", "role": "admin", "role_label": "администратор",
    "staff": True, "can_record": True,
    "today": {"label": "сегодня, суббота",
              "events": [{"time": "19:00", "title": "Репетиция", "place": "Зал на Обороны"},
                         {"time": "21:00", "title": "Разбор сцены", "place": "Малый зал"}]},
    "week": {"title": "26 октября — 1 ноября", "marked": 4, "days": 7},
    "debt": {"period": "октябрь 2026", "rest": 3000, "due": 5000},
})

# Счётчики бейджей: в бою их считает `webapp_api` по базе, на стенде — фикстура.
HOME_COUNTS = {"feedback": 1}


def _home_rows(caps: list[str]) -> dict:
    """Строки «Требует внимания» и «Ещё» — из реестра разделов, как в бою.

    Раньше здесь лежал список из пяти разделов: стенд показывал «Управление» не тем,
    что видит человек с правами, и граф переходов (`scripts/build_screen_map.py`)
    считал девять экранов недостижимыми. Теперь состав строк зависит от роли так же,
    как в `app/api/webapp_api.py:management_rows`.
    """
    management = []
    for section in sections_for(caps, group=MANAGEMENT):
        row: dict = {"title": section.title, "meta": section.caption, "url": section.url}
        if section.count:
            row["count"] = HOME_COUNTS.get(section.count, 0)
        management.append(row)
    personal = [{"title": s.title, "meta": s.caption, "url": s.url}
                for s in sections_for(caps, group=PERSONAL)]
    attention = [{"title": s.title, "meta": s.attention, "url": s.url,
                  "count": HOME_COUNTS[s.count]}
                 for s in sections_for(caps)
                 if s.attention and s.count and HOME_COUNTS.get(s.count)]
    return {"attention": attention, "more": {"management": management, "personal": personal}}


# «Мои опросы» на Главной (E8-D4, docs/development/164 §12.6): три формы ответа —
# нет прохождений, есть открытые, только пройденные. Страница спрашивает
# `/webapp/home/data` без параметров, поэтому вариант задаётся заголовком
# `X-SVOI-Polls`: один стенд проверяет все три состояния без перезапуска.
POLLS_ENTRY = {
    "open": {"count": 2, "open": 2, "done": 3, "meta": "2 ждут ответа · 3 пройдено",
             "url": "/webapp/polls/mine"},
    "one": {"count": 1, "open": 1, "done": 0, "meta": "1 ждёт ответа",
            "url": "/webapp/polls/mine"},
    "done": {"count": 0, "open": 0, "done": 1, "meta": "1 пройдено",
             "url": "/webapp/polls/mine"},
}


@app.get("/webapp/home/data")
def home_data_stand(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    payload = dict(HOME_DATA)
    payload.update(_home_rows(_caps_of(request)))
    # По умолчанию прохождений нет: остальные экраны стенда сняты без этой строки,
    # и лишняя строка меняла бы их замеры.
    key = (request.headers.get("x-svoi-polls") or "").strip().lower()
    payload["polls"] = POLLS_ENTRY.get(key)
    return JSONResponse(payload)

@app.post("/webapp/admin/reconcile")
async def reconcile(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    # Ведёт сверку организатор: у участника права `budget.import` нет, как и на живом API.
    if _is_participant(request):
        return JSONResponse({"detail": "capability required: budget.import"}, status_code=403)
    body = await request.json()
    text = ("Расхождений нет." if body.get("apply")
            else "База: 96 операций, лист: 96 строк.\nРасхождений нет.")
    return JSONResponse({"ok": True, "text": text})


app.add_api_route("/webapp/my/dues", _data({
    "ok": True,
    "current": {"period": "2026-10", "due": 5000.0, "paid": 2000.0,
                "settled": False, "charged": True},
    "data": [
        {"period": "2026-10-01", "amount_due": 5000.0, "amount_paid": 2000.0, "status": "partial"},
        {"period": "2026-09-01", "amount_due": 5000.0, "amount_paid": 5000.0, "status": "paid"},
    ],
    "debt": 0.0,
    "tariff": {"tariff": 5000.0, "amount": 5000.0},
    # Д12: экран печатает те же строки, что и чат (`services/shared/dues.py`).
    "summary": {"period": "2026-10", "title": "октябрь 2026", "lines": [
        "Тариф: 5 000 ₽ в месяц",
        "За октябрь 2026 не учтено: внесено 2 000 ₽ из 5 000 ₽, осталось 3 000 ₽.",
    ]},
}), methods=["GET"])


app.add_api_route("/webapp/notifications/settings", _data({
    "ok": True,
    # Стенд отдаёт боевые значения: 20:00–08:00 (FR-G3). Раньше здесь были 21:00/09:00,
    # и браузерные замеры проверяли не то, что видит человек (docs/90 П-7, Ш-11).
    "settings": {"rehearsals": True, "dues": True, "schedule_changes": True,
                 "quiet_from": "20:00", "quiet_to": "08:00", "source": "personal"},
}), methods=["GET"])

# Заметки (FR-F7): своя личная и чужая общая — экран должен показать обе, но кнопку
# «Изменить» только у своей. Содержимое похоже на настоящее, включая переносы строк.
NOTES = [
    {"id": 11, "title": "Взять реквизит", "body": "Взять реквизит из склада.\nСпросить у Иры.",
     "tags": ["реквизит", "зал"], "scope": "personal", "scope_title": "личная",
     "author": "Тестовый Участник", "mine": True, "editable": True, "deletable": True,
     "created_at": "2026-11-03T10:00:00+04:00", "updated_at": "2026-11-03T10:00:00+04:00"},
    {"id": 12, "title": "Зал на Обороны", "body": "В зале переставили станки.",
     "tags": ["зал"], "scope": "shared", "scope_title": "общая",
     "author": "Иванов Виктор", "mine": False, "editable": False, "deletable": False,
     "created_at": "2026-11-02T18:00:00+04:00", "updated_at": "2026-11-02T18:00:00+04:00"},
]
NOTES_STATE: dict = {"notes": [dict(note) for note in NOTES], "saved": [], "deleted": []}


def reset_notes() -> None:
    """Вернуть заметки стенда к фикстуре — для тестов и `/__reset`.

    Список меняется сохранением и удалением, как боевая таблица `note`; без возврата
    заметка, созданная одним сценарием, попадала бы в «ровно две строки» другого.
    """
    NOTES_STATE["notes"] = [dict(note) for note in NOTES]
    NOTES_STATE["saved"] = []
    NOTES_STATE["deleted"] = []


@app.get("/webapp/notes/list")
async def notes_list(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    rows = NOTES_STATE["notes"]
    return JSONResponse({"ok": True, "count": len(rows), "notes": rows})


@app.post("/webapp/notes/save")
async def notes_save(request: Request):
    """Сохранение заметки: стенд запоминает, что пришло, и отвечает как боевой API."""
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    NOTES_STATE["saved"].append(body)
    note = {"id": body.get("id") or 99, "title": body.get("title") or body.get("body", "")[:40],
            "body": body.get("body") or "", "tags": body.get("tags") or [],
            "scope": body.get("scope") or "personal",
            "scope_title": "общая" if body.get("scope") == "shared" else "личная",
            "author": "Тестовый Участник", "mine": True, "editable": True,
            "deletable": True,
            "created_at": "2026-11-04T12:00:00+04:00", "updated_at": "2026-11-04T12:00:00+04:00"}
    if body.get("id"):
        rows = NOTES_STATE["notes"]
        for index, row in enumerate(rows):
            if row["id"] == body["id"]:
                rows[index] = {**row, **note}
                note = rows[index]
                break
    else:
        NOTES_STATE["notes"].append(dict(note))
    return JSONResponse({"ok": True, "note": note})


@app.delete("/webapp/notes/{note_id}")
async def notes_delete(request: Request, note_id: int):
    """Удаление заметки на стенде: строка исчезает из списка, как у боевого `deleted_at`."""
    denied = _guard(request)
    if denied is not None:
        return denied
    rows = NOTES_STATE["notes"]
    for index, row in enumerate(rows):
        if row["id"] == note_id:
            if not row.get("deletable", False):
                return JSONResponse({"detail": "Заметка не найдена.",
                                     "code": "note_not_found"}, status_code=404)
            NOTES_STATE["deleted"].append(rows.pop(index))
            return JSONResponse({"ok": True, "id": note_id})
    return JSONResponse({"detail": "Заметка не найдена.", "code": "note_not_found"},
                        status_code=404)


@app.post("/webapp/notifications/settings")
async def notifications_save(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    return JSONResponse({"ok": True, "settings": body})


# Право `admin.panel` есть только у администратора, поэтому заголовок с другой
# ролью стенд считает «без права»: экран общих значений не должен рисовать форму
# тому, кому сохранять нельзя (142 §3 строка 30, карта t_5b401a86).
NO_ADMIN_PANEL_ROLES = {"participant", "org", "master", "troupe"}


@app.get("/webapp/admin/notifications/settings")
async def admin_notifications_get(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    if (request.headers.get(ROLE_HEADER) or "").strip().lower() in NO_ADMIN_PANEL_ROLES:
        return JSONResponse({"ok": False, "code": "capability_required",
                             "detail": "capability required: admin.panel"},
                            status_code=403)
    # Общие значения студии — те же 20:00–08:00 (FR-G3, FR-G17).
    return JSONResponse({"ok": True,
                         "settings": {"rehearsals": True, "dues": True,
                                      "schedule_changes": True,
                                      "quiet_from": "20:00", "quiet_to": "08:00"}})


@app.post("/webapp/admin/notifications/settings")
async def admin_notifications_save(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    return JSONResponse({"ok": True, "settings": body})


@app.post("/webapp/availability/clear")
async def availability_clear(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    WEEK_EVENTS.append(("CLEAR", body))
    SHEET_LOADED.clear()
    # cleared — дни-отметки (Ш-53), hours — строки availability_hour: экран печатает дни
    return JSONResponse({"ok": True, "cleared": 3, "hours": 19, "start": "2026-10-26"})


@app.post("/webapp/admin/broadcast")
async def broadcast_send(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    # Прод закрывает отправку правом `notify.send` (`api/admin.py`): стенд отвечает
    # так же, иначе роль без права «успешно» рассылала бы на тестах (карта t_41a4ef6d).
    if _lacks_notify_send(request):
        return JSONResponse({"detail": "capability required: notify.send"}, status_code=403)
    body = await request.json()
    return JSONResponse({"ok": True, "recipients": 14 if not body.get("dry_run") else 0})


@app.get("/webapp/admin/broadcast/preview")
def broadcast_preview(request: Request) -> JSONResponse:
    """Кого затронет рассылка.

    Не администратору стенд отвечает 403, как продакшен роли без `notify.send`
    (`core._webapp_require` в `api/admin.py`): один стенд проверяет оба пути
    экрана — с правом и без (FR-G2, карта t_41a4ef6d).
    """
    denied = _guard(request)
    if denied is not None:
        return denied
    if _lacks_notify_send(request):
        return JSONResponse({"detail": "capability required: notify.send"}, status_code=403)
    return JSONResponse({
        "ok": True, "total": 17, "reachable": 14, "no_telegram": 3, "self": 1,
    })


# Право `feedback.send` есть у admin/org/troupe, у мастера его нет
# (`db/init/031`, docs/141 §3). Стенд отвечает как прод после карт t_4f0c64d6 и
# t_f00525ab: право приходит полем `can_send`, пределы вложения — полем `limits`
# (страница берёт числа оттуда, а не из своей разметки), POST без права — 403.
FEEDBACK_LIMITS = {"files": 3, "bytes": 8 * 1024 * 1024,
                   "mime": ["image/png", "image/jpeg", "image/webp", "image/gif"]}

#: Очередь «моих сообщений»: одно обращение со скриншотом и одно без — иначе зелёный
#: тест доказывает разметку формы ответа, которой сервер не производит (§4.8).
FEEDBACK_ITEMS = [
    {"id": 37, "kind": "bug", "text": "Чёрный экран на «Неделе»", "status": "new",
     "resolution": None, "created_at": "2026-11-09T10:00:00",
     "attachments": [{"id": 91, "name": "IMG_0421.png", "mime": "image/png",
                      "size_bytes": 1834921}]},
    {"id": 38, "kind": "wish", "text": "Хочу отчёт за месяц", "status": "seen",
     "resolution": None, "created_at": "2026-11-09T11:00:00",
     "attachments": []},
]

#: Журнал вложений (Э6, К24): по нему видно порядок presign → PUT → POST и тело
#: отправки. Сбрасывается фикстурой теста, как и FEEDBACK_EVENTS.
FEEDBACK_CALLS: list[str] = []
FEEDBACK_POSTS: list[dict] = []
#: Подменяемые коды ответов: 500 на отправке и 403 на presign — сценарии К24.
FEEDBACK_SEND_STATUS = 200
FEEDBACK_PRESIGN_STATUS = 200
FEEDBACK_UPLOADED: dict[str, bytes] = {}


@app.get("/webapp/feedback/mine")
async def feedback_mine(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    role = (request.headers.get(ROLE_HEADER) or "").strip().lower()
    return JSONResponse({"ok": True, "data": FEEDBACK_ITEMS,
                         "can_send": role != "master", "limits": FEEDBACK_LIMITS})


@app.post("/webapp/feedback/presign")
async def feedback_presign(request: Request):
    """Ссылка на загрузку скриншота: `upload_url` ведёт на приёмник PUT этого стенда.

    Право — `feedback.send`, как в бою: у мастера его нет. Квота не проверяется
    (V-055 (а)), поэтому ответ не зависит от занятого места.
    """
    denied = _guard(request)
    if denied is not None:
        return denied
    FEEDBACK_CALLS.append("presign")
    role = (request.headers.get(ROLE_HEADER) or "").strip().lower()
    if role == "master":
        return JSONResponse({"detail": "capability required: feedback.send"},
                            status_code=403)
    if FEEDBACK_PRESIGN_STATUS != 200:
        return JSONResponse({"detail": "capability required: feedback.send"},
                            status_code=FEEDBACK_PRESIGN_STATUS)
    body = await request.json()
    name = str(body.get("name") or "shot.png").lower()
    suffix = pathlib.Path(name).suffix or ".png"
    key = f"p30/stand{len(FEEDBACK_CALLS)}{suffix}"
    return JSONResponse({"ok": True, "upload_url": f"/stand/upload/{key}",
                         "object_key": key, "expires_in": 900,
                         "max_files": FEEDBACK_LIMITS["files"],
                         "max_bytes": FEEDBACK_LIMITS["bytes"]})


@app.put("/stand/upload/{object_key:path}")
async def stand_upload(object_key: str, request: Request):
    """Приёмник PUT: хранилище стенда. Запоминает байты и факт загрузки."""
    FEEDBACK_CALLS.append("PUT")
    FEEDBACK_UPLOADED[object_key] = await request.body()
    return JSONResponse({"ok": True})


@app.post("/webapp/feedback")
async def feedback_send(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    if (request.headers.get(ROLE_HEADER) or "").strip().lower() == "master":
        return JSONResponse({"detail": "capability required: feedback.send"},
                            status_code=403)
    FEEDBACK_CALLS.append("feedback")
    body = await request.json()
    FEEDBACK_POSTS.append(body)
    if FEEDBACK_SEND_STATUS != 200:
        return JSONResponse({"detail": "внутренняя ошибка"},
                            status_code=FEEDBACK_SEND_STATUS)
    return JSONResponse({"ok": True, "id": 1, "status": "new",
                         "kind_title": "Вопрос", "notified": 0,
                         "attachments": [
                             {"id": 91, "name": item.get("name"),
                              "mime": item.get("mime"), "size_bytes": 1834921}
                             for item in (body.get("attachments") or [])]})


#: Активные инвайт-коды фикстуры панели: та же форма, что отдаёт бой —
#: `select code, role, created_at, expires_at, max_uses, uses from invite_code`
#: (`api/admin.py:64-80`). Один код с ролью `master` в фикстуре, чтобы строка
#: списка «Активные коды» была на экране без выпуска: иначе проверка строки и
#: слова «педагог» держалась бы только на выпущенном коде (карта t_806a633e).
INVITE_SAMPLES = [
    {"code": "PED4GOG2", "role": "master", "participant_id": 5,
     "display_name": "Кузнецова Мария", "created_at": "2026-11-19T09:00:00+04:00",
     "expires_at": "2026-11-26T09:00:00+04:00", "max_uses": 1, "uses": 0},
]

#: Люди без Telegram — кандидаты на персональный код (`GET /webapp/admin/invite-candidates`,
#: docs/development/182 §4.3.2). Тесты возвращают список через `reset_invites()`.
INVITE_CANDIDATES = [
    {"id": 5, "display_name": "Кузнецова Мария", "role": "master"},
    {"id": 6, "display_name": "Сидоров Пётр", "role": "troupe"},
]


def reset_invites(empty: bool = False) -> None:
    """Вернуть список кодов стенда к фикстуре (или опустошить) — для тестов и `/__reset`.

    Список меняется выпуском и отзывом кода, как боевая таблица, поэтому тестам
    нужен возврат к исходному: без него код, выпущенный одним сценарием, менял бы
    «Активных кодов нет» в другом (карта t_806a633e). Кандидаты и созданные
    люди тоже возвращаются к фикстуре.
    """
    invites = ADMIN_OVERVIEW["blocks"]["invites"]
    invites[:] = [] if empty else list(INVITE_SAMPLES)
    INVITE_CANDIDATES[:] = list(_CANDIDATES_SEED)


_CANDIDATES_SEED = [dict(item) for item in INVITE_CANDIDATES]


ADMIN_OVERVIEW = {
    "ok": True,
    "allowed": ["people", "rights", "budget", "feedback", "audit", "invites"],
    "actions": {"manage_rights": True, "set_tariff": True,
                "accrue_dues": True, "issue_codes": True},
    "blocks": {
        "people": {"counts": {"active": 17}, "data": [
            {"id": 1, "display_name": "Иванов Виктор", "roles": ["admin"], "status": "active"},
            {"id": 2, "display_name": "Валерий", "roles": ["troupe"], "status": "active"},
        ]},
        "archive": {"data": [
            {"id": 9, "display_name": "Ушедший", "roles": ["troupe"], "status": "archived"},
        ]},
        "budget": {"period_title": "октябрь 2026", "data": []},
        "feedback": {"data": []},
        "audit": {"data": []},
        # Форма как в бою: `blocks["invites"] = list_invites(...)["data"]` — голый
        # список (`api/admin.py:1019-1020`), а не `{"data": [...]}`. С обёрткой экран
        # читал `(BLOCKS.invites || []).length` = undefined, ветка `!invites.length`
        # была всегда истинна, и «Активные коды» пустели даже с кодами в ответе
        # (карта t_806a633e). Выпуск и отзыв кода список меняют, как боевая таблица.
        "invites": list(INVITE_SAMPLES),
        # Матрица роль → возможности: в бою её отдаёт `capability_catalog` только с
        # правом `participants.manage` (`app/webapp.py:ADMIN_BLOCKS`). Без блока
        # стенд не воспроизводил ни дефект экрана 25, ни поведение с правом
        # (карта t_eb9e0661).
        "rights": {"matrix": [
            {"role": "admin", "caps": [
                "admin.panel", "audit.view", "budget.approve", "budget.import",
                "budget.read", "budget.read.self", "budget.write", "calendar.write",
                "feedback.send", "feedback.triage", "files.access", "files.write",
                "howto.read",
                "notes.write", "notify.send", "participants.contact",
                "participants.manage", "participants.view", "poll.manage",
                "registration.code.issue",
                "schedule.availability.self", "schedule.read.all", "schedule.slots",
                "schedule.write", "system.health"]},
            {"role": "org", "caps": [
                "budget.import", "budget.read", "budget.read.self",
                "budget.write", "calendar.write", "feedback.send", "files.access",
                "files.write",
                "notes.write", "participants.contact", "participants.view", "poll.manage",
                "schedule.availability.self",
                "schedule.read.all", "schedule.slots", "schedule.write"]},
            {"role": "master", "caps": [
                "files.access", "files.write", "notes.write", "participants.view",
                "schedule.availability.self", "schedule.read.all", "schedule.slots",
                "schedule.write"]},
            {"role": "troupe", "caps": [
                "budget.read.self", "feedback.send", "files.access", "notes.write",
                "schedule.availability.self"]},
        ]},
    },
}


async def _admin_overview(request: Request) -> JSONResponse:
    """Панель по роли: master видит только людей, troupe не видит панели вовсе.

    В бою разделы приходят списком `allowed` (`allowed_admin_blocks`): у master
    есть `participants.view`, а `invites` требует `registration.code.issue`.
    Без этого стенд отдавал всем админа, и дефект экрана 21
    (карта t_8111b38d) на нём не воспроизводился.
    """
    denied = _guard(request)
    if denied is not None:
        return denied
    role = (request.headers.get(ROLE_HEADER) or "").strip().lower()
    if role in {"master", "participant"}:
        return JSONResponse({"ok": True, "allowed": ["people"], "actions": {},
                             "blocks": {"people": ADMIN_OVERVIEW["blocks"]["people"]}})
    if role == "org":
        # У организатора есть `participants.view`, `budget.read` и `budget.write`,
        # а `registration.code.issue` у него нет: коды — работа администратора.
        # Поэтому `invites` не приходят ни блоком, ни в `allowed`, `issue_codes`
        # в ответе ложно, а `manage_rights` нет — как в бою (карта t_343d42fe:
        # у org экран звал к кнопке, которой у него нет; карта t_c6a13266: без
        # `manage_rights` нет и архива; карта t_eb9e0661: без права нет ни
        # матрицы, ни формы выдачи).
        blocks = {name: ADMIN_OVERVIEW["blocks"][name] for name in ("people", "budget")}
        actions = {name: value for name, value in ADMIN_OVERVIEW["actions"].items()
                   if name != "issue_codes"}
        actions["manage_rights"] = False
        return JSONResponse({"ok": True, "allowed": ["people", "budget"],
                             "actions": actions, "blocks": blocks})
    if role == "troupe":
        return JSONResponse({"detail": "admin_panel_forbidden"}, status_code=403)
    return JSONResponse(ADMIN_OVERVIEW)


app.add_api_route("/webapp/admin/overview", _admin_overview, methods=["GET"])


# ------------------------------------------------ V-037: дисциплины и роли педагога
# Стенд знает те же четыре дисциплины и в том же порядке, что `db/init/029`, и
# отвечает по правилам `api/admin.py` после V-037: роль педагога выдаётся без
# дисциплины, а состояние «нет дисциплины» приходит предупреждением (`warnings`).
# Журналы тел запросов нужны браузерному сценарию: он доказывает форму — что
# нарисовано и что ушло на сервер (карта t_6e49e144).
DISCIPLINE_CATALOGUE = [
    {"code": "acting", "name": "Актёрское мастерство"},
    {"code": "music", "name": "Музыка"},
    {"code": "dance", "name": "Танец"},
    {"code": "speech", "name": "Сценическая речь"},
]

#: Кто какие коды ведёт и какие роли у людей. Сценарий меняет их запросами.
DISCIPLINES_STATE: dict[int, list[str]] = {}
ROLES_STATE: dict[int, list[str]] = {1: ["admin"], 2: ["troupe"], 30: ["troupe"]}
GRANT_EVENTS: list[dict] = []
DISCIPLINE_EVENTS: list[dict] = []

#: Тексты предупреждения стенда — те же, что `core.DISCIPLINE_WARNING_TEXTS`:
#: форма ответа одна, иначе браузерный тест был бы зелёным на словах, которых
#: сервер не производит.
WARNING_TEXTS = {
    "admin": "У педагога нет дисциплины: тренинг он назначит, но без предмета — "
             "в состав войдут все педагоги. Выберите дисциплину в карточке.",
    "self": "Дисциплина не выбрана: тренинг назначить можно, но без предмета — "
            "в состав войдут все педагоги. Поменять её может администратор.",
}

MANAGE_FORBIDDEN = {"code": "participants_manage_forbidden",
                    "detail": "Роли и дисциплины педагога меняет администратор."}


def _role_of(request: Request) -> str:
    return (request.headers.get(ROLE_HEADER) or "admin").strip().lower()


def _disciplines_of(participant_id: int) -> list[dict]:
    """Дисциплины человека в порядке справочника (`sort_order`), а не вставки."""
    codes = DISCIPLINES_STATE.get(participant_id, [])
    return [dict(item) for item in DISCIPLINE_CATALOGUE if item["code"] in codes]


def _warnings_of(participant_id: int, audience: str) -> list[dict]:
    roles = ROLES_STATE.get(participant_id, [])
    if "master" not in roles or DISCIPLINES_STATE.get(participant_id):
        return []
    return [{"code": "master_without_discipline", "text": WARNING_TEXTS[audience]}]


@app.get("/webapp/form-data")
def stand_form_data(request: Request) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    return JSONResponse({"ok": True, "disciplines": DISCIPLINE_CATALOGUE,
                         "my_disciplines": _disciplines_of(30)})


@app.get("/webapp/profile")
def stand_profile(request: Request) -> JSONResponse:
    """Анкета: у мастера — свои дисциплины и предупреждение, у остальных пусто."""
    denied = _guard(request)
    if denied is not None:
        return denied
    role = _role_of(request)
    roles = list(ROLES_STATE.get(30, [role]))
    if role in ("master", "admin", "org", "troupe") and role not in roles:
        roles.append(role)
    disciplines = _disciplines_of(30)
    return JSONResponse({
        "ok": True,
        "profile": {"name": "Тестовый Участник", "short_aliases": ["тест"],
                    "ai_manifest": "", "travel_minutes": 60, "roles": ["troupe"]},
        "projects": [],
        "disciplines": disciplines,
        "warnings": [] if "master" not in roles else _warnings_of(30, "self"),
    })


@app.post("/webapp/admin/discipline")
async def stand_admin_discipline(request: Request) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    if _role_of(request) != "admin":
        return JSONResponse(MANAGE_FORBIDDEN, status_code=403)
    body = await request.json()
    DISCIPLINE_EVENTS.append(body)
    try:
        participant_id = int(body["participant_id"])
    except (KeyError, TypeError, ValueError):
        return JSONResponse({"detail": "validation_failed"}, status_code=422)
    code = body.get("discipline")
    if code not in {item["code"] for item in DISCIPLINE_CATALOGUE}:
        return JSONResponse({"detail": "unknown_discipline"}, status_code=400)
    current = DISCIPLINES_STATE.setdefault(participant_id, [])
    if body.get("enabled", True):
        if code not in current:
            current.append(code)
    elif code in current:
        current.remove(code)
    disciplines = _disciplines_of(participant_id)
    return JSONResponse({"ok": True, "participant_id": participant_id,
                         "disciplines": disciplines,
                         "warnings": _warnings_of(participant_id, "admin")})


@app.post("/webapp/admin/grant")
async def stand_admin_grant(request: Request) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    if _role_of(request) != "admin":
        return JSONResponse(MANAGE_FORBIDDEN, status_code=403)
    body = await request.json()
    GRANT_EVENTS.append(body)
    participant_id = int(body["participant_id"])
    roles = ROLES_STATE.setdefault(participant_id, ["troupe"])
    role = body.get("role")
    if role and body.get("enabled", True):
        if role not in roles:
            roles.append(role)
        for code in body.get("disciplines") or []:
            current = DISCIPLINES_STATE.setdefault(participant_id, [])
            if code not in current:
                current.append(code)
    elif role and role in roles:
        roles.remove(role)
    return JSONResponse({"ok": True, "roles": list(roles), "capabilities": [],
                         "warnings": _warnings_of(participant_id, "admin")})


#: Код на стенде — фиксированный, зато в алфавите `core.CODE_ALPHABET`
#: (`ABCDEFGHJKLMNPQRSTUVWXYZ23456789`): экран печатает его как есть.
INVITE_CODE = "PED7AGK2"

#: Ответ `POST /webapp/admin/invite` в боевой форме (`api/admin.py:57-58`):
#: экран читает только `code`, но `role` и `expires_at` в ответе есть, и стенд,
#: который их не отдаёт, скрыл бы расхождение контракта (docs/development/176 §9.9).
INVITE_ROLES = ("admin", "org", "troupe", "master")
INVITE_ISSUE_REQUIRED = "registration.code.issue"


@app.get("/webapp/admin/invite-candidates")
def stand_invite_candidates(request: Request, q: str = "") -> JSONResponse:
    """Кандидаты на персональный код: люди без Telegram (docs/development/182 §4.3.2).

    Форма ответа боевая: `{"ok": true, "data": [{id, display_name, role}]}`.
    Пустой `q` отдаёт всех — как `_search_candidates` в бою.
    """
    denied = _guard(request)
    if denied is not None:
        return denied
    if _role_of(request) != "admin":
        return JSONResponse({"detail": f"capability required: {INVITE_ISSUE_REQUIRED}"},
                            status_code=403)
    needle = (q or "").strip().lower()
    rows = [dict(item) for item in INVITE_CANDIDATES
            if not needle or needle in item["display_name"].lower()]
    return JSONResponse({"ok": True, "data": rows})


@app.post("/webapp/admin/person-new")
async def stand_person_new(request: Request) -> JSONResponse:
    """Завести человека без Telegram: правила `api/admin.py:1074-1112`.

    Одно слово в имени — 400 `need_full_name`, дубль фамилии и имени — 409
    `person_key_taken`; созданный человек сразу виден в поиске кандидатов.
    """
    denied = _guard(request)
    if denied is not None:
        return denied
    if _role_of(request) != "admin":
        return JSONResponse({"detail": f"capability required: {INVITE_ISSUE_REQUIRED}"},
                            status_code=403)
    body = await request.json()
    display_name = " ".join(str((body or {}).get("display_name") or "").split())
    role = (body or {}).get("role") or "troupe"
    if role not in {"org", "troupe", "master"}:
        return JSONResponse({"detail": "validation_failed"}, status_code=422)
    if len(display_name.split()) < 2:
        return JSONResponse({"detail": "Напишите фамилию и имя: «Фамилия Имя».",
                             "code": "need_full_name"}, status_code=400)
    key = display_name.lower()
    if any(item["display_name"].lower() == key for item in INVITE_CANDIDATES):
        return JSONResponse({"detail": "Такой человек уже есть в списке — найдите его "
                                       "поиском или уточните имя.",
                             "code": "person_key_taken"}, status_code=409)
    person = {"id": max([item["id"] for item in INVITE_CANDIDATES] or [0]) + 1,
              "display_name": display_name, "role": role}
    INVITE_CANDIDATES.append(person)
    return JSONResponse({"ok": True, "participant": dict(person)})


@app.post("/webapp/admin/invite")
async def stand_admin_invite(request: Request) -> JSONResponse:
    """Выпуск персонального кода: та же форма ответа и те же отказы, что у сервера.

    Без этого обработчика браузерный сценарий выпуска уходил в 404 и лист не
    открывался (docs/development/176 §9.9). Проверки идут в порядке боевого пути
    (`docs/development/182 §4.3.4`): токен (`_guard`), право
    `registration.code.issue`, существование человека без Telegram и не-`admin`
    роль; роль берётся из записи, а не из тела.

    Выпущенный код дописывается в `blocks["invites"]`, как бой пишет строку в
    `invite_code`: иначе экран после выпуска звал бы `refresh()`, получал прежний
    список и «Активных кодов» на стенде нельзя было бы увидеть вовсе (карта
    t_806a633e). Код на стенде один и тот же, поэтому прежняя строка с тем же
    кодом заменяется, а не дублируется; тесты возвращают фикстуру
    `reset_invites()`.
    """
    denied = _guard(request)
    if denied is not None:
        return denied
    if _role_of(request) != "admin":
        return JSONResponse({"detail": f"capability required: {INVITE_ISSUE_REQUIRED}"},
                            status_code=403)
    body = await request.json()
    participant_id = (body or {}).get("participant_id")
    person = next((item for item in INVITE_CANDIDATES if item["id"] == participant_id), None)
    if person is None:
        return JSONResponse({"detail": "participant_not_found"}, status_code=404)
    role = person["role"]
    if role not in INVITE_ROLES or role == "admin":
        return JSONResponse({"detail": "admin не выдаётся кодом: только через ADMIN_CHAT_ID"},
                            status_code=400)
    expires_at = "2026-11-26T12:00:00+04:00"
    invites = ADMIN_OVERVIEW["blocks"]["invites"]
    invites[:] = [item for item in invites if item.get("code") != INVITE_CODE]
    invites.insert(0, {"code": INVITE_CODE, "role": role,
                       "participant_id": person["id"], "display_name": person["display_name"],
                       "created_at": "2026-11-19T12:00:00+04:00",
                       "expires_at": expires_at, "max_uses": 1, "uses": 0})
    return JSONResponse({"ok": True, "code": INVITE_CODE, "role": role,
                         "participant_id": person["id"],
                         "display_name": person["display_name"],
                         "expires_at": expires_at})


@app.post("/webapp/admin/invite-revoke")
async def stand_admin_invite_revoke(request: Request) -> JSONResponse:
    """Отзыв кода: строка уходит из списка, как боевой `update ... expires_at = now()`.

    Экран зовёт этот адрес кнопкой «Отозвать» у каждой строки списка, и коды в
    списке теперь есть — без обработчика кнопка получала 404 и молча показывала
    ошибку (карта t_806a633e). Отказы те же: токен, право `registration.code.issue`,
    404 `invite_not_found_or_used`, если кода в списке нет (`api/admin.py:83-95`).
    """
    denied = _guard(request)
    if denied is not None:
        return denied
    if _role_of(request) != "admin":
        return JSONResponse({"detail": f"capability required: {INVITE_ISSUE_REQUIRED}"},
                            status_code=403)
    body = await request.json()
    code = (body or {}).get("code") or ""
    invites = ADMIN_OVERVIEW["blocks"]["invites"]
    left = [item for item in invites if item.get("code") != code]
    if len(left) == len(invites):
        return JSONResponse({"detail": "invite_not_found_or_used"}, status_code=404)
    invites[:] = left
    return JSONResponse({"ok": True, "code": code})


def _person_card_payload(participant_id: int) -> dict:
    """Карточка человека на стенде: те же ключи, что `core._person_card`."""
    known = {person["id"]: person for person in ADMIN_OVERVIEW["blocks"]["people"]["data"]}
    person = known.get(participant_id, {"display_name": "Тестовый Участник"})
    return {
        "id": participant_id,
        "display_name": person.get("display_name"),
        "roles": list(ROLES_STATE.get(participant_id, ["troupe"])),
        "status": person.get("status", "active"),
        "disciplines": _disciplines_of(participant_id),
        "warnings": _warnings_of(participant_id, "admin"),
        "phone": "+7 900 000-00-00",
        "tariff": {"tariff": 5000},
    }


@app.api_route("/webapp/admin/person", methods=["GET", "POST"])
async def stand_admin_person(request: Request) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    # У труппы нет `participants.view`: карточку она не открывает (как в бою).
    if _role_of(request) == "troupe":
        return JSONResponse({"detail": "capability required: participants.view"},
                            status_code=403)
    if request.method == "POST":
        body = await request.json()
    else:
        body = {"participant_id": request.query_params.get("participant_id")}
    raw = body.get("participant_id")
    participant_id = int(raw) if raw not in (None, "") else 2
    return JSONResponse({"ok": True, "data": _person_card_payload(participant_id)})


# Очередь обращений: право `feedback.triage` есть только у администратора (V-005:
# обращения идут ему дайджестом), поэтому org, master и troupe получают 403 — как
# в `api/admin.py` (`core._webapp_require`). Журнал нужен браузерному тесту, чтобы
# проверить главное: без права очередь не запрашивается вовсе, а не приходит
# пустой (карта t_83a64c1f).
FEEDBACK_EVENTS: list[str] = []

NO_FEEDBACK_TRIAGE_ROLES = {"participant", "org", "master", "troupe"}

#: Образец очереди для теста скриншота (К25): одно обращение со скриншотом, одно без.
#: По умолчанию очередь стенда пуста — пустое состояние проверяет
#: `test_miniapp_feedback_rights.py`, и его нельзя ломать чужой фикстурой (§4.8).
FEEDBACK_QUEUE_SAMPLE: list[dict] = [
    {"id": 37, "kind": "bug", "text": "Чёрный экран на «Неделе»", "status": "new",
     "resolution": None, "created_at": "2026-11-09T10:00:00", "resolved_at": None,
     "author": "Валерий",
     "attachments": [{"id": 91, "name": "IMG_0421.png", "mime": "image/png",
                      "size_bytes": 1834921}]},
    {"id": 38, "kind": "wish", "text": "Хочу отчёт за месяц", "status": "new",
     "resolution": None, "created_at": "2026-11-09T11:00:00", "resolved_at": None,
     "author": "Валерий", "attachments": []},
]
FEEDBACK_QUEUE: list[dict] = []


@app.get("/webapp/admin/feedback")
def admin_feedback_queue(request: Request) -> JSONResponse:
    denied = _guard(request)
    if denied is not None:
        return denied
    role = (request.headers.get(ROLE_HEADER) or "").strip().lower()
    FEEDBACK_EVENTS.append(role or "admin")
    if role in NO_FEEDBACK_TRIAGE_ROLES:
        return JSONResponse({"detail": "capability required: feedback.triage"},
                            status_code=403)
    return JSONResponse({"ok": True, "data": FEEDBACK_QUEUE,
                         "counts": {"new": len(FEEDBACK_QUEUE), "seen": 0, "planned": 0,
                                    "done": 0, "rejected": 0}})


app.add_api_route("/webapp/admin/dues", _data({
    "ok": True, "period": "2026-10", "period_title": "октябрь 2026",
    "totals": {"people": 17, "charged": 12, "due": 60000.0, "paid": 42000.0},
    "periods": [
        {"period": "2026-10", "title": "октябрь 2026", "charged": 12,
         "due": 60000.0, "paid": 42000.0},
    ],
    "data": [
        {"id": 1, "display_name": "Иванов Виктор", "status": "active",
         "tariff": 5000.0, "tariff_from": "2026-01-01", "amount_due": 5000.0,
         "amount_paid": 5000.0, "charged": True, "tariff_applies": True},
        {"id": 2, "display_name": "Валерий", "status": "active",
         "tariff": 5000.0, "tariff_from": "2026-01-01", "amount_due": 5000.0,
         "amount_paid": 2000.0, "charged": True, "tariff_applies": True},
        {"id": 4, "display_name": "Без Тарифа", "status": "active",
         "tariff": None, "tariff_from": None, "amount_due": 0.0,
         "amount_paid": 0.0, "charged": False, "tariff_applies": False},
    ],
}), methods=["GET"])


@app.post("/webapp/admin/dues/accrue")
async def admin_dues_accrue(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    return JSONResponse({"ok": True, "period": body.get("period"), "created": 3,
                         "skipped": 9, "amount_total": 15000.0, "rows": []})


@app.get("/webapp/admin/t/{tab}", response_class=HTMLResponse)
def admin_tab(tab: str):
    return HTMLResponse(pages.ADMIN_PAGE.replace('window.ADMIN_TAB = ""',
                                                 'window.ADMIN_TAB = "' + tab + '"'))


@app.get("/webapp/grid")
def grid(request: Request):
    """Сетка из базы: организатору — данные, участнику — 403 (FR-H9). Записи нет (П-3)."""
    denied = _guard(request)
    if denied is not None:
        return denied
    if _is_participant(request):
        return JSONResponse({"detail": "capability required: schedule.read.all"},
                            status_code=403)
    return {
        "ok": True, "month": "2026-11",
        "days": [f"2026-11-{day:02d}" for day in range(1, 31)],
        "weekdays": [], "words": {},
        "people": [{"id": 1, "name": "Студиец", "self": True}],
        "marks": {}, "diffs": [],
    }


def _month_cells() -> dict:
    """Клетки месяца на стенде: слова состояний и одно расхождение с базой.

    Одно расхождение нужно, чтобы браузерный тест видел и подчёркивание клетки,
    и строку списка «Расхождения с базой».
    """
    busy = {"state": "busy", "word": "занят", "text": "занят до 18:30",
            "base": "busy", "base_word": "занят", "diff": False, "source": "sheet"}
    free = {"state": "free", "word": "свободен", "text": "свободен",
            "base": "free", "base_word": "свободен", "diff": False, "source": "sheet"}
    diff = {"state": "busy", "word": "занят", "text": "занят",
            "base": "free", "base_word": "свободен", "diff": True, "source": "sheet",
            "diff_text": "Тестовый Участник: в таблице «занят», в базе «свободен»"}
    empty = {"state": "empty", "word": "не отмечено", "text": "", "base": "empty",
             "base_word": "не отмечено", "diff": False, "source": "base"}
    first = {f"2026-11-{day:02d}": (busy if day == 3 else free if day == 4 else empty)
             for day in range(1, 31)}
    second = {"2026-11-03": diff}
    return {"30": first, "31": second}


@app.get("/webapp/month-grid")
def month_grid(request: Request):
    """Сетка месяца: организатору — данные листа, участнику — 403 (FR-H9, З9)."""
    denied = _guard(request)
    if denied is not None:
        return denied
    if _is_participant(request):
        return JSONResponse({"detail": "capability required: schedule.read.all"},
                            status_code=403)
    return JSONResponse({
        "ok": True, "month": "2026-11",
        "days": [f"2026-11-{day:02d}" for day in range(1, 31)],
        "weekdays": [(day % 7) for day in range(1, 31)],
        "words": {"free": "свободен", "busy": "занят", "uncertain": "не уверен",
                  "empty": "не отмечено", "unparsed": "не разобрано"},
        "people": [
            {"id": 30, "name": "Тестовый Участник", "self": True, "sheet": "",
             "in_sheet": True},
            {"id": 31, "name": "Второй Студиец", "self": False, "sheet": "",
             "in_sheet": True},
        ],
        "cells": _month_cells(),
        "diffs": [{"day": "2026-11-03", "person": "Второй Студиец", "sheet": "занят",
                   "base": "свободен",
                   "text": "Второй Студиец: в таблице «занят», в базе «свободен»"}],
        "sheet": {"available": True, "reason": "", "days_missing": [],
                  "month_in_sheet": True},
        "note": "",
    })


@app.post("/webapp/tx/save")
async def tx_save(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    if body.get("purpose") == "__422__":
        return JSONResponse({"detail": [{"loc": ["body", "amount"],
                                         "msg": "Input should be a valid number",
                                         "type": "float_parsing"}]}, status_code=422)
    return JSONResponse({"ok": True,
                         "tx": {"id": 1, "period": "2026-10",
                                "amount": float(body.get("amount") or 0),
                                "category": body.get("category") or "Прочее"},
                         "sheet": "ok", "sheet_error": None})


def _stand_file_row(row: dict) -> dict:
    """Строка файла той же формы, что отдаёт tool-api: слово вида, место, описание.

    Слово считает `app.file_kind.kind_word` — тот же модуль, что у сервера: второго
    списка расширений на стенде нет (docs/development/192 §4.4). Стенд, который
    придумывает слово сам, разошёлся бы с боевым ответом молча.
    """
    row = dict(row)
    row.setdefault("storage", "garage")
    row.setdefault("description", None)
    row.setdefault("kind_word", file_kind.kind_word(row.get("kind"), row.get("name") or ""))
    return row


def _files_with_words(payload: dict) -> dict:
    """Ответ стенда со словами вида во всех строках списка файлов."""
    answer = dict(payload)
    answer["data"] = [_stand_file_row(row) for row in payload["data"]]
    return answer


app.add_api_route("/webapp/files/list", _files_data(_files_with_words({
    "ok": True,
    "data": [
        {"id": 1, "name": "Репетиция 12 октября.m4a", "kind": "audio", "size_bytes": 18 * 1024 * 1024,
         "duration_sec": 2680, "folder": None, "folder_id": None},
        {"id": 2, "name": "Гаммы для хора.pdf", "kind": "document", "size_bytes": 420 * 1024,
         "duration_sec": None, "folder": None, "folder_id": None},
        {"id": 3, "name": "01 Увертюра.mp3", "kind": "audio", "size_bytes": 6 * 1024 * 1024,
         "duration_sec": 184, "folder": "Спектакль/Музыка", "folder_id": 7},
        # Шесть имён с подчёркиваниями — стенд для сетки плиток (155 §2.2): самое
        # длинное 67 знаков. Первые три и их порядок не меняются: на них опираются
        # `nth(1)`/`nth(2)` в тестах просмотра.
        {"id": 4, "name": "Смета_на_реквизит_«Пурга»_вторая_редакция_согласованная.xlsx",
         "kind": "text", "size_bytes": 96 * 1024, "duration_sec": None,
         "folder": "Спектакли/Пурга", "folder_id": 4},
        {"id": 5, "name": "Монолог_Гамлета_«Быть_или_не_быть,_вот_в_чём_вопрос»_VIKENT_RU.png",
         "kind": "image", "size_bytes": 1169163, "duration_sec": None,
         "folder": "Спектакли/Бунин", "folder_id": 2},
        {"id": 6, "name": "Запись_репетиции_второго_состава_полный_прогон_акт_первый.m4a",
         "kind": "audio", "size_bytes": 14 * 1024 * 1024, "duration_sec": 3620,
         "folder": "Спектакли/Бунин", "folder_id": 2},
        {"id": 7, "name": "Программа_концерта_2026_финальная_версия_для_печати.pdf",
         "kind": "text", "size_bytes": 512 * 1024, "duration_sec": None,
         "folder": "Архив 2024", "folder_id": 5},
        {"id": 8, "name": "Афиша_осеннего_сезона_вариант_с_текстом_без_логотипа.png",
         "kind": "image", "size_bytes": 2 * 1024 * 1024, "duration_sec": None,
         "folder": None, "folder_id": None},
        {"id": 9, "name": "Список_реквизита_к_спектаклю_с_пометками_цеха.txt",
         "kind": "text", "size_bytes": 12 * 1024, "duration_sec": None,
         "folder": "Спектакли/Бунин/заметки", "folder_id": 3},
    ],
    "quota": {"used": 25 * 1024 * 1024, "total": 1024 * 1024 * 1024, "left": 999 * 1024 * 1024},
})))

# Папка по номеру: 7 — только звук, 8 — только документы, 9 — только картинки,
# 10 — смешанная, 11 — звук/документ/звук (очередь), 12 — отказ архива (413).
# Нужны, чтобы проверить кнопки и плеер по набору видов (А3 §6). Ссылки файлов — те
# же адреса, что отдаёт `/webapp/files/{id}/view`: иначе строка папки ведёт на экран
# «Файл не найден», и сквозной сценарий «в папке картинка → нажал → вижу картинку»
# на стенде не проходит, хотя тесты зелёные (карта t_4e6780d1).
FOLDER_FILES = {
    7: {"ok": True, "folder": {"id": 7, "path": "Спектакль/Музыка", "scope": "folder"},
        "count": 3, "data": [
            {"id": 31, "name": "01 Увертюра.mp3", "kind": "audio", "duration_sec": 184, "url": "/stand/tone.wav?track=1"},
            {"id": 32, "name": "02 Выход героя.mp3", "kind": "audio", "duration_sec": 96, "url": "/stand/tone.wav?track=2"},
            {"id": 33, "name": "03 Финал.mp3", "kind": "audio", "duration_sec": 241, "url": "/stand/tone.wav?track=3"},
        ]},
    8: {"ok": True, "folder": {"id": 8, "path": "Документы/Ноты", "scope": "folder"},
        "count": 2, "data": [
            {"id": 41, "name": "Гаммы для хора.pdf", "kind": "text", "duration_sec": None, "url": "/stand/sample.pdf"},
            {"id": 42, "name": "Программа концерта.pdf", "kind": "text", "duration_sec": None, "url": "/stand/sample.pdf"},
        ]},
    9: {"ok": True, "folder": {"id": 9, "path": "Спектакль/Афиши", "scope": "folder"},
        "count": 2, "data": [
            {"id": 51, "name": "Афиша.png", "kind": "image", "duration_sec": None, "url": "/stand/image.png"},
            {"id": 52, "name": "Сцена.png", "kind": "image", "duration_sec": None, "url": "/stand/image.png"},
        ]},
    10: {"ok": True, "folder": {"id": 10, "path": "Спектакль/Пурга", "scope": "folder"},
         "count": 4, "data": [
            {"id": 31, "name": "01 Увертюра.mp3", "kind": "audio", "duration_sec": 184, "url": "/stand/tone.wav?track=1"},
            {"id": 41, "name": "Гаммы для хора.pdf", "kind": "text", "duration_sec": None, "url": "/stand/sample.pdf"},
            {"id": 51, "name": "Афиша.png", "kind": "image", "duration_sec": None, "url": "/stand/image.png"},
            # Строка ссылки на Drive в папке (§8.5): ни `url`, ни длительности —
            # «Открыть в Drive», а не плеер. Остальные строки не меняются.
            {"id": 12, "name": "Пурга — папка в Drive", "kind": "folder", "kind_word": "папка",
             "storage": "drive", "duration_sec": None,
             "drive_url": "https://drive.google.com/drive/folders/1FoLdEr123456789"},
        ]},
    11: {"ok": True, "folder": {"id": 11, "path": "Спектакль/Прогон", "scope": "folder"},
         "count": 3, "data": [
            {"id": 31, "name": "01 Увертюра.mp3", "kind": "audio", "duration_sec": 184, "url": "/stand/tone.wav?track=1"},
            {"id": 41, "name": "Гаммы для хора.pdf", "kind": "text", "duration_sec": None, "url": "/stand/sample.pdf"},
            {"id": 32, "name": "02 Выход героя.mp3", "kind": "audio", "duration_sec": 96, "url": "/stand/tone.wav?track=2"},
        ]},
    12: {"ok": True, "folder": {"id": 12, "path": "Спектакль/Большая", "scope": "folder"},
         "count": 1, "data": [
            {"id": 41, "name": "Гаммы для хора.pdf", "kind": "text", "duration_sec": None, "url": "/stand/sample.pdf"},
        ]},
}


#: Папки стенда, лежащие в поддереве спектакля, и папка вне спектаклей (V-152, §4.2).
SHOW_CONTENT_FOLDER_IDS = {7, 9, 11, 12}
SHOW_NODE_FOLDER_IDS = {10}          # сам узел «Спектакль/Пурга»: мастеру класть нельзя
CLOSED_CONTENT_FOLDER_IDS = {8}      # «Документы/Ноты» — труппе не видна вовсе
#: Файлы из закрытой для труппы папки: `/view` и `/link` отвечают им 403 `file_forbidden`.
CLOSED_CONTENT_FILE_IDS = {41, 42}

#: Файлы, у которых владелец — человек стенда: остальные строки папки считаются чужими.
OWNED_FILES = {31: True, 41: True}


def _content_flags(role: str, folder_id: int) -> dict:
    """`can_write`/`can_manage` самой папки по роли (docs 205 §4.3, §5.1)."""
    full = role in {"", "admin", "org"}
    can_write = full
    if role == "master":
        can_write = (folder_id in SHOW_CONTENT_FOLDER_IDS
                     and folder_id not in SHOW_NODE_FOLDER_IDS)
    return {"can_write": can_write, "can_manage": full}


def _file_flags(role: str, folder_id: int, file_id: int) -> dict:
    """`owner`/`can_edit`/`can_delete` строки папки (docs 205 §4.5, §5.1).

    Свой файл правит и удаляет владелец; чужой в активной общей папке — организатор
    (V-154). Админ, педагог и труппа чужой файл не трогают: у них `false`.
    """
    owner = bool(OWNED_FILES.get(file_id))
    foreign_ok = role == "org" and folder_id not in CLOSED_CONTENT_FOLDER_IDS
    return {"owner": owner, "can_edit": owner or foreign_ok,
            "can_delete": owner or foreign_ok}


def _files_folder_files():
    """Ответ стенда «файлы папки»: данные зависят от номера папки и роли."""

    async def handler(request: Request, folder_id: int):
        denied = _files_guard(request)
        if denied is not None:
            return denied
        role = _role_of(request)
        if role in {"troupe", "participant"} and folder_id in CLOSED_CONTENT_FOLDER_IDS:
            # Закрытая общая папка — 403 `folder_forbidden`, а не пустой список (§4.4).
            return JSONResponse({"ok": False, "code": "folder_forbidden",
                                 "detail": "Эта папка закрыта."}, status_code=403)
        key = folder_id if folder_id in FOLDER_FILES else 7
        payload = FOLDER_FILES[key]
        answer = dict(payload)
        folder = dict(payload.get("folder") or {})
        folder.update(_content_flags(role, key))
        answer["folder"] = folder
        answer["data"] = [dict(_stand_file_row(row), **_file_flags(role, key, row["id"]))
                          for row in payload["data"]]
        return JSONResponse(answer)
    return handler


app.add_api_route("/webapp/folder/{folder_id}/files", _files_folder_files(), methods=["GET"])

# Экран файла (А3): один ответ на каждый вид и по отказу на 404/410.
VIEW_FILES = {
    1: {"ok": True, "id": 1, "url": "/stand/tone.wav", "expires_in": 900, "kind": "audio",
        "name": "Репетиция 12 октября.m4a", "mime": "audio/mp4",
        "size_bytes": 18 * 1024 * 1024, "ext": "m4a", "folder": None,
        "as_admin": False, "cold_restored": False},
    2: {"ok": True, "id": 2, "url": "/stand/sample.pdf", "expires_in": 900, "kind": "text",
        "name": "Гаммы для хора.pdf", "mime": "application/pdf",
        "size_bytes": 430 * 1024, "ext": "pdf", "folder": None,
        "as_admin": False, "cold_restored": False},
    3: {"ok": True, "id": 3, "url": "/stand/image.png", "expires_in": 900, "kind": "image",
        "name": "01 Увертюра.png", "mime": "image/png", "size_bytes": 6 * 1024 * 1024,
        "ext": "png", "folder": "Спектакль/Музыка", "as_admin": False,
        "cold_restored": False},
    4: {"ok": True, "id": 4, "url": "/stand/program.txt", "expires_in": 900, "kind": "text",
        "name": "Программа.txt", "mime": "text/plain", "size_bytes": 512,
        "ext": "txt", "folder": None, "as_admin": False, "cold_restored": False},
    5: {"ok": True, "id": 5, "url": "/stand/archive.bin", "expires_in": 900, "kind": "other",
        "name": "Архив.bin", "mime": "application/octet-stream", "size_bytes": 2048,
        "ext": "bin", "folder": None, "as_admin": False, "cold_restored": False},
    # Ссылка «протухла»: картинка отвечает 403, и экран обязан повторить запрос
    # ровно один раз, а потом показать заглушку (А3 §7.6).
    6: {"ok": True, "id": 6, "url": "/stand/expired.png", "expires_in": 900, "kind": "image",
        "name": "Протухшая ссылка.png", "mime": "image/png", "size_bytes": 2048,
        "ext": "png", "folder": None, "as_admin": False, "cold_restored": False},
    # Файлы папки 7: без них «Скачать» в строке получала 404, хотя строка есть.
    31: {"ok": True, "id": 31, "url": "/stand/tone.wav?track=1", "expires_in": 900,
         "kind": "audio", "name": "01 Увертюра.mp3", "mime": "audio/mpeg",
         "size_bytes": 18 * 1024 * 1024, "ext": "mp3", "folder": "Спектакль/Музыка",
         "as_admin": False, "cold_restored": False},
    32: {"ok": True, "id": 32, "url": "/stand/tone.wav?track=2", "expires_in": 900,
         "kind": "audio", "name": "02 Выход героя.mp3", "mime": "audio/mpeg",
         "size_bytes": 9 * 1024 * 1024, "ext": "mp3", "folder": "Спектакль/Музыка",
         "as_admin": False, "cold_restored": False},
    33: {"ok": True, "id": 33, "url": "/stand/tone.wav?track=3", "expires_in": 900,
         "kind": "audio", "name": "03 Финал.mp3", "mime": "audio/mpeg",
         "size_bytes": 24 * 1024 * 1024, "ext": "mp3", "folder": "Спектакль/Музыка",
         "as_admin": False, "cold_restored": False},
    # Длинное имя в две строки: экран обязан уложиться в высоту без прокрутки (К8).
    8: {"ok": True, "id": 8, "url": "/stand/image.png", "expires_in": 900, "kind": "image",
        "name": "Монолог Гамлета «Быть или не быть, вот в чём вопрос» — снимок экрана 09.11.2026.png",
        "mime": "image/png", "size_bytes": 1169163, "ext": "png",
        "folder": "Личное/Фото", "as_admin": False, "cold_restored": False},
    # Файлы папок 8–12: тот же id, что в `FOLDER_FILES`. Без этих записей строка
    # папки открывала «Файл не найден», а браузерный тест этого не замечал — он ждал
    # только адрес (карта t_4e6780d1).
    41: {"ok": True, "id": 41, "url": "/stand/sample.pdf", "expires_in": 900, "kind": "text",
         "name": "Гаммы для хора.pdf", "mime": "application/pdf", "size_bytes": 430 * 1024,
         "ext": "pdf", "folder": "Документы/Ноты", "as_admin": False, "cold_restored": False},
    42: {"ok": True, "id": 42, "url": "/stand/sample.pdf", "expires_in": 900, "kind": "text",
         "name": "Программа концерта.pdf", "mime": "application/pdf", "size_bytes": 210 * 1024,
         "ext": "pdf", "folder": "Документы/Ноты", "as_admin": False, "cold_restored": False},
    51: {"ok": True, "id": 51, "url": "/stand/image.png", "expires_in": 900, "kind": "image",
         "name": "Афиша.png", "mime": "image/png", "size_bytes": 96 * 1024,
         "ext": "png", "folder": "Спектакль/Афиши", "as_admin": False, "cold_restored": False},
    52: {"ok": True, "id": 52, "url": "/stand/image.png", "expires_in": 900, "kind": "image",
         "name": "Сцена.png", "mime": "image/png", "size_bytes": 120 * 1024,
         "ext": "png", "folder": "Спектакль/Афиши", "as_admin": False, "cold_restored": False},
    # Скриншот обращения (Э6): миниатюра в очереди разбора ведёт на экран файла, а
    # картинку берёт из этого ответа — без записи строка осталась бы без миниатюры.
    91: {"ok": True, "id": 91, "url": "/stand/image.png", "expires_in": 900,
         "kind": "image", "name": "IMG_0421.png", "mime": "image/png",
         "size_bytes": 1834921, "ext": "png", "folder": None, "as_admin": True,
         "cold_restored": False},
    # Два расположения (docs/development/192 §6.8): у ссылки на Drive нет ни `url`,
    # ни `expires_in`, ни `ext` — только `type='external'` и адрес в Drive.
    11: {"ok": True, "id": 11, "type": "external", "kind": "text", "kind_word": "документ",
         "storage": "drive", "name": "Смета на реквизит — Drive",
         "open_url": "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUv/view",
         "drive_path": "Спектакли/Пурга", "description": "Считает бухгалтер, правки до пятницы",
         "folder": "Спектакли/Пурга", "size_bytes": None, "as_admin": False, "owner": True},
    12: {"ok": True, "id": 12, "type": "external", "kind": "folder", "kind_word": "папка",
         "storage": "drive", "name": "Пурга — папка в Drive",
         "open_url": "https://drive.google.com/drive/folders/1FoLdEr123456789",
         "drive_path": "Спектакли/Пурга", "description": None,
         "folder": None, "size_bytes": None, "as_admin": False, "owner": False},
}

#: 1×1 прозрачный PNG: больше для проверки «картинка нарисовалась» не нужно.
PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _webapp_file_view():
    """Ответ стенда на `/webapp/files/{id}/view`: 200, 404 или 410, как tool-api."""

    async def handler(request: Request, file_id: int):
        denied = _files_guard(request)
        if denied is not None:
            return denied
        if _role_of(request) in {"troupe", "participant"} and file_id in CLOSED_CONTENT_FILE_IDS:
            # Файл в закрытой общей папке — 403 `file_forbidden`, а не 404 (§4.4):
            # труппа о существовании файла не умалчивает, но и не получает его.
            return JSONResponse({"ok": False, "code": "file_forbidden",
                                 "detail": "Этот файл закрыт."}, status_code=403)
        VIEW_CALLS[file_id] = VIEW_CALLS.get(file_id, 0) + 1
        if file_id == 7:
            return JSONResponse({"ok": False, "error": "file_cold_missing",
                                 "detail": "Файл не найден ни в хранилище, ни в архиве."},
                                status_code=410)
        payload = VIEW_FILES.get(file_id)
        if payload is None:
            return JSONResponse({"ok": False, "error": "file_not_found",
                                 "detail": "Файл не найден."}, status_code=404)
        # Слово вида приходит с сервера (`kind_word`), а не собирается в браузере:
        # иначе карточка pdf в тесте говорила бы «файл» (docs/development/192 §4.4).
        return JSONResponse(_stand_file_row(payload))
    return handler


#: Сколько раз стенд выдавал ссылку на файл: по этому счёту видно, что экран
#: повторил запрос ровно один раз, а не зациклился (А3 §7.6).
VIEW_CALLS: dict[int, int] = {}


@app.get("/stand/view-calls/{file_id}")
def stand_view_calls(file_id: int, reset: int = 0) -> dict:
    count = VIEW_CALLS.get(file_id, 0)
    if reset:
        VIEW_CALLS[file_id] = 0
    return {"file_id": file_id, "count": count}


app.add_api_route("/webapp/files/{file_id}/view", _webapp_file_view(), methods=["GET"])


#: Журналы папки: по ним видно, что экран действительно сходил в `POST /order`,
#: а не только переставил строки на месте (А3 §6, карта t_4e6780d1).
FOLDER_ORDER_CALLS: dict[int, list[dict]] = {}


@app.post("/webapp/folder/{folder_id}/order")
async def webapp_folder_order(folder_id: int, request: Request):
    """Порядок треков: стенд запоминает тело, чтобы тест проверил новый список id."""
    denied = _files_guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    FOLDER_ORDER_CALLS.setdefault(folder_id, []).append(body)
    return JSONResponse({"ok": True, "updated": len(body.get("file_ids") or [])})


@app.get("/stand/folder-order/{folder_id}")
def stand_folder_order(folder_id: int, reset: int = 0) -> dict:
    calls = list(FOLDER_ORDER_CALLS.get(folder_id) or [])
    if reset:
        FOLDER_ORDER_CALLS[folder_id] = []
    return {"folder_id": folder_id, "count": len(calls),
            "last": calls[-1] if calls else None}


#: Журнал выдачи ссылок на скачивание: по нему видно, что экран сходил в
#: `GET /webapp/files/{id}/link`, а не только переставил разметку (Б2 §8).
LINK_CALLS: dict[int, int] = {}


def _webapp_file_link():
    """Ответ стенда на `/webapp/files/{id}/link`: 200 со ссылкой, 404 и 500.

    Адрес ссылки ведёт на страницу стенда с именем файла: по нему тест видит,
    что браузеру открыли именно этот файл, а не что попало. Файл 6 — обрыв
    связи (500), как и у `/view`, чтобы проверить баннер оболочки (Б2 §6).
    """

    async def handler(request: Request, file_id: int):
        denied = _files_guard(request)
        if denied is not None:
            return denied
        if _role_of(request) in {"troupe", "participant"} and file_id in CLOSED_CONTENT_FILE_IDS:
            return JSONResponse({"ok": False, "code": "file_forbidden",
                                 "detail": "Этот файл закрыт."}, status_code=403)
        LINK_CALLS[file_id] = LINK_CALLS.get(file_id, 0) + 1
        if file_id == 6:
            return JSONResponse({"ok": False, "code": "storage_unavailable",
                                 "detail": "Сервис файлов не ответил."},
                                status_code=500)
        payload = VIEW_FILES.get(file_id)
        if payload is None:
            return JSONResponse({"ok": False, "error": "file_not_found",
                                 "detail": "Файл не найден."}, status_code=404)
        name = payload["name"]
        return JSONResponse({"ok": True, "url": f"/stand/download/{file_id}/{quote(name)}",
                             "expires_in": 900, "name": name,
                             "size_bytes": payload["size_bytes"]})
    return handler


@app.get("/stand/link-calls/{file_id}")
def stand_link_calls(file_id: int, reset: int = 0) -> dict:
    count = LINK_CALLS.get(file_id, 0)
    if reset:
        LINK_CALLS[file_id] = 0
    return {"file_id": file_id, "count": count}


app.add_api_route("/webapp/files/{file_id}/link", _webapp_file_link(), methods=["GET"])


#: Строки поиска стенда (docs/development/192 §6.6): документ, текст, картинка, ссылка
#: файла и ссылка папки. Отдельный набор, а не список «Мои файлы»: поиск видит и общие
#: папки, и ссылки Drive, а список — только своё.
SEARCH_FILES = [
    {"id": 2, "name": "Гаммы для хора.pdf", "kind": "text", "size_bytes": 420 * 1024,
     "folder": "Документы/Ноты"},
    {"id": 4, "name": "Смета.pdf", "kind": "text", "size_bytes": 96 * 1024,
     "folder": "Спектакли/Пурга"},
    {"id": 9, "name": "заметки.md", "kind": "text", "size_bytes": 4 * 1024,
     "folder": "Спектакли/Пурга"},
    {"id": 51, "name": "Афиша.png", "kind": "image", "size_bytes": 96 * 1024,
     "folder": "Спектакль/Афиши"},
    {"id": 11, "name": "Смета на реквизит — Drive", "kind": "text", "storage": "drive",
     "drive_url": "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUv/view",
     "drive_path": "Спектакли/Пурга", "description": "Считает бухгалтер",
     "size_bytes": None},
    {"id": 12, "name": "Пурга — папка в Drive", "kind": "folder", "storage": "drive",
     "drive_url": "https://drive.google.com/drive/folders/1FoLdEr123456789",
     "drive_path": "Спектакли/Пурга", "size_bytes": None},
]

#: Журнал поисковых запросов: по нему видно, что экран папки ищет с `folder=<путь>`,
#: а не просто перерисовал те же строки (docs/development/192 §8.3).
SEARCH_CALLS: list[dict] = []


@app.get("/webapp/files/search")
def stand_files_search(request: Request, q: str = "", folder: str = "", kind: str = "",
                       storage: str = "", limit: int = 100):
    """Поиск стенда: имя, папка, слово вида и место — те же четыре фильтра, что на сервере."""
    denied = _files_guard(request)
    if denied is not None:
        return denied
    word = (q or "").strip().lower()
    place = (folder or "").strip().lower()
    kind = (kind or "").strip()
    where = (storage or "").strip()
    SEARCH_CALLS.append({"q": q or "", "folder": folder or "", "kind": kind, "storage": where})
    rows = []
    for raw in SEARCH_FILES:
        if kind and file_kind.kind_word(raw.get("kind"), raw.get("name") or "") != kind:
            continue
        if where and (raw.get("storage") or "garage") != where:
            continue
        if place:
            haystack = f"{raw.get('folder') or ''}|{raw.get('drive_path') or ''}".lower()
            if place not in haystack:
                continue
        if word and word not in (raw.get("name") or "").lower():
            continue
        rows.append(_stand_file_row(raw))
    return JSONResponse({"ok": True, "data": rows[:limit], "count": len(rows[:limit]),
                         "query": {"q": q or "", "folder": folder or "", "kind": kind,
                                   "storage": where}})


@app.get("/stand/search-calls")
def stand_search_calls(reset: int = 0) -> dict:
    calls = list(SEARCH_CALLS)
    if reset:
        SEARCH_CALLS.clear()
    return {"count": len(calls), "last": calls[-1] if calls else None}


#: Журнал добавленных ссылок: экран после успеха перерисовывает список, и без записи
#: браузерный тест не отличил бы отправку от простой смены места.
LINK_CREATED: list[dict] = []


@app.post("/webapp/files/link")
async def stand_files_link(request: Request):
    """Регистрация ссылки на стенде: адрес, имя по умолчанию, папка и описание."""
    denied = _files_guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    url = (body.get("url") or "").strip()
    if not url.startswith("https://drive.google.com/"):
        return JSONResponse({"ok": False, "error": "link_invalid",
                             "detail": "Это не ссылка Google Drive. Нужен адрес вида "
                                       "https://drive.google.com/…"},
                            status_code=400)
    # Без папки ссылка не регистрируется (V-157, docs/development/205 §5.3): 400 после
    # разбора адреса и до записи — строки `LINK_CREATED` не появляется.
    if body.get("folder_id") is None:
        return JSONResponse({"ok": False, "code": "folder_required",
                             "detail": "Ссылка на Drive должна лежать в папке: выберите "
                                       "личную или общую."}, status_code=400)
    is_folder = "/folders/" in url
    name = (body.get("name") or "").strip() or ("Папка в Drive" if is_folder else "Ссылка на Drive")
    row = {"id": 12 if is_folder else 11, "name": name,
           "kind": "folder" if is_folder else "text", "storage": "drive",
           "drive_url": url, "drive_path": body.get("drive_path"),
           "description": body.get("description"), "folder_id": body.get("folder_id"),
           "size_bytes": None}
    LINK_CREATED.append({"url": url, "body": body, "file": row})
    return JSONResponse({"ok": True, "file": row})


@app.get("/stand/link-created")
def stand_link_created(reset: int = 0) -> dict:
    rows = list(LINK_CREATED)
    if reset:
        LINK_CREATED.clear()
    return {"count": len(rows), "last": rows[-1] if rows else None}


#: Журнал правок описания: `POST /webapp/files/{id}/meta` (V-124, §6.4).
META_CALLS: list[dict] = []


def _may_edit_file(role: str, file_id: int) -> bool:
    """Правит ли роль файл: свой — владелец, чужой в общей папке — организатор (V-154).

    Админ, педагог и труппа чужой файл не правят (docs/development/205 §4.5).
    """
    if bool(OWNED_FILES.get(file_id)) or bool(VIEW_FILES.get(file_id, {}).get("owner")):
        return True
    return role == "org"


@app.post("/webapp/files/{file_id}/meta")
async def stand_files_meta(file_id: int, request: Request):
    """Правка описания и имени на стенде: 404 на чужой файл, эхо в ответе."""
    denied = _files_guard(request)
    if denied is not None:
        return denied
    if file_id not in VIEW_FILES or not _may_edit_file(_role_of(request), file_id):
        return JSONResponse({"ok": False, "error": "file_not_found",
                             "detail": "Файл не найден."}, status_code=404)
    body = await request.json()
    META_CALLS.append({"file_id": file_id, "body": body})
    row = dict(VIEW_FILES[file_id])
    if "description" in body:
        row["description"] = body["description"]
    if body.get("name"):
        row["name"] = body["name"]
    return JSONResponse({"ok": True, "file": row})


@app.get("/stand/meta-calls")
def stand_meta_calls(reset: int = 0) -> dict:
    rows = list(META_CALLS)
    if reset:
        META_CALLS.clear()
    return {"count": len(rows), "last": rows[-1] if rows else None}


#: Журнал удалений: по нему видно, что «Удалить» действительно позвало `DELETE`.
DELETED_FILES: list[int] = []


@app.delete("/webapp/files/{file_id}")
async def stand_files_delete(file_id: int, request: Request):
    """Удаление файла: свой — владелец, чужой в общей папке — организатор (V-154)."""
    denied = _files_guard(request)
    if denied is not None:
        return denied
    if file_id not in VIEW_FILES or not _may_edit_file(_role_of(request), file_id):
        return JSONResponse({"ok": False, "error": "file_not_found",
                             "detail": "Файл не найден."}, status_code=404)
    DELETED_FILES.append(file_id)
    return JSONResponse({"ok": True, "id": file_id, "deleted": 1})


@app.get("/stand/deleted-files")
def stand_deleted_files(reset: int = 0) -> dict:
    rows = list(DELETED_FILES)
    if reset:
        DELETED_FILES.clear()
    return {"count": len(rows), "ids": rows}


@app.get("/stand/image.png")
def stand_image() -> Response:
    return Response(PIXEL_PNG, media_type="image/png")


#: Минимальный PDF: ссылка «Открыть в браузере» у документа должна вести на живой
#: файл, а не на 404 стенда (карта t_4e6780d1). Содержимое тестами не читается.
SAMPLE_PDF = (b"%PDF-1.4\n"
              b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
              b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
              b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
              b"trailer<</Root 1 0 R>>\n%%EOF\n")


@app.get("/stand/sample.pdf")
def stand_sample_pdf() -> Response:
    return Response(SAMPLE_PDF, media_type="application/pdf")


#: Тишина 0.05 с, 8 кГц, 8 бит: настоящий WAV, чтобы `<audio>` на стенде не получал
#: `MEDIA_ERR_SRC_NOT_SUPPORTED` от `about:blank`. На Linux-WebKit такой отказ
#: срабатывает сразу, экран делает свой единственный повтор и убирает сцену вместе
#: с плеером — тест «плеер на экране» падал по таймауту (CI `webapp-webkit`, 09.11.2026).
TONE_WAV = (b"RIFF" + struct.pack("<I", 36 + 400) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 8000, 1, 8)
            + b"data" + struct.pack("<I", 400) + bytes(400))


@app.get("/stand/tone.wav")
def stand_tone() -> Response:
    return Response(TONE_WAV, media_type="audio/wav")


@app.get("/stand/expired.png")
def stand_expired() -> Response:
    """Подпись истекла: хранилище отвечает 403 — картинка не рисуется."""
    return JSONResponse({"detail": "Request has expired"}, status_code=403)


# Действия экрана «Файлы» (Ш-08): папки, доступ, теги. Стенд отвечает так же, как
# tool-api, иначе страница показывала бы «ошибка» там, где на проде всё работает.
def _data_folder(payload: dict):
    """Ответ стенда для маршрута с номером папки в пути."""

    async def handler(request: Request, folder_id: int):
        denied = _guard(request)
        return denied if denied is not None else JSONResponse(payload)
    return handler


def _data_file(payload: dict):
    """Ответ стенда для маршрута с номером файла в пути."""

    async def handler(request: Request, file_id: int):
        denied = _guard(request)
        return denied if denied is not None else JSONResponse(payload)
    return handler


def _data_tag(payload: dict):
    """Ответ стенда для маршрута с номером тега в пути."""

    async def handler(request: Request, tag_id: int):
        denied = _guard(request)
        return denied if denied is not None else JSONResponse(payload)
    return handler


#: Папки стенда по типу: `scope=shared` — студийные, `scope=personal` — свои (E4).
#: Экран спрашивает оба списка и складывает их в один выбор «Куда» (§8.1); стенд,
#: отдающий один и тот же набор на оба запроса, не отличил бы общую папку от личной.
SHARED_FOLDERS = [
    # `project_id` стоит только у узла спектакля (`db/init/054`): по нему экран и API
    # отличают папку спектакля от контейнера «Спектакли» и от чужих корней.
    {"id": 1, "parent_id": None, "name": "Спектакли", "path": "Спектакли", "depth": 1,
     "project_id": None},
    {"id": 2, "parent_id": 1, "name": "Бунин", "path": "Спектакли/Бунин", "depth": 2,
     "project_id": 100},
    {"id": 3, "parent_id": 2, "name": "заметки", "path": "Спектакли/Бунин/заметки", "depth": 3,
     "project_id": None},
    {"id": 4, "parent_id": 2, "name": "музыка", "path": "Спектакли/Бунин/музыка", "depth": 3,
     "project_id": None},
    {"id": 5, "parent_id": None, "name": "Архив 2024", "path": "Архив 2024", "depth": 1,
     "project_id": None},
    {"id": 6, "parent_id": 999, "name": "старое", "path": "Архив 2024/старое", "depth": 2,
     "project_id": None},
]
PERSONAL_FOLDERS = [
    {"id": 21, "parent_id": None, "name": "Мои заметки", "path": "Мои заметки", "depth": 1},
    {"id": 22, "parent_id": 21, "name": "Черновики", "path": "Мои заметки/Черновики", "depth": 2},
]

#: Что видит труппа в общих папках (V-152, docs/development/205 §4.2): контейнер
#: «Спектакли» и поддерево папки спектакля. «Архив 2024» и его сирота — не спектакли.
TROUPE_VISIBLE_FOLDER_IDS = {1, 2, 3, 4}

#: Куда мастеру можно класть (V-153, §4.3): только подпапки внутри папки спектакля.
#: Сам узел спектакля и «Спектакли» — не место записи, это проверяет отдельный тест.
SHOW_SUBFOLDER_IDS = {3, 4}


def _folder_flags(role: str, folder: dict) -> dict:
    """`can_write` и `can_manage` строки дерева — по роли стенда (docs 205 §4.3, §5.1).

    Пустая роль — администратор по умолчанию (запросы стенда без заголовка). Полный
    доступ у admin и org; мастер пишет только внутрь папки спектакля и структурой не
    управляет; труппа не пишет в общие папки вовсе.
    """
    full = role in {"", "admin", "org"}
    can_write = full
    can_manage = full
    if role == "master":
        can_write = int(folder.get("id") or 0) in SHOW_SUBFOLDER_IDS
    return {"can_write": can_write, "can_manage": can_manage}


@app.get("/webapp/folders")
def stand_folders(request: Request, scope: str = "shared"):
    """Дерево папок стенда: тип выбирает набор, роль — строки и флаги (docs 205 §7 п. 5)."""
    denied = _files_guard(request)
    if denied is not None:
        return denied
    role = _role_of(request)
    if scope == "personal":
        rows = [dict(row, can_write=True, can_manage=True) for row in PERSONAL_FOLDERS]
    else:
        rows = []
        for row in SHARED_FOLDERS:
            if role in {"troupe", "participant"} and int(row["id"]) not in TROUPE_VISIBLE_FOLDER_IDS:
                continue
            rows.append(dict(row, **_folder_flags(role, row)))
    return JSONResponse({"ok": True, "count": len(rows), "data": rows})


app.add_api_route("/webapp/folders", _data({
    "ok": True, "id": 13, "parent_id": None, "name": "Реквизит",
    "path": "Реквизит", "depth": 1,
}), methods=["POST"])

app.add_api_route("/webapp/folders/{folder_id}/rename", _data_folder({
    "ok": True, "id": 13, "name": "Реквизит и костюм", "path": "Реквизит и костюм",
    "renamed": 0,
}), methods=["POST"])

app.add_api_route("/webapp/folders/{folder_id}/delete", _data_folder({
    "ok": True, "id": 13, "folders_closed": 1, "files_detached": 0,
}), methods=["POST"])

# `DELETE /webapp/files/{id}` объявлен выше своим обработчиком (`stand_files_delete`):
# удаление зависит от роли — 404 на чужой файл, 200 на чужой для организатора (V-154).

app.add_api_route("/webapp/files/{file_id}/access", _data_file({
    "ok": True, "grant_id": 1, "owner_id": 2, "ttl_hours": 24,
    "expires_at": "2026-11-05T12:00:00+04:00",
}), methods=["POST"])

app.add_api_route("/webapp/files/{file_id}/access/revoke", _data_file({
    "ok": True, "file_id": 1, "revoked": 1,
}), methods=["POST"])

app.add_api_route("/webapp/files/{file_id}/access", _data_file({
    "ok": True,
    "count": 1,
    "data": [{"admin_id": 1, "admin_name": "Иванов Виктор", "reason": "сверка сметы",
              "expires_at": "2026-11-05T12:00:00+04:00", "created_at": "2026-11-04T12:00:00+04:00",
              "notified_at": "2026-11-04T12:00:00+04:00"}],
}), methods=["GET"])

app.add_api_route("/webapp/tags/pending", _data({
    "ok": True,
    "count": 1,
    "data": [{"id": 5, "slug": "rekvizit", "title": "Реквизит", "kind": "topic",
              "status": "draft", "uses": 2}],
}), methods=["GET"])

app.add_api_route("/webapp/tags/{tag_id}/approve", _data_tag({
    "ok": True, "id": 5, "title": "Реквизит", "status": "approved",
}), methods=["POST"])

app.add_api_route("/webapp/admin/services", _data({
    "ok": True, "overall": "warn",
    "checked_label": "Проверено 31 октября, 09:40 · это ответ этого сервера",
    "note": "",
    "rows": [
        {"key": "api", "title": "Мини-приложение",
         "meta": "ответ за 12 мс · сборка 1efffaa · работает 4д 3ч", "status": "ok"},
        {"key": "db", "title": "База данных",
         "meta": "Postgres · 17 активных, 96 операций за месяц", "status": "ok"},
        {"key": "bot", "title": "Бот", "meta": "последнее сообщение 40 мин назад",
         "status": "ok"},
        {"key": "llm", "title": "Разбор текста", "meta": "последний разбор моделью 3 ч назад",
         "status": "ok"},
        {"key": "calendar", "title": "Календарь",
         "meta": "последняя запись события вчера", "status": "warn"},
        {"key": "sheets", "title": "Таблица бюджета",
         "meta": "1 строк не записано — откройте «Сверку листов»", "status": "warn"},
    ],
}), methods=["GET"])


@app.get("/__health")
def health() -> dict:
    return {"ok": True, "pages": sorted(PAGE_ROUTES)}


# --- E6-2: проекты ------------------------------------------------------------
# Стенд отвечает теми же ключами, что `api/projects.py` (docs/development/196 §4):
# страница списка читает `plan`/`fact`/`nearest`, карточка — блоки `money`, `events`,
# `people` и `rights`. Читают список и карточку admin и org (`budget.read`, V-127),
# остальным стенд отвечает 403 той же фразой, что `core._webapp_require`, — иначе
# экран `master` в тесте выглядел бы рабочим там, где на проде он закрыт.

PROJECTS_DENIED_TEXT = "Проекты видят администратор и организатор"

#: Список: активные и архивный проект, у второго плана и факта нет (`null`, не ноль).
PROJECTS = [
    {"id": 1, "name": "Спектакль «Чайка»", "kind": "show", "kind_title": "Спектакль",
     "status": "active", "status_title": "активен",
     "starts_on": "2026-11-14", "ends_on": None, "plan": 120000.0, "fact": 86400.0,
     "nearest": {"date": "2026-11-14", "weekday": "сб", "time_from": "19:00",
                 "time_to": "21:30", "kind": "rehearsal", "kind_title": "Репетиция"}},
    {"id": 2, "name": "Аренда зала «Практика»", "kind": "rental", "kind_title": "Арендатор",
     "status": "active", "status_title": "активен",
     "starts_on": None, "ends_on": None, "plan": None, "fact": None, "nearest": None},
    {"id": 3, "name": "Мёртвые души", "kind": "show", "kind_title": "Спектакль",
     "status": "archive", "status_title": "в архиве",
     "starts_on": "2026-03-01", "ends_on": "2026-04-01", "plan": 90000.0, "fact": 90000.0,
     "nearest": None},
]

#: Карточка 1 — все блоки заполнены; карточка 2 — пустой проект (все четыре фразы
#: «пусто»: «Событий пока нет», «План не задан», «Операций нет», «Состав не заполнен»).
PROJECT_CARDS = {
    1: {
        "project": {"id": 1, "name": "Спектакль «Чайка»", "kind": "show",
                    "kind_title": "Спектакль", "status": "active", "status_title": "активен",
                    "starts_on": "2026-11-14", "ends_on": None, "description": None,
                    "counterparty": None, "lead": {"id": 5, "name": "Саша Орлова"}},
        "money": {"plan": 120000.0, "fact": 86400.0, "rest": 33600.0,
                  "expenses": 86400.0, "income": 0.0,
                  "has_plan": True, "has_ops": True, "unlinked_income": None},
        "events": {"total": 2, "items": [
            {"id": 101, "date": "2026-11-14", "weekday": "сб", "time_from": "19:00",
             "time_to": "21:30", "kind": "show", "kind_title": "Спектакль",
             "location": "Зал на Обороны", "revenue_amount": 32000.0},
            {"id": 102, "date": "2026-11-21", "weekday": "сб", "time_from": "19:00",
             "time_to": "21:30", "kind": "show", "kind_title": "Спектакль",
             "location": "Зал на Обороны", "revenue_amount": None},
        ]},
        "people": {"roles": [
            {"alias": "Наташа", "participant_id": 7, "name": "Саша Орлова"},
            {"alias": "Сэм", "participant_id": 8, "name": "Витя Новиков"},
        ], "roles_count": 2, "participants_count": 6},
    },
    2: {
        "project": {"id": 2, "name": "Аренда зала «Практика»", "kind": "rental",
                    "kind_title": "Арендатор", "status": "active", "status_title": "активен",
                    "starts_on": None, "ends_on": None, "description": None,
                    "counterparty": "Практика", "lead": None},
        "money": {"plan": None, "fact": None, "rest": None, "expenses": 0.0, "income": 0.0,
                  "has_plan": False, "has_ops": False, "unlinked_income": None},
        "events": {"total": 0, "items": []},
        "people": {"roles": [], "roles_count": 0, "participants_count": 0},
    },
}


def _projects_guard(request: Request):
    """401 без токена, 403 без `budget.read` — как `api/projects.py:_reader`."""
    denied = _guard(request)
    if denied is not None:
        return denied
    caps = _caps_of(request)
    if "*" not in caps and "budget.read" not in caps:
        return JSONResponse({"detail": PROJECTS_DENIED_TEXT, "code": "no_access"},
                            status_code=403)
    return None


@app.get("/webapp/projects/data")
def projects_data(request: Request, kind: str = "all", status: str = "active",
                  q: str | None = None) -> JSONResponse:
    denied = _projects_guard(request)
    if denied is not None:
        return denied
    text = (q or "").strip().lower()
    items = []
    for item in PROJECTS:
        if kind != "all" and item["kind"] != kind:
            continue
        if status == "active" and item["status"] not in ("planned", "active"):
            continue
        if status == "archive" and item["status"] != "archive":
            continue
        if text and text not in item["name"].lower():
            continue
        items.append(item)
    return JSONResponse({"ok": True, "count": len(items), "items": items})


@app.get("/webapp/project/data")
def project_card_data(request: Request, id: int | None = None) -> JSONResponse:
    denied = _projects_guard(request)
    if denied is not None:
        return denied
    if id is None:
        return JSONResponse({"detail": "id_required", "code": "id_required"}, status_code=400)
    card = PROJECT_CARDS.get(id)
    if card is None:
        return JSONResponse({"detail": "Проект не найден — возможно, удалён",
                             "code": "project_not_found"}, status_code=404)
    caps = set(_caps_of(request))
    can_write = "budget.write" in caps or "*" in caps
    payload: dict = dict(card)
    payload["ok"] = True
    payload["rights"] = {"can_edit": can_write, "can_plan": can_write,
                         "can_create_event": "schedule.write" in caps or "*" in caps,
                         "can_create_rental_event": "*" in caps
                         or {"schedule.write", "calendar.write"} <= caps}
    return JSONResponse(payload)


# --- E8: опросы ---------------------------------------------------------------
# Стенд отвечает теми же формами, что `api/polls.py` (docs/development/162 §14.2).
# Право `poll.manage` на стенде есть у администратора и организатора (V-088, 066):
# заголовок с остальными ролями получает 403, как `core._webapp_require` на проде.

NO_POLL_MANAGE_ROLES = {"participant", "master", "troupe"}

POLL_KIND_LABELS = {"single": "один из списка", "multi": "несколько", "yesno": "да/нет",
                    "number": "число", "text": "текст"}

#: Тема черновика `poll_id=8` — та же, что в строке списка (166 §5.3): экран и список
#: говорят об одном опросе одно и то же.
POLL_DRAFT_TITLE = "Что улучшить в расписании"

#: Тема копии, которую стенд отдаёт на `POST /webapp/polls/copy` и по `poll_id=9`.
POLL_COPY_TITLE = "Анкета организаторам — копия"

#: Копия, которую вернул стенд: её id и адрес конструктора с меткой «пришли из копии».
POLL_COPY_ID = 9


def _lacks_poll_manage(request: Request) -> bool:
    return (request.headers.get(ROLE_HEADER) or "").strip().lower() in NO_POLL_MANAGE_ROLES


def _polls_denied(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    if _lacks_poll_manage(request):
        return JSONResponse({"detail": "Опросы ведут администратор и организатор: право "
                                       "poll.manage есть у них."}, status_code=403)
    return None


def _poll_questions(count: int = 11) -> list[dict]:
    """11 вопросов анкеты 161: пять типов, у двух — варианты."""
    texts = [
        "Какие файлы вы открываете утром?",
        "Как вы выбираете окно для репетиции?",
        "Что из перечисленного решает, а что подтверждает?",
        "Сколько часов в неделю уходит на согласование?",
        "Что улучшить в расписании?",
        "Кто ведёт переписку со зрителями?",
        "Как часто проверяете сообщения?",
        "Что мешает больше всего?",
        "Какие отчёты нужны?",
        "Что можно автоматизировать?",
        "Что оставить как есть?",
    ]
    kinds = ["single", "multi", "yesno", "number", "text",
             "single", "single", "multi", "yesno", "text", "text"]
    questions = []
    for index in range(min(count, len(texts))):
        kind = kinds[index]
        options = []
        if kind in ("single", "multi"):
            options = [{"position": number, "code": f"a{number}", "label": label}
                       for number, label in enumerate(
                           ("Расписание студийской таблицы", "Календарь", "Звонки",
                            "Сообщения"), start=1)]
        questions.append({"id": 100 + index, "position": index + 1, "text": texts[index],
                          "kind": kind, "required": index not in (4, 10),
                          "free_text": kind in ("single", "multi") and index == 1,
                          "max_choices": None, "options": options})
    return questions


def _poll_people(count: int = 20) -> list[dict]:
    names = ["Мария Орлова", "Пётр Соколов", "Анна Ким", "Илья Дрозд", "Вера Панова",
             "Лев Крылов", "Нина Рощина", "Олег Зайцев", "Дарья Волк", "Сергей Гром",
             "Полина Лиса", "Матвей Нос", "Кира Свет", "Тимур Кот", "Ева Луна",
             "Роман Ветер", "Ася Дождь", "Гриша Снег", "Зоя Лес", "Юра Поле"]
    return [{"id": 200 + index, "display_name": names[index % len(names)],
             "roles": ["org"] if index < 3 else ["troupe"],
             "has_chat": index != 5, "checked": False} for index in range(count)]


@app.get("/webapp/polls/list")
def polls_list_stand(request: Request):
    denied = _polls_denied(request)
    if denied is not None:
        return denied
    return JSONResponse({"ok": True, "polls": [
        {"id": 7, "title": "Анкета организаторам", "status": "running",
         "questions": 11, "invited": 14, "answered": 6, "created_at": "2026-11-15T09:00:00"},
        {"id": 8, "title": "Что улучшить в расписании", "status": "draft",
         "questions": 3, "invited": 0, "answered": 0, "created_at": "2026-11-14T09:00:00"},
        {"id": 9, "title": "Анкета после фестиваля", "status": "closed",
         "questions": 5, "invited": 12, "answered": 12, "created_at": "2026-10-02T09:00:00"},
    ]})


@app.get("/webapp/polls/edit/data")
def polls_edit_stand(request: Request, poll_id: int = 7):
    denied = _polls_denied(request)
    if denied is not None:
        return denied
    # Один опрос — одна правда: конструктор говорит о строке списка то же, что список
    # (166 §5.3). `poll_id=8` — черновик на три вопроса, `poll_id=9` — копия, которую
    # вернул стенд на `POST /webapp/polls/copy`.
    if poll_id == 8:
        title, questions = POLL_DRAFT_TITLE, _poll_questions(3)
    elif poll_id == 9:
        title, questions = POLL_COPY_TITLE, _poll_questions()
    else:
        title, questions = "Анкета организаторам", _poll_questions()
    return JSONResponse({
        "ok": True,
        "poll": {"id": poll_id, "title": title,
                 "intro": "Общий блок организаторам", "status": "draft",
                 "anonymous": False, "closes_at": None},
        "questions": questions,
        "can_edit": True,
    })


@app.get("/webapp/polls/audience/data")
def polls_audience_stand(request: Request, poll_id: int = 7):
    denied = _polls_denied(request)
    if denied is not None:
        return denied
    people = _poll_people()
    return JSONResponse({
        "ok": True,
        "poll": {"id": poll_id, "title": "Анкета организаторам", "status": "draft"},
        "rules": [{"kind": "role", "role": "org", "project_id": None},
                  {"kind": "role", "role": "troupe", "project_id": None}],
        "include": [], "exclude": [], "viewers": {"people": [], "roles": ["admin"]},
        "people": people,
        "projects": [{"id": 10 + index, "name": f"Спектакль {index + 1}"} for index in range(5)],
        "will_send": sum(1 for person in people if person["has_chat"]),
        "without_telegram": sum(1 for person in people if not person["has_chat"]),
        "total": len(people), "frozen": False,
    })


@app.post("/webapp/polls/audience")
async def polls_audience_save_stand(request: Request):
    denied = _polls_denied(request)
    if denied is not None:
        return denied
    await request.json()
    people = _poll_people()
    return JSONResponse({"ok": True, "will_send": 19, "without_telegram": 1,
                         "total": len(people)})


@app.post("/webapp/polls/save")
async def polls_save_stand(request: Request):
    denied = _polls_denied(request)
    if denied is not None:
        return denied
    body = await request.json()
    return JSONResponse({"ok": True, "poll_id": body.get("poll_id") or 7,
                         "status": "draft"})


@app.post("/webapp/polls/copy")
async def polls_copy_stand(request: Request):
    """Копия опроса: та же форма, что у `POST /webapp/polls/copy` (166 §5.3).

    Заголовок `X-SVOI-POLLS-COPY` включает отказы, которые иначе не нарисовать:
    `draft` — 409 с задержкой 300 мс (кнопка обязана быть `disabled`, пока ответа
    нет), `no_questions` — 400.
    """
    denied = _polls_denied(request)
    if denied is not None:
        return denied
    await request.json()
    mode = (request.headers.get("x-svoi-polls-copy") or "").strip().lower()
    if mode == "draft":
        await asyncio.sleep(0.3)
        return _polls_fail("Черновик не копируют: откройте его в конструкторе.",
                           "poll_draft", 409)
    if mode == "no_questions":
        return _polls_fail("В опросе нет вопросов: копировать нечего.",
                           "no_questions", 400)
    return JSONResponse({
        "ok": True, "poll_id": POLL_COPY_ID, "title": POLL_COPY_TITLE,
        "status": "draft",
        "url": f"/webapp/polls/edit?poll_id={POLL_COPY_ID}&note=copy"})


@app.post("/webapp/polls/start")
async def polls_start_stand(request: Request):
    denied = _polls_denied(request)
    if denied is not None:
        return denied
    return JSONResponse({"ok": True, "invited": 19, "skipped_no_chat": 1,
                         "status": "running"})


@app.post("/webapp/polls/close")
async def polls_close_stand(request: Request):
    denied = _polls_denied(request)
    if denied is not None:
        return denied
    return JSONResponse({"ok": True, "status": "closed",
                         "closed_at": "2026-11-15T18:00:00"})


def _poll_summary(question: dict) -> dict:
    kind = question["kind"]
    if kind in ("single", "multi", "yesno"):
        options = (question["options"] or
                   [{"code": "y", "label": "Да"}, {"code": "n", "label": "Нет"}])
        summary = {"counts": [{"code": option["code"], "label": option["label"],
                               "n": max(0, 6 - index)} for index, option in
                              enumerate(options)],
                   "answered": 6, "skipped": 1}
        if kind == "multi":
            summary["sum"] = 11
            summary["sum_gt_answered"] = True
        return summary
    if kind == "number":
        return {"min": 2, "avg": 3.5, "max": 6, "answered": 6, "skipped": 0,
                "values": [{"participant_id": 200, "display_name": "Мария Орлова",
                            "value": 4}]}
    return {"answered": 3, "skipped": 0, "answers": [
        {"participant_id": 200, "display_name": "Мария Орлова",
         "text": "Расписание в таблице и календарь", "answered_at": "2026-11-15T10:00:00"},
        {"participant_id": 201, "display_name": "Пётр Соколов",
         "text": "Звонки", "answered_at": "2026-11-15T10:10:00"},
    ]}


@app.get("/webapp/polls/results/data")
def polls_results_stand(request: Request, poll_id: int = 7):
    denied = _polls_denied(request)
    if denied is not None:
        return denied
    # `poll_id=10` — закрытый опрос: на нём проверяется сводка без «Закрыть опрос»,
    # но с «Копировать» (166 §5.3, AC-33).
    closed = poll_id == 10
    questions = [{"id": question["id"], "position": question["position"],
                  "text": question["text"], "kind": question["kind"],
                  "required": question["required"], "free_text": question["free_text"],
                  "options": question["options"],
                  "summary": _poll_summary(question)} for question in _poll_questions()]
    return JSONResponse({
        "ok": True,
        "poll": {"id": poll_id, "title": "Анкета организаторам",
                 "status": "closed" if closed else "running",
                 "anonymous": False, "closes_at": None,
                 "closed_at": "2026-11-15T18:00:00" if closed else None},
        "answered": 6, "invited": 14, "questions": questions,
        "not_answered": [{"participant_id": 205, "display_name": "Лев Крылов",
                          "position": 7}],
    })


@app.get("/webapp/polls/export")
def polls_export_stand(request: Request, poll_id: int = 7, format: str = "csv",
                       token: str = ""):
    # Скачивание идёт из браузера телефона: заголовка нет, предмет — подпись в адресе.
    if not token:
        denied = _polls_denied(request)
        if denied is not None:
            return denied
    if format == "md":
        return PlainTextResponse("# Анкета организаторам\n", media_type="text/markdown")
    return PlainTextResponse("\ufeffвопрос;тип;человек;ответ;когда\n", media_type="text/csv")


@app.get("/webapp/polls/export/link")
def polls_export_link_stand(request: Request, poll_id: int = 7, format: str = "csv"):
    """Короткая ссылка на файл (обращение №44): страница не ходит по голому `href`."""
    denied = _polls_denied(request)
    if denied is not None:
        return denied
    return JSONResponse({
        "ok": True, "expires_in": 900,
        "url": f"/webapp/polls/export?poll_id={poll_id}&format={format}&token=stand"})


# --- E8-D4: «Мои опросы» и прохождение (docs/development/164 §12.3) -------------
# Формы ответа сняты с настоящих `_step`/`_advance` (`api/polls.py`), а не придуманы:
# экран рисует ровно то, что получит на проде. Права `poll.manage` здесь нет —
# адресат видит свои прохождения без него.

POLL_MINE = {
    "open": [
        {"run_id": 12, "poll_id": 1, "title": "Что по опросам?", "status": "invited",
         "position": 1, "total": 3, "meta": "3 вопроса · не начат",
         "url": "/webapp/polls/answer?run_id=12"},
        {"run_id": 13, "poll_id": 1, "title": "Анкета организаторам", "status": "in_progress",
         "position": 3, "total": 11, "meta": "вопрос 3 из 11 · продолжить",
         "url": "/webapp/polls/answer?run_id=13"},
    ],
    "done": [
        {"run_id": 9, "poll_id": 3, "title": "Анкета организаторам", "position": 11,
         "total": 11, "meta": "пройден 14 ноября · 11 из 11"},
    ],
    "closed": [
        {"run_id": 7, "poll_id": 2, "title": "Опрос про зал",
         "meta": "опрос закрыт 12 ноября"},
    ],
}

#: Прохождение стенда: 11 вопросов `_poll_questions()` — все пять типов, у 5-го и
#: 11-го `required = false`, у 2-го есть свободный ответ.
POLL_STATE: dict = {}


def _polls_reset() -> None:
    POLL_STATE.clear()
    POLL_STATE.update({"position": 1, "chosen": {}, "texts": {}, "numbers": {},
                       "done": False, "closed": False})


_polls_reset()


def _stand_step(position: int | None = None) -> dict:
    """Шаг прохождения в форме `_step`: экран вопроса не вычисляет ничего своего."""
    questions = _poll_questions()
    total = len(questions)
    pos = max(1, min(int(position if position is not None else POLL_STATE["position"]), total))
    question = questions[pos - 1]
    return {"run_id": 12, "position": pos, "total": total,
            "title": "Анкета организаторам", "intro": "",
            "kind": question["kind"], "text": question["text"],
            "required": question["required"], "free_text": question["free_text"],
            "max_choices": question["max_choices"], "options": question["options"],
            "chosen": list(POLL_STATE["chosen"].get(question["id"], [])),
            "chosen_text": POLL_STATE["texts"].get(question["id"]),
            "number_value": POLL_STATE["numbers"].get(question["id"]),
            "closed": POLL_STATE["closed"], "closes_at": None, "closed_at": None,
            "done": POLL_STATE["done"]}


def _stand_advance() -> dict:
    total = len(_poll_questions())
    if POLL_STATE["position"] >= total:
        POLL_STATE["done"] = True
        return {"ok": True, "closed": False, "done": True, "step": _stand_step(total)}
    POLL_STATE["position"] += 1
    return {"ok": True, "closed": False, "done": False, "step": _stand_step()}


def _polls_fail(text: str, code: str, status_code: int) -> JSONResponse:
    return JSONResponse({"detail": text, "code": code}, status_code=status_code)


@app.get("/webapp/polls/mine/data")
def polls_mine_stand(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    # Пусто — «Опросов пока нет»: заголовок `X-SVOI-Polls: none`.
    if (request.headers.get("x-svoi-polls") or "").strip().lower() == "none":
        return JSONResponse({"ok": True, "open": [], "done": [], "closed": []})
    return JSONResponse({"ok": True, **POLL_MINE})


@app.get("/webapp/polls/step")
def polls_step_stand(request: Request, run_id: int = 12, position: int | None = None):
    denied = _guard(request)
    if denied is not None:
        return denied
    if run_id == 999:
        return _polls_fail("Прохождение не найдено.", "run_not_found", 404)
    return JSONResponse({"ok": True, "step": _stand_step(position)})


@app.post("/webapp/polls/answer")
async def polls_answer_stand(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    body = await request.json()
    if body.get("run_id") == 999:
        return _polls_fail("Прохождение не найдено.", "run_not_found", 404)
    step = _stand_step(body.get("position"))
    if POLL_STATE["closed"]:
        return JSONResponse({"ok": True, "closed": True, "done": False, "step": step})
    if POLL_STATE["done"]:
        return JSONResponse({"ok": True, "closed": False, "done": True, "step": step})
    question = _poll_questions()[step["position"] - 1]
    qid = question["id"]
    action = (body.get("action") or "").strip()
    if action == "o":
        code = body.get("code") or (body.get("codes") or [""])[0]
        if question["kind"] == "multi":
            merged = list(POLL_STATE["chosen"].get(qid, []))
            if code in merged:
                merged.remove(code)
            else:
                merged.append(code)
            POLL_STATE["chosen"][qid] = merged
            return JSONResponse({"ok": True, "closed": False, "done": False,
                                 "step": _stand_step(step["position"])})
        POLL_STATE["chosen"][qid] = [code]
        return JSONResponse(_stand_advance())
    if action in ("y", "x"):
        POLL_STATE["chosen"][qid] = ["y" if action == "y" else "n"]
        return JSONResponse(_stand_advance())
    if action == "s":
        if question["required"]:
            return _polls_fail("Этот вопрос обязательный: его нельзя пропустить.",
                               "required_question", 409)
        POLL_STATE["chosen"][qid] = []
        return JSONResponse(_stand_advance())
    if action == "b":
        POLL_STATE["position"] = max(1, step["position"] - 1)
        return JSONResponse({"ok": True, "closed": False, "done": False,
                             "step": _stand_step()})
    if action == "n":
        if not POLL_STATE["chosen"].get(qid):
            return _polls_fail("Сначала выберите варианты.", "no_choice", 409)
        return JSONResponse(_stand_advance())
    if action == "text":
        text = (body.get("text") or "").strip()
        if not text:
            return _polls_fail("Пустой ответ.", "empty_text", 400)
        if question["kind"] == "number":
            try:
                POLL_STATE["numbers"][qid] = float(text.replace(",", "."))
            except ValueError:
                return JSONResponse({"ok": True, "closed": False, "done": False,
                                     "retry": True, "message": "Не понял число. Например: 4",
                                     "step": _stand_step(step["position"])})
            return JSONResponse(_stand_advance())
        POLL_STATE["texts"][qid] = text
        return JSONResponse(_stand_advance())
    return _polls_fail("Неизвестное действие.", "bad_action", 400)


@app.post("/__polls/reset")
def polls_reset_stand():
    """Сброс прохождения стенда: один стенд на сессию, тесты идут по очереди."""
    _polls_reset()
    return {"ok": True}


def dump_state() -> str:
    """Отладочный снимок стенда — используется в отчётах тестов."""
    return json.dumps({"pages": sorted(PAGE_ROUTES), "token": VALID_TOKEN}, ensure_ascii=False)


# --- E5: карточка события, сверка календаря, типы и цвета (190 §3–§6) ---------

#: Роли без права `calendar.write` (миграция 008: право есть у admin и org).
NO_CALENDAR_WRITE_ROLES = {"participant", "troupe", "master"}

#: Роли без `schedule.read.all`: участник календарь не читает (стенд отвечает 403,
#: как tool-api), поэтому экран сверки показывает фразу, а не кнопку.
NO_SCHEDULE_READ_ROLES = {"participant"}

EVENT_TYPES = [
    {"code": "rental", "letter": "А", "title": "Аренда", "color_id": 10,
     "sort_order": 10, "is_active": True},
    {"code": "show", "letter": "С", "title": "Спектакль", "color_id": 11,
     "sort_order": 20, "is_active": True},
    {"code": "rehearsal", "letter": "Р", "title": "Репетиция", "color_id": 9,
     "sort_order": 30, "is_active": True},
    {"code": "training", "letter": "Т", "title": "Тренинг", "color_id": 5,
     "sort_order": 40, "is_active": True},
    {"code": "project", "letter": "П", "title": "Проект", "color_id": None,
     "sort_order": 50, "is_active": False},
    {"code": "meeting", "letter": None, "title": "Встреча", "color_id": 8,
     "sort_order": 90, "is_active": False},
    {"code": "other", "letter": None, "title": "Другое", "color_id": 8,
     "sort_order": 91, "is_active": False},
]

EVENT_PALETTE = [
    {"color_id": 1, "name": "Лаванда"}, {"color_id": 2, "name": "Шалфей"},
    {"color_id": 3, "name": "Виноград"}, {"color_id": 4, "name": "Фламинго"},
    {"color_id": 5, "name": "Банан"}, {"color_id": 6, "name": "Мандарин"},
    {"color_id": 7, "name": "Павлин"}, {"color_id": 8, "name": "Графит"},
    {"color_id": 9, "name": "Голубика"}, {"color_id": 10, "name": "Базилик"},
    {"color_id": 11, "name": "Помидор"},
]


def _event_card(calendar: str, event_id: str) -> dict:
    """Ответ карточки на стенде: сценарий выбирается id события.

    `human-1` — людское событие без метки и пустых подписей, `bot-1` — событие бота
    создателя, `foreign-1` — чужое, `gone-1` — метка без строки, `cancelled-1` —
    отменённое, `allday-1` — на весь день (времени нет).
    """
    base = {"calendar": calendar, "event_id": event_id, "plan_id": None,
            "letter": None, "kind": None, "kind_title": "Без типа",
            "title": "Запись в Google", "title_raw": "Запись в Google",
            "color_id": None, "start": "2026-11-24T19:00:00+04:00",
            "end": "2026-11-24T21:30:00+04:00", "all_day": False,
            "date": "2026-11-24", "weekday": "вторник",
            "time_from": "19:00", "time_to": "21:30",
            "location": None, "creator": None, "description": None,
            "state": "draft" if calendar == "draft" else "live",
            "editable": False, "not_editable_reason": "human_event"}
    if event_id == "bot-1":
        base.update({"plan_id": 412, "letter": "С", "kind": "show",
                     "kind_title": "Спектакль", "title": "Жизнь насекомых",
                     "title_raw": "[С] Жизнь насекомых", "color_id": 11,
                     "location": "Сцена", "creator": {"id": 7, "name": "Мария"},
                     "description": "Сбор за час до начала",
                     "editable": True, "not_editable_reason": None})
    elif event_id == "foreign-1":
        base.update({"plan_id": 413, "letter": "Р", "kind": "rehearsal",
                     "kind_title": "Репетиция", "title": "Чёрная пурга",
                     "title_raw": "[Р] Чёрная пурга", "color_id": 9,
                     "creator": {"id": 9, "name": "Пётр"},
                     "not_editable_reason": "not_your_event"})
    elif event_id == "gone-1":
        base.update({"plan_id": 99, "letter": "С", "kind": "show",
                     "kind_title": "Спектакль", "not_editable_reason": "plan_missing"})
    elif event_id == "cancelled-1":
        base.update({"plan_id": 414, "state": "cancelled",
                     "not_editable_reason": "cancelled"})
    elif event_id == "allday-1":
        base.update({"all_day": True, "time_from": None, "time_to": None,
                     "start": "2026-11-25T00:00:00+04:00",
                     "end": "2026-11-26T00:00:00+04:00", "date": "2026-11-25"})
    if calendar == "read":
        base["editable"] = False
        base["not_editable_reason"] = (None if event_id == "cancelled-1"
                                       else "live_calendar")
    return base


@app.get("/webapp/events/card")
def webapp_event_card_stand(request: Request, calendar: str = "read",
                            event_id: str = ""):
    denied = _guard(request)
    if denied is not None:
        return denied
    if (request.headers.get(ROLE_HEADER) or "").strip().lower() == "participant":
        return JSONResponse({"detail": "Календарь закрыт: нет права на расписание."},
                            status_code=403)
    if event_id == "missing-1":
        return JSONResponse({"code": "event_not_found", "detail": "События нет."},
                            status_code=404)
    return JSONResponse({"ok": True, "event": _event_card(calendar, event_id or "human-1")})


@app.get("/webapp/events/list")
def webapp_events_list_stand(request: Request, calendar: str = "read",
                             limit: int = 100, page_token: str = "",
                             from_: str = Query("", alias="from"), to: str = ""):
    denied = _guard(request)
    if denied is not None:
        return denied
    if (request.headers.get(ROLE_HEADER) or "").strip().lower() in NO_SCHEDULE_READ_ROLES:
        return JSONResponse({"code": "capability_required",
                             "detail": "Календарь закрыт: нет права на расписание."},
                            status_code=403)
    page = (request.query_params.get("page_token") or "").strip()
    if page:
        return JSONResponse({"ok": True, "calendar": calendar,
                             "from": "2026-11-01", "to": "2026-11-30",
                             "count": 1, "total_scanned": 3,
                             "next_page_token": None,
                             "items": [{"event_id": "ev-3", "title": "Тренинг утра",
                                        "title_raw": "[Т] Тренинг утра", "letter": "Т",
                                        "kind": "training", "color_id": 5,
                                        "start": "2026-11-27T10:00:00+04:00",
                                        "end": "2026-11-27T12:00:00+04:00",
                                        "all_day": False, "location": None,
                                        "status": "confirmed", "has_plan": False,
                                        "plan_id": None}]})
    return JSONResponse({"ok": True, "calendar": calendar,
                         "from": "2026-11-01", "to": "2026-11-30",
                         "count": 2, "total_scanned": 2,
                         "next_page_token": "page-2",
                         "items": [
                             {"event_id": "human-1", "title": "Запись в Google",
                              "title_raw": "Запись в Google", "letter": None,
                              "kind": None, "color_id": None,
                              "start": "2026-11-24T19:00:00+04:00",
                              "end": "2026-11-24T21:30:00+04:00", "all_day": False,
                              "location": None, "status": "confirmed",
                              "has_plan": False, "plan_id": None},
                             {"event_id": "bot-1", "title": "Жизнь насекомых",
                              "title_raw": "[С] Жизнь насекомых", "letter": "С",
                              "kind": "show", "color_id": 11,
                              "start": "2026-11-25T19:00:00+04:00",
                              "end": "2026-11-25T21:00:00+04:00", "all_day": False,
                              "location": "Сцена", "status": "confirmed",
                              "has_plan": True, "plan_id": 412}]})


#: Журнал сохранений настройки типов: по нему видно, что диалог отправил `apply`,
#: а «Отмена» не отправила ничего (190 §6.4).
EVENT_TYPES_CALLS: list[dict] = []


@app.get("/webapp/events/types")
def webapp_event_types_stand(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    if (request.headers.get(ROLE_HEADER) or "").strip().lower() in NO_CALENDAR_WRITE_ROLES:
        return JSONResponse({"code": "capability_required",
                             "detail": "Типы и цвета настраивает организатор."},
                            status_code=403)
    mode = (request.headers.get("x-svoi-google-mode") or "").strip().lower()
    return JSONResponse({"ok": True, "can_edit": True,
                         "mode": "target" if mode == "target" else "transitional",
                         "palette": EVENT_PALETTE, "types": EVENT_TYPES})


@app.post("/webapp/events/types")
async def webapp_event_types_save_stand(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    if (request.headers.get(ROLE_HEADER) or "").strip().lower() in NO_CALENDAR_WRITE_ROLES:
        return JSONResponse({"code": "capability_required",
                             "detail": "Типы и цвета настраивает организатор."},
                            status_code=403)
    body = await request.json()
    EVENT_TYPES_CALLS.append(body)
    apply = body.get("apply")
    if apply == "all":
        # Перекраска работает в обоих режимах (V-120 б): в `target` она правит боевой
        # календарь, но ответ тот же — число перекрашенных и список ошибок.
        return JSONResponse({"ok": True, "saved": True, "recolored": 3, "total": 4,
                             "failed": [{"plan_id": 414, "gcal_event_id": "ev-4",
                                         "error": "not_found"}], "failed_more": 0})
    return JSONResponse({"ok": True, "saved": True, "recolored": 0, "total": 0,
                         "failed": [], "failed_more": 0})


@app.get("/stand/event-types/calls")
def stand_event_types_calls(reset: int = 0) -> dict:
    calls = list(EVENT_TYPES_CALLS)
    if reset:
        EVENT_TYPES_CALLS.clear()
    return {"count": len(calls), "last": calls[-1] if calls else None}


#: Журнал сверки календаря: тело `POST /tools/google/refresh` и число нажатий.
REFRESH_CALLS: list[dict] = []


@app.get("/tools/google/freshness")
def google_freshness_stand(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    if (request.headers.get(ROLE_HEADER) or "").strip().lower() in NO_SCHEDULE_READ_ROLES:
        return JSONResponse({"code": "capability_required",
                             "detail": "Календарь закрыт: нет права на расписание."},
                            status_code=403)
    stale = (request.headers.get("x-svoi-fresh") or "").strip().lower() == "stale"
    error = (request.headers.get("x-svoi-fresh") or "").strip().lower() == "error"
    entry = {"key": "calendar.read",
             "as_of": None if error else "2026-11-23T17:20:00+00:00",
             "last_edit_time": "2026-11-23T16:40:00+00:00",
             "stale": stale, "error": "calendar_unavailable" if error else None}
    return JSONResponse({"ok": True, "sources": [entry], "stale": stale or error})


@app.get("/tools/google/promote")
def google_promote_stand(request: Request):
    """Отчёт автопереноса: форма та же, что у настоящего сервера (206 §10.2)."""
    denied = _guard(request)
    if denied is not None:
        return denied
    if (request.headers.get(ROLE_HEADER) or "").strip().lower() in NO_SCHEDULE_READ_ROLES:
        return JSONResponse({"code": "capability_required",
                             "detail": "Календарь закрыт: нет права на расписание."},
                            status_code=403)
    variant = (request.headers.get("x-svoi-promote") or "").strip().lower()
    if variant == "none":
        return JSONResponse({"ok": True, "report": None})
    counts = {"promoted": 0, "adopted": 0, "waiting_human": 0, "failed": 0,
              "live_missing": 0, "skipped_past": 0, "skipped_status": 0, "no_draft": 0}
    report = {"ok": True, "error": None, "started_at": "2026-11-23T08:00:03+04:00",
              "as_of": "2026-11-23T08:00:41+04:00", "dry_run": False,
              "counts": counts, "promoted": [], "adopted": [], "waiting_human": [],
              "failed": [], "live_missing": [], "skipped_past": [],
              "skipped_status": [], "no_draft": []}
    if variant == "no_access":
        counts["waiting_human"] = 2
        report["error"] = "no_access"
    elif variant == "broken":
        report["ok"] = False
        report["error"] = "calendar_unavailable"
        counts["waiting_human"] = 2
    else:
        counts.update({"promoted": 3, "adopted": 1, "waiting_human": 2, "failed": 1,
                       "skipped_past": 1, "no_draft": 1})
        report["failed"] = [{"plan_id": 417, "title": "Показ", "code": "forbidden",
                             "text": "у бота нет прав на боевой календарь"}]
    return JSONResponse({"ok": True, "report": report})


@app.post("/tools/google/refresh")
async def google_refresh_stand(request: Request):
    denied = _guard(request)
    if denied is not None:
        return denied
    if (request.headers.get(ROLE_HEADER) or "").strip().lower() in NO_SCHEDULE_READ_ROLES:
        return JSONResponse({"code": "capability_required",
                             "detail": "Календарь закрыт: нет права на расписание."},
                            status_code=403)
    body = await request.json()
    REFRESH_CALLS.append(body)
    failed = (request.headers.get("x-svoi-fresh") or "").strip().lower() == "error"
    block = {"calendar": "read", "window": body.get("window") or {},
             "as_of": None if failed else "2026-11-23T17:20:00+00:00",
             "stale": True, "error": "calendar_unavailable" if failed else None,
             "scanned": 0 if failed else 5,
             "changed_in_google": [], "moved_to_live": [], "color_mismatch": [],
             "label_mismatch": [],
             "orphan_marker": [], "untyped": {"total": 0, "human": 0},
             "counts": {}}
    if not failed:
        block["changed_in_google"] = [
            {"plan_id": 412, "gcal_event_id": "ev-1", "start_google": "19:00",
             "start_db": "20:00"}]
        block["moved_to_live"] = [
            {"plan_id": 415, "gcal_event_id": "ev-9", "draft_event_id": "ev-15"}]
        block["color_mismatch"] = [
            {"plan_id": 416, "kind": "show", "color_id": 8, "expected_color_id": 11}]
        block["label_mismatch"] = [
            {"plan_id": 417, "letter": "Р", "expected_letter": "С", "kind": "show"}]
        block["orphan_marker"] = [{"plan_id": 99, "gcal_event_id": "ev-7"}]
        block["untyped"] = {"total": 4, "human": 3}
        block["counts"] = {"changed_in_google": 1, "moved_to_live": 1,
                           "color_mismatch": 1, "label_mismatch": 1,
                           "untyped": 4, "orphan_marker": 1}
    return JSONResponse({"ok": True, "dry_run": body.get("dry_run"),
                         "window": body.get("window") or {},
                         "sources": {"calendar.read": block}})


@app.get("/stand/refresh/calls")
def stand_refresh_calls(reset: int = 0) -> dict:
    calls = list(REFRESH_CALLS)
    if reset:
        REFRESH_CALLS.clear()
    return {"count": len(calls), "last": calls[-1] if calls else None}


@app.post("/tools/events/move")
async def tools_events_move_stand(request: Request) -> JSONResponse:
    """Стенд переноса события: предупреждение о личных окнах (V-134 AC4).

    Страница обязана показать `warnings` словами, а не только «Перенесено.».
    Предупреждение стабильно при раннем начале: событие 19:00–21:30, перенос на
    18:00 не покрывает личное окно 19:30–21:00.
    """
    body = await request.json()
    warnings = []
    if body.get("from_hour") is not None and int(body["from_hour"]) < 19:
        warnings = [{"code": "personal_windows_outside",
                     "text": "Новый интервал не покрывает личное время: Витя. "
                             "Окна не сдвинуты."}]
    return JSONResponse({"ok": True, "event_id": body.get("event_id"), "changed": True,
                         "in_calendar": True, "calendar_updated": True,
                         "calendar_error": None, "notified": 1,
                         "warnings": warnings})
