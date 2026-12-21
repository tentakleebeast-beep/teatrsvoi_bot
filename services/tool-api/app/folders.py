"""Папки: дерево, права и удаление без потери файлов (Ш-6, docs/development/86 §3.1).

Правила, которые здесь закреплены:
  * общие папки создают `admin` и `org`; личные — только владелец (FR-K10);
  * читать общую папку может держатель `files.write`, а без него — только папки
    спектаклей и их контейнеры (V-152, docs/development/205 §4.4);
  * писать в общую папку — право `files.write`: admin/org в любую, master —
    строго внутрь папки спектакля (V-153, §4.3); структура общих папок остаётся
    у admin/org (`can_manage` — FR-K10);
  * путь — ключ папки, поэтому имя чистится от «/» и не может повторяться (инвариант F9);
  * переименование меняет путь у всех вложенных папок, иначе дети повисают в воздухе;
  * удаление папки не удаляет файлы: они остаются в «Без папки» (FR-M8).
"""

from __future__ import annotations

import re

from . import files_store
from .errors import ApiError
from .external import SQL_ERRORS

SHARED_ROLES = {"admin", "org"}
SCOPES = ("shared", "personal")
MAX_NAME = 100
BAD_CHARS = re.compile(r"[/\\\x00]")


class FolderError(ApiError):
    """Ошибка операции: несёт машинный `code` и человеческий текст в конверте API.

    Наследуется от `ApiError`, поэтому до клиента доходит тем же телом ошибки, что и
    остальные отказы (docs/architecture/85), без переупаковки в ручках.
    """

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(status, message, code=code)
        self.message = message
        self.status = status


def roles_of(who: dict) -> set[str]:
    roles = set(who.get("roles") or [])
    roles.add(who.get("role") or "")
    return {role for role in roles if role}


def has_cap(who: dict, code: str) -> bool:
    """Есть ли у человека возможность. Единственный источник — `caps`, не колонка роли."""
    caps = who.get("caps") or []
    return "*" in caps or code in caps


def clean_name(raw: str) -> str:
    """Имя папки: без «/», без пустоты, не длиннее разумного.

    «/» — разделитель пути: попав в имя, он создаёт папку, которой нет в дереве.
    """
    name = " ".join((raw or "").split())
    if not name:
        raise FolderError("folder_name_empty", "Название папки не может быть пустым.")
    if BAD_CHARS.search(name):
        raise FolderError("folder_name_bad", "В названии нельзя использовать «/» и «\\».")
    if name in (".", ".."):
        raise FolderError("folder_name_bad", "Такое название не подходит.")
    if len(name) > MAX_NAME:
        raise FolderError("folder_name_bad", f"Название длиннее {MAX_NAME} символов.")
    return name


def can_manage(who: dict, folder: dict) -> bool:
    """Структура папки (создать/переименовать/удалить): общую правят admin и org, личную — владелец.

    Запись содержимого — другое право (`can_write`): мастер кладёт файлы внутрь папки
    спектакля, но структуру общих папок не меняет (FR-K10, V-153).
    """
    if folder.get("scope") == "shared":
        return bool(roles_of(who) & SHARED_ROLES)
    return int(folder.get("participant_id") or 0) == int(who.get("id") or 0)


def shared_show_visible_ids(conn) -> set[int]:
    """Общие папки, видимые труппе: контейнеры (предки папок спектаклей) и поддеревья спектаклей.

    Признак папки спектакля — `folder.project_id`, а не строка пути: путь меняется при
    переименовании корня admin'ом, а `project_id` ссылается на проект (docs/development/205 §4.2).
    """
    rows = conn.execute(
        """
        with recursive shows as (
          select id, parent_id from folder
           where scope = 'shared' and deleted_at is null and project_id is not null
        ), up as (
          select id, parent_id from shows
          union all
          select p.id, p.parent_id from folder p join up u on p.id = u.parent_id
           where p.deleted_at is null and p.scope = 'shared'
        ), down as (
          select id from shows
          union all
          select f.id from folder f join down d on f.parent_id = d.id
           where f.deleted_at is null and f.scope = 'shared'
        )
        select id from up union select id from down
        """
    ).fetchall()
    return {int(row["id"]) for row in rows}


def exists_ancestor_with_project(conn, folder_id: int) -> bool:
    """Есть ли у папки предок-папка спектакля (`project_id is not null`).

    Сама папка спектакля не считается: мастер пишет в её подпапки (заметки, тексты,
    партитуры, музыка, шумы), а не в узел «Спектакли/<спектакль>» (V-153, §4.3).
    """
    row = conn.execute(
        """
        with recursive up as (
          select parent_id as id from folder where id = %s
          union all
          select f.parent_id from folder f join up u on f.id = u.id
           where f.parent_id is not null
        )
        select 1 from folder f join up u on f.id = u.id
         where f.deleted_at is null and f.scope = 'shared' and f.project_id is not null
         limit 1
        """,
        (folder_id,)).fetchone()
    return row is not None


def can_write(conn, who: dict, folder: dict) -> bool:
    """Можно ли класть содержимое в папку: загрузка, ссылка, перенос, порядок треков.

    Личную папку пишет только владелец. Общую — admin/org с правом `files.write` в любую,
    а master и любой другой держатель `files.write` — только строго внутри папки спектакля.
    """
    if folder.get("scope") != "shared":
        return int(folder.get("participant_id") or 0) == int(who.get("id") or 0)
    if not has_cap(who, "files.write"):
        return False
    if roles_of(who) & SHARED_ROLES:
        return True
    return exists_ancestor_with_project(conn, int(folder["id"]))


def can_read_shared(conn, who: dict, folder: dict) -> bool:
    """Видит ли человек папку: свою личную — всегда, общую — по `files.write` или набору §4.2."""
    if folder.get("scope") != "shared":
        return int(folder.get("participant_id") or 0) == int(who.get("id") or 0)
    if has_cap(who, "files.write"):
        return True
    return int(folder["id"]) in shared_show_visible_ids(conn)


def get(conn, folder_id: int) -> dict:
    """Папка по номеру. Отдельная обёртка, чтобы не тянуть приватную функцию из других модулей."""
    return _folder(conn, folder_id)


def _folder(conn, folder_id: int) -> dict:
    row = conn.execute(
        "select id, scope, participant_id, parent_id, name, path, depth, project_id"
        "  from folder where id = %s and deleted_at is null", (folder_id,)).fetchone()
    if row is None:
        raise FolderError("folder_not_found", "Папка не найдена.", 404)
    return row


def tree(conn, scope: str, who: dict) -> list[dict]:
    """Дерево папок с флагами `can_write`/`can_manage` (docs/development/205 §5.1).

    Общие папки без `files.write` фильтруются по `can_read_shared`: труппа видит только
    контейнеры и поддеревья папок спектаклей. Личные — только свои.
    """
    if scope not in SCOPES:
        raise FolderError("folder_scope_unknown", "Неизвестный тип папки.")
    participant_id = int(who.get("id") or 0)
    rows = conn.execute(
        "select id, parent_id, name, path, depth, project_id, created_at"
        "  from folder"
        " where scope = %s and deleted_at is null"
        "   and (%s = 'shared' or participant_id = %s)"
        " order by path",
        (scope, scope, participant_id)).fetchall()
    out: list[dict] = []
    visible = shared_show_visible_ids(conn) if scope == "shared" else set()
    writer = has_cap(who, "files.write")
    for row in rows:
        item = dict(row)
        if scope == "shared":
            item["can_manage"] = bool(roles_of(who) & SHARED_ROLES)
            item["can_write"] = can_write(conn, who, {**item, "scope": "shared"})
            if not writer and int(item["id"]) not in visible:
                continue
        else:
            item["can_manage"] = True
            item["can_write"] = True
        out.append(item)
    return out


def create(conn, who: dict, name: str, scope: str, parent_id: int | None) -> dict:
    """Создать папку. Родитель задаёт и путь, и права, и тип."""
    if scope not in SCOPES:
        raise FolderError("folder_scope_unknown", "Неизвестный тип папки.")
    name = clean_name(name)

    parent = None
    if parent_id is not None:
        parent = _folder(conn, parent_id)
        if parent["scope"] != scope:
            raise FolderError("folder_scope_mismatch", "Родительская папка другого типа.")

    if scope == "shared":
        if not roles_of(who) & SHARED_ROLES:
            raise FolderError("folder_forbidden", "Общие папки создают администратор и организаторы.", 403)
        participant_id = None
    else:
        participant_id = int(who.get("id") or 0)
        if not participant_id:
            raise FolderError("folder_forbidden", "Личные папки доступны только участнику.", 403)

    path = f"{parent['path']}/{name}" if parent else name
    existing = conn.execute(
        "select id from folder where scope = %s and path = %s and deleted_at is null"
        "   and (participant_id is not distinct from %s)",
        (scope, path, participant_id)).fetchone()
    if existing:
        raise FolderError("folder_exists", "Папка с таким названием уже есть.", 409)

    try:
        row = conn.execute(
            "insert into folder (scope, participant_id, parent_id, name, path)"
            " values (%s,%s,%s,%s,%s) returning id, parent_id, name, path, depth",
            (scope, participant_id, parent_id, name, path)).fetchone()
    except SQL_ERRORS as exc:                      # триггер глубины и уникальность
        message = str(exc)
        if "5 уровней" in message:
            raise FolderError("folder_too_deep", "Глубже 5 уровней нельзя: не найдёте.", 409) from exc
        if "unique" in message or "duplicate key" in message:
            raise FolderError("folder_exists", "Папка с таким названием уже есть.", 409) from exc
        raise
    return dict(row)


def rename(conn, who: dict, folder_id: int, name: str) -> dict:
    """Переименовать папку вместе со всем поддеревом: путь ребёнка начинается с пути отца."""
    folder = _folder(conn, folder_id)
    if not can_manage(who, folder):
        raise FolderError("folder_forbidden", "Это не ваша папка.", 403)
    name = clean_name(name)
    if name == folder["name"]:
        return {"id": folder_id, "name": name, "path": folder["path"], "renamed": 0}

    old_path = folder["path"]
    new_path = f"{old_path.rsplit('/', 1)[0]}/{name}" if "/" in old_path else name
    try:
        updated = conn.execute(
            """
            with recursive sub as (
                select id, path from folder where id = %(id)s
                union all
                select f.id, f.path from folder f join sub s on f.parent_id = s.id
                 where f.deleted_at is null
            )
            update folder f
               set path = %(new)s || substr(f.path, length(%(old)s) + 1),
                   name = case when f.id = %(id)s then %(name)s else f.name end
              from sub
             where f.id = sub.id
            returning f.id
            """,
            {"id": folder_id, "new": new_path, "old": old_path, "name": name}).fetchall()
    except SQL_ERRORS as exc:                      # коллизия путей
        if "unique" in str(exc) or "duplicate key" in str(exc):
            raise FolderError("folder_exists", "Папка с таким названием уже есть.", 409) from exc
        raise
    return {"id": folder_id, "name": name, "path": new_path,
            "renamed": max(len(updated) - 1, 0)}


def set_order(conn, who: dict, folder_id: int, file_ids: list[int]) -> dict:
    """Порядок треков в папке. Один обработчик на оба входа: чат и экран.

    Права те же, что у записи содержимого (`can_write`): порядок задаёт тот, кто может
    класть файлы в папку; мастер в папке спектакля может, вне её — нет (§4.3).
    """
    folder = _folder(conn, folder_id)
    if not can_write(conn, who, folder):
        raise FolderError("folder_forbidden", "Порядок задаёт владелец папки.", 403)
    updated = files_store.set_order(conn, folder_id, file_ids)
    return {"folder_id": folder_id, "path": folder["path"], "updated": updated}


def remove(conn, who: dict, folder_id: int) -> dict:
    """Закрыть папку. Файлы остаются: связь снимается, они видны в «Без папки»."""
    folder = _folder(conn, folder_id)
    if not can_manage(who, folder):
        raise FolderError("folder_forbidden", "Это не ваша папка.", 403)

    closed = conn.execute(
        """
        with recursive sub as (
            select id from folder where id = %s
            union all
            select f.id from folder f join sub s on f.parent_id = s.id
             where f.deleted_at is null
        )
        update folder set deleted_at = now()
         where id in (select id from sub) and deleted_at is null
        returning id
        """, (folder_id,)).fetchall()
    detached = conn.execute(
        """
        with recursive sub as (
            select id from folder where id = %s
            union all
            select f.id from folder f join sub s on f.parent_id = s.id
        )
        delete from file_folder where folder_id in (select id from sub) returning file_id
        """, (folder_id,)).fetchall()
    return {"id": folder_id, "folders_closed": len(closed), "files_detached": len(detached)}
