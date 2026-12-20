"""Протокол записи в лист Google: привязка, шапка, свежесть, дедуп, проверка фактом.

Зачем (docs/development/186 §4). Записи в лист жили в трёх разных местах и по трём
разным правилам: бюджет дописывал строку без сверки заголовков, занятость брала
«первый лист файла», тестовый лист вообще был снаружи сервиса. Здесь один порядок
шагов на все листы:

    ключ реестра → режим → `sheet_binding` → лист по имени → сумма шапки →
    свежесть файла → план и дедуп по `row_map` → запись → перечитывание → `row_map`

Модуль не знает, что именно пишется: на вход приходят адреса и тексты, на выход —
признак «лист подтвердил». Расчёт адресов остаётся в домене (`schedule_sheet.py`):
он и есть вычисление адресов **после** сверки шапки.

Тесты: `tests/unit/test_sheet_binding.py`, `test_row_map_protocol.py`,
`test_sheet_freshness.py`, `test_schedule_sheet_title.py`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from app import core, google_targets
from app.errors import ApiError

#: Разделитель ячеек шапки: `\x1f` (unit separator) не встречается в подписях человека
#: и не даёт склеить «a b» из двух разных колонок.
HEADER_SEP = "\x1f"

#: Шаблон страницы тестового листа по умолчанию. Пустой `SCHEDULE_TEST_SHEET_PATTERN` —
#: это не «страницы нет», а штатное имя `MM.YYYY · Ник` (186 §2.2): иначе маршрут и
#: скрипт отказывали бы `sheet_ambiguous` на каждом вызове при пустой настройке.
#: Константа живёт здесь, а не в `schedule_test_sheet`: тот импортирует этот модуль.
DEFAULT_TEST_PAGE_PATTERN = "{month} · {nick}"

#: Шаблон страницы листа занятости: в файле «Занятость» страница на каждый месяц своя
#: (`Зан. 07.2026` … `Зан. 11.2026`), а строка `sheet_binding` на ключ одна. Поэтому в
#: привязке хранится шаблон, а месяц подставляет вызывающий; явное имя (`SCHEDULE_SHEET_TITLE`,
#: имя без `{month}`) сильнее шаблона — обратная совместимость (186 §4.3).
DEFAULT_WORKLOAD_PAGE_PATTERN = "Зан. {month}"

#: Подстановка месяца в шаблоне страницы: `MM.YYYY`.
MONTH_PLACEHOLDER = "{month}"

#: Поля метаданных листа. `properties.modifiedTime` в Sheets API не существует (это
#: свойство файла Drive): запрос с ним отвечает 400 «invalid argument», поэтому время
#: правки берётся у Drive отдельно (`file_modified_time`).
SHEET_FIELDS = "properties.title,sheets.properties(sheetId,title)"
DRIVE_FIELDS = "modifiedTime"


def norm_cell(value: Any) -> str:
    """Нормализация ячейки шапки: схлопнуть пробелы, обрезать края, регистр сохранить."""
    return " ".join(str(value if value is not None else "").split())


def header_checksum(header_row: Sequence[Any], first_col: int = 1, last_col: int | None = None) -> str:
    """Контрольная сумма шапки: `sha256` от `\\x1f`-склейки нормированных ячеек.

    Пустые ячейки внутри диапазона дают пустые куски, хвостовые пустые колонки
    обрезаются до `last_col`, если он задан (`docs/development/186` §4.2).
    """
    start = max(int(first_col or 1) - 1, 0)
    end = len(header_row) if last_col is None else max(int(last_col), start)
    cells = [header_row[index] if index < len(header_row) else "" for index in range(start, end)]
    payload = HEADER_SEP.join(norm_cell(cell) for cell in cells)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def content_hash(values: Any) -> str:
    """Хеш содержимого для `row_map.content_hash`: что именно бот записал в клетку."""
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def parse_time(value: Any) -> datetime | None:
    """RFC3339 из Google (`modifiedTime`, `lastEditTime`) → datetime с зоной."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class Binding:
    """Строка `sheet_binding`: где лист и какая у него шапка."""

    key: str
    spreadsheet_id: str
    sheet_title: str
    layout: str
    header_row: int = 1
    first_col: int = 1
    last_col: int | None = None
    header_checksum: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    last_read_at: datetime | None = None
    last_edit_time: datetime | None = None

    @property
    def title(self) -> str:
        return (self.sheet_title or "").strip()


def _row_get(row, name: str, index: int, default=None):
    """Поле строки БД: соединение ядра отдаёт словарь, тестовое — кортеж."""
    if row is None:
        return default
    try:
        return row[name]
    except (TypeError, KeyError, IndexError):
        return row[index] if index < len(row) else default


def load_binding(conn, key: str) -> Binding | None:
    """Привязка по ключу реестра. Нет строки — None (решение принимает вызывающий)."""
    row = conn.execute("""
        select key, spreadsheet_id, sheet_title, layout, header_row,
               first_col, last_col, header_checksum, meta, last_read_at, last_edit_time
        from sheet_binding where key = %s""", (key,)).fetchone()
    if row is None:
        return None
    meta = _row_get(row, "meta", 8, {}) or {}
    return Binding(
        key=str(_row_get(row, "key", 0, key)),
        spreadsheet_id=str(_row_get(row, "spreadsheet_id", 1, "") or ""),
        sheet_title=str(_row_get(row, "sheet_title", 2, "") or ""),
        layout=str(_row_get(row, "layout", 3, "") or ""),
        header_row=int(_row_get(row, "header_row", 4, 1) or 1),
        first_col=int(_row_get(row, "first_col", 5, 1) or 1),
        last_col=_row_get(row, "last_col", 6),
        header_checksum=_row_get(row, "header_checksum", 7),
        meta=dict(meta) if isinstance(meta, dict) else {},
        last_read_at=_row_get(row, "last_read_at", 9),
        last_edit_time=_row_get(row, "last_edit_time", 10),
    )


def require_binding(conn, key: str) -> Binding:
    """Лист без привязки не пишется: `binding_missing` (409) вместо догадки."""
    binding = load_binding(conn, key)
    if binding is None:
        raise ApiError(409, "binding_missing: лист не привязан к боту",
                       code="binding_missing")
    return binding


def pick_sheet(properties: Iterable[dict], title: str) -> tuple[int, str]:
    """Лист **по имени**: пустое или повторяющееся имя — `sheet_ambiguous` (409).

    «Первый лист файла» запрещён (186 §4.3 шаг 4): именно так бот писал в чужой лист,
    когда `SCHEDULE_SHEET_TITLE` был пуст.
    """
    wanted = (title or "").strip()
    if not wanted:
        raise ApiError(409, "sheet_ambiguous: лист не определён однозначно",
                       code="sheet_ambiguous")
    found = [(item.get("properties") or {}) for item in properties]
    matches = [props for props in found if str(props.get("title") or "").strip() == wanted]
    if len(matches) != 1:
        raise ApiError(409, f"sheet_ambiguous: лист «{wanted}» найден {len(matches)} раз",
                       code="sheet_ambiguous")
    return int(matches[0]["sheetId"]), str(matches[0]["title"])


def pick_month_sheet(properties: Iterable[dict], title: str,
                     month: Any = "") -> tuple[int, str]:
    """Лист по имени с раскрытым месяцем: `Зан. {month}` + `11.2026` → `Зан. 11.2026`.

    Шаблон без месяца не раскрывается: имя страницы неизвестно, и подставлять «первую»
    страницу файла нельзя (186 §4.3 шаг 4).

    Нет страницы месяца — `sheet_month_missing` (409) с её именем: это не «лист
    неоднозначен» и не «лист не привязан», а честный ответ «в файле нет страницы этого
    месяца». Повторяющееся имя — по-прежнему `sheet_ambiguous`, явное имя без шаблона —
    `pick_sheet` (`sheet_ambiguous`, обратная совместимость).
    """
    wanted = month_page_title(title, month)
    if not wanted:
        raise ApiError(409, "sheet_ambiguous: лист не определён однозначно: нужен месяц",
                       code="sheet_ambiguous")
    if not is_month_template(title):
        return pick_sheet(properties, wanted)
    found = [(item.get("properties") or {}) for item in properties]
    matches = [props for props in found if str(props.get("title") or "").strip() == wanted]
    if not matches:
        raise ApiError(409, f"sheet_month_missing: страницы месяца нет в листе «{wanted}»",
                       code="sheet_month_missing")
    if len(matches) > 1:
        raise ApiError(409, f"sheet_ambiguous: лист «{wanted}» найден {len(matches)} раз",
                       code="sheet_ambiguous")
    return int(matches[0]["sheetId"]), str(matches[0]["title"])


def month_key(value: Any) -> str:
    """Месяц страницы как `MM.YYYY`: `date`/`datetime`/`'YYYY-MM'`/`'MM.YYYY'`.

    Неразборчивое значение — пустая строка: месяц неизвестен, и угадывать его нельзя.
    """
    if isinstance(value, datetime):
        return value.strftime("%m.%Y")
    if isinstance(value, date):
        return value.strftime("%m.%Y")
    text = str(value or "").strip()
    for fmt in ("%m.%Y", "%Y-%m"):
        try:
            return datetime.strptime(text, fmt).strftime("%m.%Y")
        except ValueError:
            continue
    return ""


def is_month_template(title: Any) -> bool:
    """Имя листа — шаблон страницы месяца (`{month}` внутри), а не готовое имя."""
    return MONTH_PLACEHOLDER in str(title or "")


def month_page_title(title: Any, month: Any = "") -> str:
    """Имя страницы месяца: шаблон `Зан. {month}` и месяц → `Зан. 11.2026`.

    У имени без шаблона месяц ничего не меняет — явное имя сильнее шаблона.
    """
    text = str(title or "").strip()
    if not is_month_template(text):
        return text
    key = month_key(month)
    return text.replace(MONTH_PLACEHOLDER, key) if key else ""


def month_pages(first: date, days: int = 7) -> list[str]:
    """Месяцы, которые задевает неделя, по порядку: 26.10–01.11 → `['10.2026', '11.2026']`.

    Нужен там, где лист занятости читается целиком: у страницы месяца своё имя, и неделя
    на границе месяцев лежит в двух страницах. Молча прочитать одну значило бы соврать
    «расхождений нет» про дни, которых не смотрели.
    """
    out: list[str] = []
    for offset in range(max(int(days), 1)):
        key = month_key(first + timedelta(days=offset))
        if key and key not in out:
            out.append(key)
    return out


def page_months(title: Any, first: date, days: int = 7) -> list[str]:
    """Месяцы страниц, которые читаем за неделю: шаблон — все месяцы, явное имя — один раз.

    У явного имени без `{month}` («пришпиленная» одна страница, 186 §4.3) месяц
    страницу не меняет: цикл по месяцам недели открыл бы ту же страницу дважды и
    дал бы дубли строк сверки и записи.
    """
    months = month_pages(first, days)
    return months if is_month_template(title) else months[:1]


def stale_reason(modified_time: datetime | None, last_edit_time: datetime | None) -> bool:
    """Файл новее последнего чтения? Тогда записывать нельзя до перечитывания.

    Неизвестное `modifiedTime` (подделка в тестах, старый ответ API) свежесть не
    ломает: сравнивать нечего, а отказ «на всякий случай» остановил бы запись в dev.
    """
    if modified_time is None or last_edit_time is None:
        return False
    return modified_time > last_edit_time


def file_modified_time(spreadsheet_id: str, drive: Any = None) -> datetime | None:
    """Время правки файла из Drive: Sheets API этого свойства не отдаёт (186 §4.3 шаг 6).

    Содержимое не читается — только `modifiedTime`. Любой сбой (нет прав, нет ключа,
    старый клиент) даёт `None`: без времени свежесть просто не блокирует запись, а
    шапка и перечитывание продолжают защищать от записи поверх правки человека.
    """
    try:
        client = drive if drive is not None else core._drive_read()
        answer = client.files().get(fileId=spreadsheet_id, fields=DRIVE_FIELDS).execute()
    except (*core.GOOGLE_API_ERRORS, ValueError):
        # время правки — подсказка, а не данные: без него свежесть просто не блокирует
        return None
    return parse_time(answer.get("modifiedTime"))


def ensure_fresh(modified_time: datetime | None, binding: Binding) -> None:
    if stale_reason(modified_time, binding.last_edit_time):
        raise ApiError(409, "sheet_changed_since_read: файл изменился — обновите и повторите",
                       code="sheet_changed_since_read")


@dataclass(slots=True)
class SheetSession:
    """Открытый лист: привязка, клиент и подтверждённая шапка."""

    key: str
    spreadsheet_id: str
    binding: Binding
    service: Any
    sheet_id: int
    sheet_title: str
    modified_time: datetime | None
    header: list[list]

    @property
    def a1(self) -> str:
        """Диапазон этого листа в нотации A1: `'Транзакции'!A1`."""
        return f"'{self.sheet_title}'!"


def _service(key: str, write: bool):
    """Клиент Google по природе объекта: лист — Sheets, календарь — Calendar."""
    if google_targets.target(key).kind == google_targets.CALENDAR:
        return core._calendar_write() if write else core._calendar()
    return core._sheets() if write else core._sheets_read()


def resolve_title(key: str, binding: Binding | None, month: Any = "") -> str:
    """Имя листа: явная настройка → привязка → шаблон страницы месяца.

    Для занятости порядок именно такой: `SCHEDULE_SHEET_TITLE`, заданный явно, сильнее
    шаблона (обратная совместимость и возможность пришпилить одну страницу), а шаблон
    `Зан. {month}` подставляется последним — когда ни настройки, ни имени в привязке нет.
    Если же шаблон **лежит** в привязке (его пишет засев), он раскрывается месяцем
    вызывающего (`month_page_title`).
    """
    title = ""
    if key == "schedule.workload":
        title = str(core.SCHEDULE_SHEET_TITLE or "").strip()
    if not title and binding is not None:
        title = binding.title
    if not title and key == "schedule.workload":
        title = DEFAULT_WORKLOAD_PAGE_PATTERN
    if not title and key == "schedule.test":
        title = str(core.SCHEDULE_TEST_SHEET_PATTERN or "").strip() or DEFAULT_TEST_PAGE_PATTERN
    return title


def _header_values(service, spreadsheet_id: str, title: str, header_row: int) -> list[list]:
    return service.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id, range=f"'{title}'!A{header_row}:AZ{header_row}",
        majorDimension="ROWS").execute().get("values", [])


def open_sheet(key: str, *, conn, write: bool = True, service: Any = None,
               drive: Any = None, title: str | None = None,
               month: Any = "") -> SheetSession:
    """Шаги 1–6 протокола: ключ, режим, привязка, лист по имени, шапка, свежесть.

    `title` — явное имя листа для объектов, у которых страниц много (`schedule.test`:
    «MM.YYYY · Ник»). Оно сильнее привязки, но не отменяет её: без строки `sheet_binding`
    запись всё равно отказывает `binding_missing`.

    `month` — месяц страницы (`date`/`'YYYY-MM'`/`'MM.YYYY'`). Нужен там, где привязка
    хранит шаблон `Зан. {month}` (лист занятости: страница на каждый месяц). Нет страницы
    месяца — `sheet_month_missing` (409), а не выбор «похожей» страницы.

    Возвращает открытый лист. Любой шаг может отказать кодом из 186 §9 — и это
    правильный исход: писать наугад бот не умеет.
    """
    if write:
        spreadsheet_id = google_targets.resolve(key)
    elif key in google_targets.READ_SOURCES:
        spreadsheet_id = google_targets.read_id(key)
    else:
        # ключ записи тоже можно читать: чтение — подмножество, и превью листа бота
        # не должно требовать отдельного ключа чтения
        spreadsheet_id = google_targets.resolve(key)
    if not spreadsheet_id:
        raise ApiError(503, "write_target_unset: объект записи не настроен",
                       code="write_target_unset")
    if write and not google_targets.allowed_for_write(key, conn):
        raise ApiError(403, "write_target_refused: объект не разрешён для записи",
                       code="write_target_refused")

    binding = require_binding(conn, key)
    service = service if service is not None else _service(key, write)
    title = (title or "").strip() or resolve_title(key, binding, month)
    if not title:
        raise ApiError(409, "sheet_ambiguous: лист не определён однозначно",
                       code="sheet_ambiguous")

    try:
        meta = service.spreadsheets().get(spreadsheetId=spreadsheet_id,
                                          fields=SHEET_FIELDS).execute()
    except core.GOOGLE_API_ERRORS as exc:
        raise _google_error(exc, "sheet_unavailable") from None

    sheet_id, sheet_title = pick_month_sheet(meta.get("sheets") or [], title, month)
    modified = parse_time((meta.get("properties") or {}).get("modifiedTime"))
    if modified is None:
        modified = file_modified_time(spreadsheet_id, drive)

    header = _header_values(service, spreadsheet_id, sheet_title, binding.header_row)
    row = header[0] if header else []
    computed = header_checksum(row, binding.first_col, binding.last_col)
    if binding.header_checksum and binding.header_checksum != computed:
        raise ApiError(409, "header_mismatch: заголовки листа изменились — запись остановлена",
                       code="header_mismatch")
    if write:
        ensure_fresh(modified, binding)

    return SheetSession(key=key, spreadsheet_id=spreadsheet_id, binding=binding,
                        service=service, sheet_id=sheet_id, sheet_title=sheet_title,
                        modified_time=modified, header=header)


def note_header_cell(session: SheetSession, a1: str, text: str) -> None:
    """Учесть записанную клетку шапки в памяти сессии.

    Бот сам дописывает служебную колонку `svoi` в шапку листа занятости. Если её не
    учесть, `remember_header` запомнит сумму шапки **до** записи, следующее открытие
    увидит новую шапку и честно откажет `header_mismatch` — запись встала бы навсегда
    после первой же недели. Поэтому сумму считаем по состоянию после записи.
    """
    box = str(a1 or "").split("!")[-1]
    row = int("".join(ch for ch in box if ch.isdigit()) or 0)
    if row != session.binding.header_row:
        return
    letters = "".join(ch for ch in box if ch.isalpha())
    index = 0
    for char in letters.upper():
        index = index * 26 + (ord(char) - 64)
    if index <= 0:
        return
    if not session.header:
        session.header.append([])
    line = session.header[0]
    while len(line) < index:
        line.append("")
    line[index - 1] = text


def remember_header(conn, session: SheetSession) -> None:
    """Запомнить сумму шапки при первой записи: следующий прогон сверит её, а не угадает."""
    row = session.header[0] if session.header else []
    computed = header_checksum(row, session.binding.first_col, session.binding.last_col)
    if session.binding.header_checksum:
        return
    conn.execute("update sheet_binding set header_checksum = %s, updated_at = now() "
                 "where key = %s", (computed, session.key))


def touch_after_write(conn, session: SheetSession,
                      modified_time: datetime | None = None) -> None:
    """Свежесть после записи: `last_read_at = now()`, `last_edit_time` — время файла.

    `modified_time` передаётся, когда после записи удалось перечитать метаданные файла:
    собственное изменение двигает `modifiedTime`, и без свежего значения следующая
    запись в тот же лист честно упёрлась бы в `sheet_changed_since_read`.
    """
    stamp = modified_time or session.modified_time or datetime.now(UTC)
    conn.execute("update sheet_binding set last_read_at = now(), last_edit_time = %s, "
                 "updated_at = now() where key = %s", (stamp, session.key))


def touch_after_read(conn, key: str, modified_time: datetime | None) -> None:
    """Отметка чтения: `last_read_at` всегда, `last_edit_time` — когда время файла известно."""
    if modified_time:
        conn.execute("update sheet_binding set last_read_at = now(), last_edit_time = %s, "
                     "updated_at = now() where key = %s", (modified_time, key))
    else:
        conn.execute("update sheet_binding set last_read_at = now(), updated_at = now() "
                     "where key = %s", (key,))


def write_cells(session: SheetSession, cells: Iterable[tuple[str, str]],
                *, value_input_option: str = "RAW") -> None:
    """Запись готовых клеток одним `batchUpdate`. Отказ Google — `sheet_write_failed` (502)."""
    data = [{"range": f"{session.a1}{a1}", "values": [[text]]} for a1, text in cells]
    if not data:
        return
    try:
        session.service.spreadsheets().values().batchUpdate(
            spreadsheetId=session.spreadsheet_id,
            body={"valueInputOption": value_input_option, "data": data}).execute()
    except core.GOOGLE_API_ERRORS as exc:
        raise _google_error(exc, "sheet_write_failed") from None


def verify_cells(session: SheetSession, cells: Iterable[tuple[str, str]]) -> list[dict]:
    """Перечитывание тех же адресов: «записали» без проверки не считается (186 §4.3 шаг 9)."""
    pairs = list(cells)
    if not pairs:
        return []
    ranges = [f"{session.a1}{a1}" for a1, _ in pairs]
    try:
        answer = session.service.spreadsheets().values().batchGet(
            spreadsheetId=session.spreadsheet_id, ranges=ranges).execute()
    except core.GOOGLE_API_ERRORS as exc:
        raise _google_error(exc, "sheet_verify_failed") from None
    mismatched = []
    for (a1, text), value_range in zip(pairs, answer.get("valueRanges", []), strict=False):
        rows = value_range.get("values") or [[""]]
        got = str((rows[0] or [""])[0] or "")
        if norm_cell(got) != norm_cell(text):
            mismatched.append({"cell": a1, "expected": text, "got": got})
    return mismatched


def row_number(a1_range: str | None) -> int | None:
    """Номер строки из `updates.updatedRange` (`'Транзакции'!A7:M7` → 7)."""
    text = str(a1_range or "")
    digits = ""
    for char in text.split("!")[-1]:
        if char.isdigit():
            digits += char
        elif digits:
            break
    return int(digits) if digits else None


def append_row(session: SheetSession, row: Sequence[Any],
               *, value_input_option: str = "USER_ENTERED") -> int | None:
    """Дописать строку в лист. Возвращает номер строки из ответа (не «на глаз»)."""
    try:
        answer = session.service.spreadsheets().values().append(
            spreadsheetId=session.spreadsheet_id, range=f"{session.a1}A1",
            valueInputOption=value_input_option, insertDataOption="INSERT_ROWS",
            body={"values": [list(row)]}).execute()
    except core.GOOGLE_API_ERRORS as exc:
        raise _google_error(exc, "sheet_write_failed") from None
    return row_number((answer.get("updates") or {}).get("updatedRange"))


def update_row(session: SheetSession, row: Sequence[Any], sheet_row: int,
               *, value_input_option: str = "USER_ENTERED") -> None:
    """Перезаписать существующую строку: повтор операции не добавляет вторую (дедуп)."""
    width = len(row)
    last_col = session.binding.last_col or width
    rng = f"{session.a1}A{sheet_row}:{column_name(min(width, last_col))}{sheet_row}"
    try:
        session.service.spreadsheets().values().update(
            spreadsheetId=session.spreadsheet_id, range=rng,
            valueInputOption=value_input_option,
            body={"values": [list(row)]}).execute()
    except core.GOOGLE_API_ERRORS as exc:
        raise _google_error(exc, "sheet_write_failed") from None


def column_name(index: int) -> str:
    """1 → A, 27 → AA. Нужен для диапазона перезаписи строки."""
    letters = ""
    while index > 0:
        index, rest = divmod(index - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters or "A"


def column_index(letters: str) -> int:
    """A → 1, AA → 27. Обратная к `column_name`."""
    index = 0
    for char in str(letters or "").upper():
        if not "A" <= char <= "Z":
            raise ValueError(f"bad column letters: {letters}")
        index = index * 26 + (ord(char) - ord("A") + 1)
    return index


def a1_row_col(a1: str) -> tuple[int, int] | None:
    """`B7` → (7, 2). Неразборчивый адрес — None (писать некуда)."""
    text = str(a1 or "").split("!")[-1].strip().upper()
    letters = "".join(char for char in text if char.isalpha())
    digits = "".join(char for char in text if char.isdigit())
    if not letters or not digits:
        return None
    try:
        return int(digits), column_index(letters)
    except ValueError:
        return None


#: Предел запросов в одном `batchUpdate`: у Sheets API он ограничен, а проба цветов
#: пишет сотни клеток за прогон. Пачку режем молча — это транспорт, не правило.
BATCH_LIMIT = 100


def write_colors(session: SheetSession, cells: Iterable[tuple[str, dict]],
                 *, field: str = "userEnteredFormat.backgroundColor") -> None:
    """Залить фон клеток по адресам одним (или несколькими) `batchUpdate`.

    Текст пишется `values`, а цвет — только `repeatCell`: `values.batchUpdate` формат
    не меняет. Для тестового листа цвет и есть содержание пробы (186 §4.3, AC-10).
    """
    requests = []
    for a1, color in cells:
        position = a1_row_col(a1)
        if position is None:
            continue
        row, column = position
        requests.append({"repeatCell": {
            "range": {"sheetId": session.sheet_id,
                      "startRowIndex": row - 1, "endRowIndex": row,
                      "startColumnIndex": column - 1, "endColumnIndex": column},
            "cell": {"userEnteredFormat": {"backgroundColor": dict(color)}},
            "fields": field}})
    for start in range(0, len(requests), BATCH_LIMIT):
        chunk = requests[start:start + BATCH_LIMIT]
        try:
            session.service.spreadsheets().batchUpdate(
                spreadsheetId=session.spreadsheet_id, body={"requests": chunk}).execute()
        except core.GOOGLE_API_ERRORS as exc:
            raise _google_error(exc, "sheet_write_failed") from None


def _same_color(got: dict, expected: dict, tolerance: float = 0.02) -> bool:
    """Совпадает ли фон с записанным (Google отдаёт доли 0…1 с округлением)."""
    if not isinstance(got, dict) or not got:
        return False
    for key in ("red", "green", "blue"):
        try:
            left = float(got.get(key, 0) or 0)
            right = float((expected or {}).get(key, 0) or 0)
        except (TypeError, ValueError):
            return False
        if abs(left - right) > tolerance:
            return False
    return True


def verify_colors(session: SheetSession, cells: Iterable[tuple[str, dict]]) -> list[dict]:
    """Перечитать фон тех же клеток: цвет — тоже данные записи, а не оформление «на глаз».

    `values.batchGet` формат не отдаёт, поэтому читаем сетку страницы один раз
    (`spreadsheets.get` с `includeGridData`) и сравниваем адреса из плана.
    """
    positions: list[tuple[str, dict, tuple[int, int]]] = []
    for a1, color in cells:
        position = a1_row_col(a1)
        if position is not None:
            positions.append((a1, dict(color), position))
    if not positions:
        return []
    max_row = max(item[2][0] for item in positions)
    max_col = max(item[2][1] for item in positions)
    budget = f"{session.a1}A1:{column_name(max_col)}{max_row}"
    try:
        answer = session.service.spreadsheets().get(
            spreadsheetId=session.spreadsheet_id, ranges=[budget], includeGridData=True,
            fields="sheets.data.rowData.values.userEnteredFormat.backgroundColor").execute()
    except core.GOOGLE_API_ERRORS as exc:
        raise _google_error(exc, "sheet_verify_failed") from None
    data = ((answer.get("sheets") or [{}])[0].get("data") or [{}])[0].get("rowData") or []
    mismatched = []
    for a1, expected, (row, column) in positions:
        got: dict = {}
        if row - 1 < len(data):
            values = (data[row - 1] or {}).get("values") or []
            if column - 1 < len(values) and isinstance(values[column - 1], dict):
                got = ((values[column - 1].get("userEnteredFormat") or {})
                       .get("backgroundColor") or {})
        if not _same_color(got, expected):
            mismatched.append({"cell": a1, "expected": expected, "got": got})
    return mismatched


def read_row(session: SheetSession, sheet_row: int, width: int) -> list[str]:
    """Прочитать записанную строку по её адресу — для проверки фактом."""
    rng = f"{session.a1}A{sheet_row}:{column_name(width)}{sheet_row}"
    try:
        values = session.service.spreadsheets().values().get(
            spreadsheetId=session.spreadsheet_id, range=rng,
            majorDimension="ROWS").execute().get("values", [])
    except core.GOOGLE_API_ERRORS as exc:
        raise _google_error(exc, "sheet_verify_failed") from None
    line = values[0] if values else []
    return [norm_cell(line[index]) if index < len(line) else "" for index in range(width)]


def verify_row(session: SheetSession, row: Sequence[Any], sheet_row: int) -> list[str]:
    """Сверить строку с тем, что записали. Пустой список — лист подтвердил."""
    expected = [norm_cell(cell) for cell in row]
    got = read_row(session, sheet_row, len(expected))
    return [f"{index + 1}:{expected[index]!r}!={got[index]!r}"
            for index in range(len(expected)) if expected[index] != got[index]]


def hide_column(session: SheetSession, column: int) -> None:
    """Скрыть служебную колонку (`svoi`): людям она не нужна, машине — да."""
    try:
        session.service.spreadsheets().batchUpdate(
            spreadsheetId=session.spreadsheet_id,
            body={"requests": [{"updateDimensionProperties": {
                "range": {"sheetId": session.sheet_id, "dimension": "COLUMNS",
                          "startIndex": column - 1, "endIndex": column},
                "properties": {"hiddenByUser": True},
                "fields": "hiddenByUser"}}]}).execute()
    except core.GOOGLE_API_ERRORS as exc:
        # скрытие колонки — оформление, а не данные: запись уже состоялась
        core.log.warning("не удалось скрыть служебную колонку: %s", str(exc)[:120])


def row_map_find(conn, binding_key: str, entity_type: str, entity_id: str,
                 cell_key: str | None = None) -> dict | None:
    """Строка `row_map` для сущности: адрес и хеш последней записи бота."""
    row = conn.execute("""
        select id, sheet_row, col_from, col_to, cell_key, content_hash, is_deleted
        from row_map
        where binding_key = %s and entity_type = %s and entity_id = %s
          and coalesce(cell_key, '') = coalesce(%s, '')""",
        (binding_key, entity_type, entity_id, cell_key)).fetchone()
    if row is None:
        return None
    return {"id": _row_get(row, "id", 0), "sheet_row": _row_get(row, "sheet_row", 1),
            "col_from": _row_get(row, "col_from", 2), "col_to": _row_get(row, "col_to", 3),
            "cell_key": _row_get(row, "cell_key", 4),
            "content_hash": _row_get(row, "content_hash", 5),
            "is_deleted": _row_get(row, "is_deleted", 6)}


def row_map_save(conn, binding_key: str, entity_type: str, entity_id: str,
                 *, sheet_row: int | None = None, col_from: int | None = None,
                 col_to: int | None = None, cell_key: str | None = None,
                 content_hash: str | None = None) -> None:
    """Запомнить адрес записи. `on conflict` тут не годится: уникальность — выражение
    `coalesce(cell_key,'')`, а Postgres не принимает его в `on conflict (...)`."""
    found = row_map_find(conn, binding_key, entity_type, entity_id, cell_key)
    if found is None:
        conn.execute("""
            insert into row_map (binding_key, entity_type, entity_id, sheet_row,
                                 col_from, col_to, cell_key, content_hash, last_seen_at,
                                 is_deleted)
            values (%s, %s, %s, %s, %s, %s, %s, %s, now(), false)""",
            (binding_key, entity_type, entity_id, sheet_row, col_from, col_to,
             cell_key, content_hash))
        return
    conn.execute("""
        update row_map set sheet_row = coalesce(%s, sheet_row),
                           col_from = coalesce(%s, col_from),
                           col_to = coalesce(%s, col_to),
                           content_hash = coalesce(%s, content_hash),
                           last_seen_at = now(), is_deleted = false
        where id = %s""",
        (sheet_row, col_from, col_to, content_hash, found["id"]))


def _google_error(exc: Exception, code: str) -> ApiError:
    """Отказ Google → код конверта. 401/403 — `no_access`, остальное — переданный код."""
    status = getattr(getattr(exc, "resp", None), "status", None)
    if status in (401, 403):
        return ApiError(403, "no_access: нет доступа к файлу. Проверьте права бота",
                        code="no_access")
    texts = {"sheet_unavailable": "Лист недоступен — повторите позже",
             "sheet_write_failed": "Не удалось записать в лист",
             "sheet_verify_failed": "Лист не подтвердил запись",
             "calendar_unavailable": "Календарь недоступен",
             "drive_unavailable": "Google Drive недоступен — повторите позже"}
    return ApiError(502, f"{code}: {texts.get(code, 'Google недоступен')}", code=code)
