"""Файлы, папки, теги."""

from __future__ import annotations

from typing import Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Header, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import Field

from .. import cold, core, file_access, file_kind, files_store, folders, tags
from ..errors import ApiError

router = APIRouter()

EXTERNAL_MESSAGE = "Это ссылка на Drive — файл открывается в Drive, копии у студии нет."


def _external_guard(row: dict) -> None:
    """Ссылка не скачивается: байтов у нас нет, подписывать нечего (docs 192 §6.9)."""
    if row.get("storage") == "drive":
        raise ApiError(status.HTTP_409_CONFLICT, EXTERNAL_MESSAGE, code="file_external")


def _upload_folder(conn, folder_id: int | None, who: dict) -> dict | None:
    """Папка для загрузки: существует (404) и в неё можно класть (403), §6.1.

    Проверка одна на `presign` и `commit`: разойдись они — человек получит ссылку на
    загрузку в папку, куда подтверждение не пустит, и файл останется сиротой в хранилище.
    Право записи — `folders.can_write` (V-153, docs/development/205 §4.3): admin/org —
    любая общая папка, master — строго внутри папки спектакля, труппа — только своя личная.
    """
    if folder_id is None:
        return None
    try:
        folder = folders.get(conn, int(folder_id))
    except folders.FolderError:
        raise
    if not folders.can_write(conn, who, folder):
        raise ApiError(status.HTTP_403_FORBIDDEN, "В эту папку класть нельзя.",
                       code="folder_forbidden")
    return folder


def _folder_brief(folder: dict | None) -> dict | None:
    if folder is None:
        return None
    return {"id": folder["id"], "path": folder["path"], "scope": folder["scope"]}

@router.post("/files/upload")
async def files_upload(request: Request,
                       who: dict = Depends(core.current),
                       x_file_name: str = Header(default="", alias="X-File-Name"),
                       x_file_mime: str = Header(default="", alias="X-File-Mime")) -> dict:
    """Принять файл от бота: тело запроса — байты, имя и тип — в заголовках.

    Это обёртка над тем же путём, которым грузит Mini App: байты попадают в хранилище,
    запись в БД делает `save_committed` (`files_store.upload_stream`). Второго пути
    загрузки в коде нет — иначе у одного файла было бы два поведения.

    Не multipart: не тянем python-multipart и не держим файл в памяти — `read_request`
    пишет его на диск потоком, считая размер и sha256 по дороге. Лимит 20 МБ — это
    предел Bot API на скачивание, а не наше решение (docs/development/86 §2).
    """
    if not who.get("id"):
        raise ApiError(status.HTTP_403_FORBIDDEN, "Участник не зарегистрирован.",
                       code="unknown_participant")
    name = unquote(x_file_name or "").strip()[:200] or "файл"
    mime = (x_file_mime or "").strip().lower()[:120] or "application/octet-stream"

    handle = None
    try:
        handle, size, sha256, head = await files_store.read_request(request)
        if size == 0:
            raise ApiError(status.HTTP_400_BAD_REQUEST, "Файл пустой — такой не приму.", code="file_empty")
        with core.pool.connection() as conn:
            saved = files_store.upload_stream(conn, int(who["id"]), name, mime,
                                              handle, size, sha256, head)
            core.audit(conn, "human", who["id"], "file.upload", "file_object", str(saved.id),
                  after={"name": saved.name, "kind": saved.kind, "size": saved.size_bytes,
                         "folder": saved.folder_path, "duplicate": saved.duplicate})
    except files_store.FileRejected:
        # лимит размера и типа проверяется ДО записи в БД: отказ приходит тем же контрактом
        raise
    finally:
        if handle is not None:
            handle.close()

    return {"ok": True, "id": saved.id, "name": saved.name, "kind": saved.kind,
            "size_bytes": saved.size_bytes, "folder": saved.folder_path,
            "duplicate": saved.duplicate,
            "duration_sec": saved.duration_sec,
            "warning": saved.warning,
            "quota_left_mb": round(saved.quota_left / (1024 * 1024))}



@router.get("/files")
def files_list(who: dict = Depends(core.current),
               limit: int = Query(default=20, ge=1, le=100),
               q: str = Query(default="", max_length=200)) -> dict:
    """Файлы человека: без `q` — последние, с `q` — поиск по имени, тегам и тексту."""
    with core.pool.connection() as conn:
        if q.strip():
            rows = files_store.search(conn, int(who["id"]), q, limit)
            return {"ok": True, "data": rows, "count": len(rows), "query": q.strip()}
        rows = files_store.list_files(conn, int(who["id"]), limit)
    return {"ok": True, "data": rows, "count": len(rows)}



@router.get("/files/{file_id}")
def file_meta(file_id: int, who: dict = Depends(core.current)) -> dict:
    """Метаданные своего файла. Чужой отдаёт 404 — не подтверждаем существование (FR-K8)."""
    with core.pool.connection() as conn:
        row, as_admin = files_store.file_for_viewer(conn, file_id, who)
        if row is not None and as_admin:
            core.audit(conn, "human", who["id"], "file.view", "file_object", str(file_id),
                  after={"as_admin": True})
    if row is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, "Файл не найден.", code="file_not_found")
    return {"ok": True, **row, "as_admin": as_admin}



@router.delete("/files/{file_id}")
def file_delete(file_id: int, who: dict = Depends(core.current)) -> dict:
    """Удалить свой файл: мягкая метка, ответ — как у `folders/{file_id}/delete` (V-045).

    Содержимое и имя в событии аудита — метаданные записи, байтов там нет никогда.
    После удаления файл не отдаётся ни `GET /files/{id}`, ни `…/content`, не виден в
    списках и в архивах папок — все чтения фильтруют `deleted_at is null`.
    """
    with core.pool.connection() as conn:
        result = files_store.remove(conn, who, file_id)
        core.audit(conn, "human", who.get("id"), "file.delete", "file_object", str(file_id),
                   after={"name": result["name"], "folder_links": result["folders_detached"],
                          "soft": True})
    return {"ok": True, **result}


@router.get("/files/{file_id}/content")
def file_content(file_id: int, who: dict = Depends(core.current)) -> StreamingResponse:
    """Байты файла для отправки в чат. Только владельцу, и только по проверке на запросе.

    Проверка владельца не кэшируется и не выводится из ролей: `file_for` спрашивает БД
    каждый раз, иначе смена владельца или удаление файла не действовали бы сразу.
    """
    with core.pool.connection() as conn:
        row, as_admin = files_store.file_for_viewer(conn, file_id, who)
        if row is None:
            raise ApiError(status.HTTP_404_NOT_FOUND, "Файл не найден.", code="file_not_found")
        _external_guard(row)
        restored = False
        if row.get("cold_at"):
            # файл лежит на холодном томе: возвращаем в бакет, иначе читать нечего
            try:
                restored = cold.restore(conn, file_id)
            except FileNotFoundError as exc:
                raise ApiError(status.HTTP_410_GONE, "Файл не найден ни в хранилище, ни в архиве.", code="file_cold_missing") from exc
        conn.execute("update file_object set last_access_at = now() where id = %s", (file_id,))
        core.audit(conn, "human", who["id"], "file.download", "file_object", str(file_id),
              after={"name": row["name"], "via": "chat", "size": row["size_bytes"],
                     "as_admin": as_admin, "restored": restored})

    body, mime, size = files_store.open_stream(row["object_key"])

    def chunks():
        while True:
            chunk = body.read(64 * 1024)
            if not chunk:
                break
            yield chunk

    return StreamingResponse(
        chunks(), media_type=mime,
        headers={"Content-Length": str(size),
                 "Content-Disposition": files_store.attachment_header(row["name"]),
                 "X-File-Id": str(file_id)})



@router.post("/files/{file_id}/link")
def file_link(file_id: int, who: dict = Depends(core.current)) -> dict:
    """Ссылка на файл на 15 минут — для того, что в чат не влезает (> 50 МБ)."""
    with core.pool.connection() as conn:
        row, as_admin = files_store.file_for_viewer(conn, file_id, who)
        if row is None:
            raise ApiError(status.HTTP_404_NOT_FOUND, "Файл не найден.", code="file_not_found")
        _external_guard(row)
        if not row["object_key"]:
            raise ApiError(status.HTTP_404_NOT_FOUND, "Файл не долетел до хранилища — загрузите заново.",
                       code="file_not_uploaded")
        if row.get("cold_at"):
            try:
                cold.restore(conn, file_id)
            except FileNotFoundError as exc:
                raise ApiError(status.HTTP_410_GONE, "Файл не найден ни в хранилище, ни в архиве.", code="file_cold_missing") from exc
        conn.execute("update file_object set last_access_at = now() where id = %s", (file_id,))
        url = files_store.presigned_url(row["object_key"], row["name"] or "file")
        core.audit(conn, "human", who["id"], "file.link", "file_object", str(file_id),
              after={"name": row["name"], "ttl": 900, "as_admin": as_admin})
    return {"ok": True, "url": url, "expires_in": 900,
            "name": row["name"], "size_bytes": row["size_bytes"]}



class FolderIn(core.ApiIn):
    """Наследуем ApiIn: NaN, NUL и перебор длины отбиваются общим контрактом входа."""

    name: str = Field(min_length=1, max_length=200)
    parent_id: int | None = None
    scope: Literal["shared", "personal"] = "shared"



class FolderRenameIn(core.ApiIn):
    name: str = Field(min_length=1, max_length=200)



@router.get("/folders")
def folders_tree(scope: Literal["shared", "personal"] = Query(default="shared"),
                 who: dict = Depends(core.current)) -> dict:
    """Дерево общих папок — по `can_read_shared`, личных — только владельцу (docs 205 §5.1)."""
    with core.pool.connection() as conn:
        try:
            rows = folders.tree(conn, scope, who)
        except folders.FolderError:
            raise
    return {"ok": True, "data": rows, "count": len(rows)}



@router.post("/folders")
def folders_create(body: FolderIn, who: dict = Depends(core.current)) -> dict:
    """Создать папку. Общие — admin и org, личные — сам участник (FR-K10)."""
    with core.pool.connection() as conn:
        try:
            row = folders.create(conn, who, body.name, body.scope, body.parent_id)
        except folders.FolderError:
            raise
        core.audit(conn, "human", who.get("id"), "folder.create", "folder", str(row["id"]),
              after={"name": row["name"], "path": row["path"], "scope": body.scope})
    return {"ok": True, **row}



@router.post("/folders/{folder_id}/rename")
def folders_rename(folder_id: int, body: FolderRenameIn,
                   who: dict = Depends(core.current)) -> dict:
    """Переименовать папку: путь поддерева пересчитывается, дети не повисают."""
    with core.pool.connection() as conn:
        try:
            result = folders.rename(conn, who, folder_id, body.name)
        except folders.FolderError:
            raise
        core.audit(conn, "human", who.get("id"), "folder.rename", "folder", str(folder_id),
              after=result)
    return {"ok": True, **result}



@router.post("/folders/{folder_id}/delete")
def folders_delete(folder_id: int, who: dict = Depends(core.current)) -> dict:
    """Закрыть папку. Файлы не удаляются — они остаются в «Без папки» (FR-M8)."""
    with core.pool.connection() as conn:
        try:
            result = folders.remove(conn, who, folder_id)
        except folders.FolderError:
            raise
        core.audit(conn, "human", who.get("id"), "folder.delete", "folder", str(folder_id),
              after=result)
    return {"ok": True, **result}



@router.post("/files/{file_id}/access/revoke")
def file_access_revoke(file_id: int, who: dict = Depends(core.current)) -> dict:
    """Отозвать доступ: владелец — всегда, админ — если владелец попросил."""
    with core.pool.connection() as conn:
        try:
            result = file_access.revoke(conn, who, file_id)
        except file_access.AccessError:
            raise
        core.audit(conn, "human", who.get("id"), "file.access.revoke", "file_object", str(file_id),
              after=result)
    return {"ok": True, **result}



@router.get("/files/{file_id}/access")
def file_access_list(file_id: int, who: dict = Depends(core.current)) -> dict:
    """Кто и зачем открывал доступ к файлу — видит владелец и админ."""
    with core.pool.connection() as conn:
        file_access.file_for_grants(conn, who, file_id)
        grants = file_access.grants_of(conn, file_id)
    return {"ok": True, "data": grants, "count": len(grants)}



class WebAppPresignIn(core.ApiIn):
    name: str = Field(min_length=1, max_length=200)
    mime: str = Field(default="application/octet-stream", max_length=120)
    size: int = Field(default=0, ge=0)
    folder_id: int | None = None


class WebAppCommitIn(core.ApiIn):
    object_key: str = Field(min_length=3, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    mime: str = Field(default="application/octet-stream", max_length=120)
    sha256: str | None = Field(default=None, max_length=64)
    folder_id: int | None = None
    description: str | None = Field(default=None, max_length=files_store.MAX_DESCRIPTION)


class WebAppLinkIn(core.ApiIn):
    """Ссылка на Drive: адрес обязателен, остальное — по желанию (docs 192 §6.3)."""

    url: str = Field(min_length=1, max_length=2000)
    name: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=files_store.MAX_DESCRIPTION)
    folder_id: int | None = None
    drive_path: str | None = Field(default=None, max_length=200)


class WebAppMetaIn(core.ApiIn):
    """Хотя бы одно поле — иначе правка пустая и её нечем записать в аудит (§6.4).

    У `description` нет `max_length`: длину проверяет домен (`files_store.update_meta`)
    и отвечает парой из §9 — 400 `file_description_too_long` со своим текстом. Ограничение
    pydantic отбило бы вход раньше обработчика и вернуло 422 `validation_failed`.
    """

    name: str | None = Field(default=None, max_length=200)
    description: str | None = None



@router.get("/webapp/files/list")
def webapp_files_list(who: dict = Depends(core.webapp_actor)) -> dict:
    core._webapp_require(who, "files.access")  # V-039 (в), V-152: файлы — admin, org, master и troupe (папки спектаклей)
    participant_id = int(who["id"])
    with core.pool.connection() as conn:
        rows = files_store.list_files(conn, participant_id, 100)
        used = files_store.used_bytes(conn, participant_id)
    return {"ok": True, "data": rows,
            "quota": {"used": used, "total": files_store.QUOTA_BYTES,
                      "left": max(files_store.QUOTA_BYTES - used, 0)}}



@router.post("/webapp/files/presign")
def webapp_files_presign(body: WebAppPresignIn,
                         who: dict = Depends(core.webapp_actor)) -> dict:
    """Ссылка на прямую загрузку в хранилище: браузер кладёт файл сам, минуя сервер.

    Тип проверяем сразу, до загрузки мегабайтов: если это видео или архив, человек узнает
    об этом мгновенно, а не после того, как телефон потратит трафик.
    """
    # Роли нужны проверке папки: `_webapp_require` отдаёт участника вместе с ними,
    # а сырой `who` из `webapp_actor` ролей не знает — тогда общая папка всегда 403.
    viewer = core._webapp_require(who, "files.access")  # V-039 (в), V-152: файлы — admin, org, master и troupe (папки спектаклей)
    participant_id = int(who["id"])
    try:
        files_store.detect_kind(body.name, body.mime, b"")
    except files_store.FileRejected:
        raise

    if body.size and body.size > files_store.MAX_MINIAPP_BYTES:
        limit_mb = files_store.MAX_MINIAPP_BYTES // (1024 * 1024)
        raise ApiError(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                       f"Файл больше {limit_mb} МБ — такой не приму.", code="file_too_large")
    with core.pool.connection() as conn:
        folder = _upload_folder(conn, body.folder_id, viewer)
        shared = folder is not None and folder["scope"] == "shared"
        left = (None if shared
                else files_store.QUOTA_BYTES - files_store.used_bytes(conn, participant_id))
    if left is not None and left <= 0:
        raise ApiError(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                       "Личное место закончилось: удалите что-нибудь.",
                       code="file_quota_exceeded")
    try:
        data = files_store.presign_put(participant_id, body.name, body.mime)
    except files_store.FileRejected:
        raise
    return {"ok": True, **data,
            "quota_left_mb": None if left is None else round(left / (1024 * 1024)),
            "folder": _folder_brief(folder)}



@router.post("/webapp/files/commit")
def webapp_files_commit(body: WebAppCommitIn,
                        who: dict = Depends(core.webapp_actor)) -> dict:
    """Подтвердить загрузку: проверить, что объект на месте, и записать файл в БД.

    Ключ обязан принадлежать человеку: иначе presigned-ссылка станет способом перезаписать
    чужой файл, подставив чужой ключ.
    """
    viewer = core._webapp_require(who, "files.access")  # V-039 (в), V-152: файлы — admin, org, master и troupe (папки спектаклей)
    participant_id = int(who["id"])
    prefix = f"p{participant_id}/"
    if not body.object_key.startswith(prefix) or "/" in body.object_key[len(prefix):]:
        raise ApiError(status.HTTP_403_FORBIDDEN, "Некорректный ключ загрузки.", code="file_key_foreign")

    # Всё в одной транзакции и под замком ключа: уборка брошенных загрузок (FR-K4, docs/197)
    # удаляет объект, если строки нет. Без замка между `head_of` и `save_committed` она
    # успела бы убрать байты, и человек получил бы строку на несуществующий файл.
    with core.pool.connection() as conn:
        _upload_folder(conn, body.folder_id, viewer)   # 404/403 до записи строки
        files_store.upload_lock(conn, body.object_key)
        head = files_store.head_of(body.object_key)
        if head is None:
            raise ApiError(status.HTTP_404_NOT_FOUND, files_store.UPLOAD_NOT_FINISHED,
                           code="file_not_uploaded")
        size, content_type = head
        if size <= 0:
            files_store.delete_object(body.object_key)
            raise ApiError(status.HTTP_400_BAD_REQUEST, "Файл пустой.", code="file_empty")
        if size > files_store.MAX_MINIAPP_BYTES:
            files_store.delete_object(body.object_key)
            raise ApiError(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Файл больше допустимого — не принял.", code="file_too_large")

        head16 = files_store.head_bytes(body.object_key)
        try:
            saved = files_store.save_committed(
                conn, participant_id, body.name, body.mime or content_type,
                size, body.sha256, body.object_key, head16,
                folder_id=body.folder_id, description=body.description)
        except files_store.FileRejected:
            raise
        core.audit(conn, "human", participant_id, "file.upload", "file_object", str(saved.id),
              after={"name": saved.name, "kind": saved.kind, "size": saved.size_bytes,
                     "via": "webapp", "duplicate": saved.duplicate,
                     "folder_id": saved.folder_id,
                     "description": bool(saved.description)})
    return {"ok": True, "file": {
        "id": saved.id, "name": saved.name, "kind": saved.kind,
        "kind_word": file_kind.kind_word(saved.kind, saved.name),
        "storage": saved.storage, "size_bytes": saved.size_bytes,
        "description": saved.description,
        "folder": saved.folder_path, "folder_id": saved.folder_id,
        "duration_sec": saved.duration_sec, "duplicate": saved.duplicate,
        "quota_left_mb": round(saved.quota_left / (1024 * 1024))}}


@router.post("/webapp/files/link")
def webapp_files_link(body: WebAppLinkIn, who: dict = Depends(core.webapp_actor)) -> dict:
    """Добавить ссылку на Google Drive отдельной записью (V-123, docs/development/192 §6.3).

    Байтов у нас нет: адрес разбирается без сетевых запросов, `size_bytes`, `sha256` и
    `drive_mime` остаются пустыми. Папка Drive принимается как отдельная запись с
    `kind='folder'`. Ссылка обязана лежать в папке (V-157): порядок проверок —
    `files.access` → разбор URL → `folder_required` → папка и `can_write` (§5.3).
    """
    viewer = core._webapp_require(who, "files.access")
    files_store.parse_drive_url(body.url)             # сначала адрес, потом папка
    if body.folder_id is None:
        raise ApiError(status.HTTP_400_BAD_REQUEST,
                       "Ссылка на Drive должна лежать в папке: выберите личную или общую.",
                       code="folder_required")
    with core.pool.connection() as conn:
        _upload_folder(conn, body.folder_id, viewer)
        try:
            row = files_store.link_drive(
                conn, viewer, body.url, name=body.name, description=body.description,
                folder_id=body.folder_id, drive_path=body.drive_path)
        except files_store.FileRejected:
            raise
        revived = bool(row.pop("revived", False))
        core.audit(conn, "human", viewer["id"], "file.drive_link", "file_object",
                   str(row["id"]),
                   after={"name": row["name"], "drive_url": row["drive_url"],
                          "is_folder": row["kind"] == "folder",
                          "folder_id": row["folder_id"], "revived": revived})
    return {"ok": True, "file": row}


@router.post("/webapp/files/{file_id}/meta")
def webapp_file_meta(file_id: int, body: WebAppMetaIn,
                     who: dict = Depends(core.webapp_actor)) -> dict:
    """Название и описание файла — только владелец (V-124, docs/development/192 §6.4).

    Чужой и несуществующий файл отвечают одинаково — 404 (`FR-K8`). Аудит `file.meta`
    несёт `before`/`after` только по изменённым полям: пустая правка не пишет события.
    """
    viewer = core._webapp_require(who, "files.access")
    if body.name is None and body.description is None:
        raise ApiError(status.HTTP_400_BAD_REQUEST,
                       "Нужно название или описание — иначе менять нечего.",
                       code="file_meta_empty")
    with core.pool.connection() as conn:
        try:
            row = files_store.update_meta(
                conn, viewer, file_id, name=body.name, description=body.description,
                touch_name=body.name is not None,
                touch_description=body.description is not None)
        except files_store.FileRejected:
            raise
        if row["after"]:
            core.audit(conn, "human", viewer["id"], "file.meta", "file_object", str(file_id),
                       before=row["before"], after={**row["after"], "via": "webapp"})
    return {"ok": True, "id": row["id"], "name": row["name"],
            "description": row["description"], "kind": row["kind"],
            "kind_word": row["kind_word"]}


@router.get("/webapp/files/search")
def webapp_files_search(who: dict = Depends(core.webapp_actor),
                        q: str = Query(default="", max_length=200),
                        folder: str = Query(default="", max_length=200),
                        kind: str = Query(default="", max_length=40),
                        storage: str = Query(default="", max_length=20),
                        limit: int = Query(default=100, ge=1, le=200)) -> dict:
    """Поиск: имя, папка, тип, место (docs/development/192 §6.6, FR-K17).

    Пустой результат — `data: []` и `count: 0`; текст «Ничего не нашлось» рисует экран.
    Неизвестное слово типа — 400 `kind_unknown`: это вход ручки, а не ошибка программиста.
    """
    viewer = core._webapp_require(who, "files.access")
    word = (kind or "").strip()
    if word and word not in file_kind.KIND_WORDS:
        raise ApiError(status.HTTP_400_BAD_REQUEST,
                       "Такого типа в фильтре нет: документ, текст, картинка, аудио.",
                       code="kind_unknown")
    place = (storage or "").strip()
    if place and place not in ("garage", "drive"):
        raise ApiError(status.HTTP_400_BAD_REQUEST,
                       "Такого места нет: garage или drive.", code="storage_unknown")
    with core.pool.connection() as conn:
        rows = files_store.search_files(conn, viewer, q=q, folder=folder, kind=word,
                                        storage=place, limit=limit)
    return {"ok": True, "data": rows, "count": len(rows),
            "query": {"q": " ".join(q.split()), "folder": " ".join(folder.split()),
                      "kind": word, "storage": place}}



@router.delete("/webapp/files/{file_id}")
def webapp_file_delete(file_id: int, who: dict = Depends(core.webapp_actor)) -> dict:
    """Удалить свой файл с экрана: тот же `files_store.remove`, что у `DELETE /files/{id}`.

    Право входа — `files.access`; кого именно пускает удаление, решает домен: только
    владелец, чужой личный файл отвечает 404. Кнопка «Удалить» на экране показывается
    всегда, когда список файлов открыт: он и так содержит лишь свои файлы.
    """
    viewer = core._webapp_require(who, "files.access")
    with core.pool.connection() as conn:
        result = files_store.remove(conn, viewer, file_id)
        core.audit(conn, "human", viewer.get("id"), "file.delete", "file_object", str(file_id),
                   after={"name": result["name"], "folder_links": result["folders_detached"],
                          "soft": True, "via": "webapp"})
    return {"ok": True, **result}


class FolderOrderIn(core.ApiIn):
    file_ids: list[int] = Field(default_factory=list, max_length=500)



class FileToFolderIn(core.ApiIn):
    folder_id: int | None = None



def _folder_readable(conn, folder: dict, who: dict) -> None:
    """Пускать ли в папку на чтение: своя личная — да, чужая — 404; закрытая общая — 403.

    Общую папку без `files.write` видно только по `folders.can_read_shared` (папки
    спектаклей и их контейнеры); чужая личная по-прежнему не подтверждает существование
    (FR-K8). docs/development/205 §4.4.
    """
    if folder["scope"] == "shared":
        if not folders.can_read_shared(conn, who, folder):
            raise ApiError(status.HTTP_403_FORBIDDEN, "Эта папка закрыта.",
                           code="folder_forbidden")
        return
    if int(folder["participant_id"] or 0) != int(who.get("id") or 0):
        raise ApiError(status.HTTP_404_NOT_FOUND, "Папка не найдена.", code="folder_not_found")



def _folder_or_404(conn, folder_id: int) -> dict:
    try:
        return folders.get(conn, folder_id)
    except folders.FolderError:
        raise



@router.get("/folders/{folder_id}/files")
def folder_files(folder_id: int, who: dict = Depends(core.current)) -> dict:
    """Содержимое папки в порядке воспроизведения: `position`, затем числовой префикс."""
    with core.pool.connection() as conn:
        folder = _folder_or_404(conn, folder_id)
        _folder_readable(conn, folder, who)
        items = files_store.folder_files(conn, folder_id)
    for item in items:
        item.pop("object_key", None)          # ключ в хранилище наружу не отдаём
    return {"ok": True, "folder": {key: folder[key] for key in
                                  ("id", "name", "path", "scope", "project_id")},
            "data": items, "count": len(items)}



@router.post("/folders/{folder_id}/order")
def folder_order(folder_id: int, body: FolderOrderIn,
                 who: dict = Depends(core.current)) -> dict:
    """Порядок треков перетаскиванием. Меняет только папку — файлы не трогает."""
    with core.pool.connection() as conn:
        result = folders.set_order(conn, who, folder_id, body.file_ids)
        core.audit(conn, "human", who.get("id"), "folder.order", "folder", str(folder_id),
              after={"file_ids": body.file_ids[:50], "updated": result["updated"]})
    return {"ok": True, "updated": result["updated"]}



@router.post("/files/{file_id}/folder")
def file_to_folder(file_id: int, body: FileToFolderIn,
                   who: dict = Depends(core.current)) -> dict:
    """Положить свой файл в папку (или вынуть из всех, если folder_id не задан)."""
    with core.pool.connection() as conn:
        row, _as_admin = files_store.file_for_viewer(conn, file_id, who)
        if row is None or int(row["participant_id"] or 0) != int(who.get("id") or 0):
            raise ApiError(status.HTTP_404_NOT_FOUND, "Файл не найден.", code="file_not_found")
        if body.folder_id is None:
            conn.execute("delete from file_folder where file_id = %s", (file_id,))
            return {"ok": True, "folder_id": None}
        folder = _folder_or_404(conn, body.folder_id)
        if not folders.can_write(conn, who, folder):
            raise ApiError(status.HTTP_403_FORBIDDEN, "В эту папку класть нельзя.", code="folder_forbidden")
        conn.execute("delete from file_folder where file_id = %s", (file_id,))
        files_store.add_to_folder(conn, file_id, int(body.folder_id))
        core.audit(conn, "human", who.get("id"), "file.move", "file_object", str(file_id),
              after={"folder_id": body.folder_id, "path": folder["path"]})
    return {"ok": True, "folder_id": body.folder_id, "path": folder["path"]}



@router.get("/folders/{folder_id}/zip")
def folder_zip(folder_id: int, who: dict = Depends(core.current)):
    """Архив папки целиком: порядок внутри — как на экране (FR-M6)."""
    with core.pool.connection() as conn:
        folder = _folder_or_404(conn, folder_id)
        _folder_readable(conn, folder, who)
        handle, skipped = files_store.stream_folder_zip(conn, folder,
                                                        max_bytes=core.ZIP_MAX_BYTES)
        core.audit(conn, "human", who.get("id"), "folder.zip", "folder", str(folder_id),
              after={"path": folder["path"], "skipped": skipped[:20]})
    size = files_store.stream_zip_size(handle)
    name = files_store.folder_zip_name(folder)

    def chunks():
        try:
            while True:
                chunk = handle.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            handle.close()

    return StreamingResponse(
        chunks(), media_type="application/zip",
        headers={"Content-Length": str(size),
                 "Content-Disposition": files_store.attachment_header(name)})



def _webapp_folder(conn, folder_id: int, who: dict) -> dict:
    folder = _folder_or_404(conn, folder_id)
    _folder_readable(conn, folder, who)
    return folder



@router.get("/webapp/folder/{folder_id}/files")
def webapp_folder_files(folder_id: int, who: dict = Depends(core.webapp_actor)) -> dict:
    """Треки папки с готовыми ссылками на прослушивание (по 15 минут каждая).

    Флаги приходят с сервера (docs/development/205 §5.1): папка несёт `can_write` и
    `can_manage`, каждый файл — `owner`, `can_edit`, `can_delete`. Экран решает по ним,
    а не пересчитывает роли сам.
    """
    viewer = core._webapp_require(who, "files.access")
    with core.pool.connection() as conn:
        folder = _webapp_folder(conn, folder_id, viewer)
        items = files_store.folder_files(conn, folder_id)
        owner_ids = _file_owners(conn, items)
        can_write = folders.can_write(conn, viewer, folder)
        can_manage = folders.can_manage(viewer, folder)
    me = int(viewer.get("id") or 0)
    org_shared = (folder["scope"] == "shared"
                  and "org" in folders.roles_of(viewer)
                  and folders.has_cap(viewer, "files.write"))
    for item in items:
        key = item.pop("object_key", None)
        own = owner_ids.get(int(item["id"]), 0) == me
        item["owner"] = own
        item["can_edit"] = own or org_shared
        item["can_delete"] = own or org_shared
        if item.get("storage") == "drive":
            # Ссылке подпись не нужна: ключа нет, а открывать её надо в Drive (§6.7).
            item["url"] = ""
            item["open_url"] = item.get("drive_url") or ""
        else:
            item["url"] = files_store.presigned_url(key, item["name"] or "track") if key else ""
            item["open_url"] = ""
    return {"ok": True,
            "folder": {"id": folder["id"], "path": folder["path"], "scope": folder["scope"],
                       "can_write": can_write, "can_manage": can_manage},
            "data": items, "count": len(items)}


def _file_owners(conn, items: list[dict]) -> dict[int, int]:
    """Владельцы файлов папки: один запрос, чтобы не звать `can_edit_file` на каждый."""
    ids = [int(item["id"]) for item in items]
    if not ids:
        return {}
    rows = conn.execute("select id, participant_id from file_object where id = any(%s)",
                        (ids,)).fetchall()
    return {int(row["id"]): int(row["participant_id"] or 0) for row in rows}



@router.post("/webapp/folder/{folder_id}/order")
def webapp_folder_order(folder_id: int, body: FolderOrderIn,
                        who: dict = Depends(core.webapp_actor)) -> dict:
    """Порядок задаёт владелец папки; доска объявлений для всех остальных — только чтение."""
    viewer = core._webapp_require(who, "files.access")
    with core.pool.connection() as conn:
        result = folders.set_order(conn, viewer, folder_id, body.file_ids)
        core.audit(conn, "human", viewer.get("id"), "folder.order", "folder", str(folder_id),
              after={"updated": result["updated"], "via": "webapp"})
    return {"ok": True, "updated": result["updated"]}



class TagIn(core.ApiIn):
    title: str = Field(min_length=1, max_length=60)



class FileTagsIn(core.ApiIn):
    tag_ids: list[int] = Field(default_factory=list, max_length=20)



@router.get("/tags")
def tags_list(who: dict = Depends(core.current)) -> dict:
    """Словарь тегов: утверждённые — всем, свои черновики — автору и админу."""
    with core.pool.connection() as conn:
        rows = tags.list_tags(conn, who)
    return {"ok": True, "data": rows, "count": len(rows)}



@router.post("/tags")
def tags_create(body: TagIn, who: dict = Depends(core.current)) -> dict:
    """Новый тег: у админа сразу утверждён, у остальных — черновик на утверждение."""
    with core.pool.connection() as conn:
        try:
            row = tags.create_tag(conn, who, body.title)
        except tags.TagError:
            raise
        if row.get("created"):
            core.audit(conn, "human", who.get("id"), "tag.create", "tag", str(row["id"]),
                  after={"title": row["title"], "status": row["status"]})
    return {"ok": True, **row}



@router.post("/tags/{tag_id}/approve")
def tags_approve(tag_id: int, who: dict = Depends(core.current)) -> dict:
    """Утвердить тег: только админ, кнопкой или командой в боте."""
    with core.pool.connection() as conn:
        try:
            row = tags.approve_tag(conn, who, tag_id)
        except tags.TagError:
            raise
        core.audit(conn, "human", who.get("id"), "tag.approve", "tag", str(tag_id),
              after={"title": row["title"]})
    return {"ok": True, **row}



@router.get("/files/{file_id}/tags")
def file_tags(file_id: int, who: dict = Depends(core.current)) -> dict:
    with core.pool.connection() as conn:
        row, _as_admin = files_store.file_for_viewer(conn, file_id, who)
        if row is None:
            raise ApiError(status.HTTP_404_NOT_FOUND, "Файл не найден.", code="file_not_found")
        rows = tags.tags_of(conn, file_id)
    return {"ok": True, "data": rows, "count": len(rows)}



@router.post("/files/{file_id}/tags")
def file_tags_set(file_id: int, body: FileTagsIn, who: dict = Depends(core.current)) -> dict:
    """Полная замена тегов файла. Чужой черновик прицепить нельзя."""
    with core.pool.connection() as conn:
        row, _as_admin = files_store.file_for_viewer(conn, file_id, who)
        if row is None or int(row["participant_id"] or 0) != int(who.get("id") or 0):
            raise ApiError(status.HTTP_404_NOT_FOUND, "Файл не найден.", code="file_not_found")
        try:
            rows = tags.set_file_tags(conn, who, file_id, body.tag_ids)
        except tags.TagError:
            raise
        core.audit(conn, "human", who.get("id"), "file.tags", "file_object", str(file_id),
              after={"tag_ids": body.tag_ids})
    return {"ok": True, "data": rows, "count": len(rows)}


# --- экран «Файлы»: папки, доступ, теги (Ш-08) -------------------------------
#
# Ф2, Ф3 и Ф4 жили только в чате: у доступа и тега экран не имел входа, а rename,
# delete и order вызывал лишь тест — то есть маршруты были сиротами. Здесь у каждого
# действия появляется вход на экране, и он идёт в тот же обработчик, что и чат:
# `file_access`, `tags` и `folders`. Право на вход — `files.access` (V-039 (в)): экран
# открыт admin, org и master, а кого именно пускает действие, решает сам домен
# (`folders` — admin и org, `tags` и `file_access` — только admin) и отвечает словами.

class WebAppAccessIn(core.ApiIn):
    """Причина обязательна: доступ без причины — это «админ видит всё» с лишним шагом."""

    reason: str = Field(min_length=3, max_length=500)
    ttl_hours: int = Field(default=file_access.DEFAULT_TTL_HOURS, ge=1, le=file_access.MAX_TTL_HOURS)


@router.get("/webapp/folders")
def webapp_folders_tree(scope: Literal["shared", "personal"] = Query(default="shared"),
                        who: dict = Depends(core.webapp_actor)) -> dict:
    """Дерево папок на экране — тот же `folders.tree`, что отдаёт чат."""
    viewer = core._webapp_require(who, "files.access")
    with core.pool.connection() as conn:
        rows = folders.tree(conn, scope, viewer)
    return {"ok": True, "data": rows, "count": len(rows)}


@router.get("/webapp/files/{file_id}/view")
def webapp_file_view(file_id: int, who: dict = Depends(core.webapp_actor)) -> dict:
    """Ссылка на просмотр одного файла для экрана `/webapp/file?id=N` (А3).

    До этой ручки «Файлы» умели только загружать и удалять: картинку и pdf в
    Mini App открыть было нельзя, а в папке pdf уходил в `<audio src>` — человек
    «слушал» ноты (docs/development/150 §1). Здесь один вид ссылки на все виды
    файлов: подпись `inline` на 15 минут, ключ объекта наружу не отдаётся.

    Кто видит файл, решает `files_store.file_for_reader`: свой файл, файл общей
    папки, админ с активным грантом. Чужой закрытый и несуществующий отвечают
    одинаково — 404 (FR-K8).

    Каждый просмотр пишется в аудит как `file.view` (FR-K9): по нему видно, кто
    и когда открывал файл, и открывал ли его админ по гранту (`as_admin`).
    Холодный файл возвращается в горячий бакет до выдачи ссылки; нет холодной
    копии — 410, а не пустая ссылка.
    """
    reader = core._webapp_require(who, "files.access")  # V-039 (в), V-152: файлы — admin, org, master и troupe (папки спектаклей)
    with core.pool.connection() as conn:
        row, as_admin = files_store.file_for_reader(conn, file_id, reader)
        if row is None:
            raise ApiError(status.HTTP_404_NOT_FOUND, "Файл не найден.",
                           code="file_not_found")
        if row.get("storage") == "drive":
            # Ссылке подпись не нужна и вредна: ключа нет, `cold.restore` нечего
            # возвращать, `last_access_at` — отметка нашего объекта, а не Drive (§6.8).
            core.audit(conn, "human", who["id"], "file.view", "file_object", str(file_id),
                       after={"name": row["name"], "kind": row["kind"], "via": "webapp",
                              "external": True})
            return {"ok": True, "id": file_id, "type": "external", "name": row["name"],
                    "kind": row["kind"],
                    "kind_word": file_kind.kind_word(row["kind"], row["name"]),
                    "description": row.get("description"),
                    "open_url": row.get("drive_url"), "drive_path": row.get("drive_path"),
                    "folder": row.get("folder"), "size_bytes": None, "as_admin": False,
                    "owner": int(row["participant_id"] or 0) == int(who["id"])}
        if not row["object_key"]:
            raise ApiError(status.HTTP_404_NOT_FOUND,
                           "Файл не долетел до хранилища — загрузите заново.",
                           code="file_not_uploaded")
        restored = False
        if row.get("cold_at"):
            try:
                restored = cold.restore(conn, file_id)
            except FileNotFoundError as exc:
                raise ApiError(status.HTTP_410_GONE,
                               "Файл не найден ни в хранилище, ни в архиве.",
                               code="file_cold_missing") from exc
        conn.execute("update file_object set last_access_at = now() where id = %s", (file_id,))
        url = files_store.presigned_view_url(row["object_key"], ttl=files_store.PRESIGN_TTL)
        core.audit(conn, "human", who["id"], "file.view", "file_object", str(file_id),
                   after={"name": row["name"], "kind": row["kind"], "via": "webapp",
                          "as_admin": as_admin})
    return {"ok": True, "id": file_id, "type": "garage",
            "url": url, "expires_in": files_store.PRESIGN_TTL,
            "kind": row["kind"], "kind_word": file_kind.kind_word(row["kind"], row["name"]),
            "description": row.get("description"), "name": row["name"], "mime": row["mime"],
            "size_bytes": row["size_bytes"],
            # `extension` держит точку ради Content-Disposition («file» + ext);
            # наружу расширение уходит без неё: `png`, а не `.png` (§3.1).
            "ext": files_store.extension(row["name"]).lstrip("."),
            "folder": row.get("folder"), "as_admin": as_admin, "cold_restored": restored,
            "owner": int(row["participant_id"] or 0) == int(who["id"])}


@router.get("/webapp/files/{file_id}/link")
def webapp_file_link(file_id: int, who: dict = Depends(core.webapp_actor)) -> dict:
    """Ссылка на скачивание одного файла для Mini App (Б2, V-052/V-053).

    Человеку нужен один файл, а не архив папки: экран берёт здесь свежую подпись
    на каждое нажатие «Скачать» и отдаёт её браузеру через `tg.openLink`
    (`window.open` вне Telegram). Байты файла через наш сервер не идут — иначе
    `openLink` шёл бы без `Authorization`, а `fetch → blob → a.click()` даёт
    чёрный экран в WKWebView (docs/development/151 §2.3–2.4).

    Подпись `presigned_url` несёт `ResponseContentDisposition: attachment`
    (`files_store.attachment_header`), поэтому браузер скачивает файл, а не
    открывает его. Ключ объекта наружу не отдаётся, ссылка живёт 15 минут.

    Права те же, что у просмотра: `files_store.file_for_reader` — свой файл,
    файл общей папки, админ с активным грантом. Чужой личный и несуществующий
    отвечают одинаково — 404 (FR-K8). Холодный файл возвращается в горячий бакет
    до выдачи ссылки; нет холодной копии — 410.

    Аудит `file.download` с `via: "webapp"` пишется на каждый 200. Честно: это
    выдача ссылки, а не факт получения байтов — скачивание происходит уже на
    домене хранилища (так же устроен `file.view`).
    """
    reader = core._webapp_require(who, "files.access")  # V-039 (в), V-152: файлы — admin, org, master и troupe (папки спектаклей)
    with core.pool.connection() as conn:
        row, as_admin = files_store.file_for_reader(conn, file_id, reader)
        if row is None:
            raise ApiError(status.HTTP_404_NOT_FOUND, "Файл не найден.",
                           code="file_not_found")
        _external_guard(row)
        if not row["object_key"]:
            raise ApiError(status.HTTP_404_NOT_FOUND,
                           "Файл не долетел до хранилища — загрузите заново.",
                           code="file_not_uploaded")
        restored = False
        if row.get("cold_at"):
            try:
                restored = cold.restore(conn, file_id)
            except FileNotFoundError as exc:
                raise ApiError(status.HTTP_410_GONE,
                               "Файл не найден ни в хранилище, ни в архиве.",
                               code="file_cold_missing") from exc
        conn.execute("update file_object set last_access_at = now() where id = %s", (file_id,))
        url = files_store.presigned_url(row["object_key"], row["name"] or "file",
                                        ttl=files_store.PRESIGN_TTL)
        core.audit(conn, "human", who["id"], "file.download", "file_object", str(file_id),
                   after={"name": row["name"], "via": "webapp", "size": row["size_bytes"],
                          "as_admin": as_admin, "restored": restored})
    return {"ok": True, "url": url, "expires_in": files_store.PRESIGN_TTL,
            "name": row["name"], "size_bytes": row["size_bytes"]}


@router.post("/webapp/folders")
def webapp_folders_create(body: FolderIn, who: dict = Depends(core.webapp_actor)) -> dict:
    """Создать папку с экрана: обработчик тот же, что у `/folders` в чате."""
    viewer = core._webapp_require(who, "files.access")
    with core.pool.connection() as conn:
        row = folders.create(conn, viewer, body.name, body.scope, body.parent_id)
        core.audit(conn, "human", viewer.get("id"), "folder.create", "folder", str(row["id"]),
              after={"name": row["name"], "path": row["path"], "scope": body.scope,
                     "via": "webapp"})
    return {"ok": True, **row}


@router.post("/webapp/folders/{folder_id}/rename")
def webapp_folders_rename(folder_id: int, body: FolderRenameIn,
                          who: dict = Depends(core.webapp_actor)) -> dict:
    """Переименовать папку с экрана; поддерево пересчитывается тем же кодом, что в чате."""
    viewer = core._webapp_require(who, "files.access")
    with core.pool.connection() as conn:
        result = folders.rename(conn, viewer, folder_id, body.name)
        core.audit(conn, "human", viewer.get("id"), "folder.rename", "folder", str(folder_id),
              after={**result, "via": "webapp"})
    return {"ok": True, **result}


@router.post("/webapp/folders/{folder_id}/delete")
def webapp_folders_delete(folder_id: int, who: dict = Depends(core.webapp_actor)) -> dict:
    """Закрыть папку с экрана. Файлы остаются в «Без папки» (FR-M8)."""
    viewer = core._webapp_require(who, "files.access")
    with core.pool.connection() as conn:
        result = folders.remove(conn, viewer, folder_id)
        core.audit(conn, "human", viewer.get("id"), "folder.delete", "folder", str(folder_id),
              after={**result, "via": "webapp"})
    return {"ok": True, **result}


@router.post("/webapp/files/{file_id}/access")
def webapp_file_access_grant(file_id: int, body: WebAppAccessIn,
                             who: dict = Depends(core.webapp_actor)) -> dict:
    """Открыть доступ к личному файлу с экрана — тот же `file_access.request`, что у `/access`."""
    viewer = core._webapp_require(who, "files.access")
    with core.pool.connection() as conn:
        result = file_access.request(conn, viewer, file_id, body.reason, body.ttl_hours)
        core.audit(conn, "human", viewer.get("id"), "file.access.grant", "file_object",
              str(file_id),
              after={"reason": body.reason, "ttl_hours": result["ttl_hours"],
                     "owner_id": result["owner_id"], "via": "webapp"})
    return {"ok": True, **result}


@router.post("/webapp/files/{file_id}/access/revoke")
def webapp_file_access_revoke(file_id: int, who: dict = Depends(core.webapp_actor)) -> dict:
    """Отозвать доступ с экрана — тот же `file_access.revoke`, что у `/revoke` в чате."""
    viewer = core._webapp_require(who, "files.access")
    with core.pool.connection() as conn:
        result = file_access.revoke(conn, viewer, file_id)
        core.audit(conn, "human", viewer.get("id"), "file.access.revoke", "file_object",
              str(file_id), after={**result, "via": "webapp"})
    return {"ok": True, **result}


@router.get("/webapp/files/{file_id}/access")
def webapp_file_access_list(file_id: int, who: dict = Depends(core.webapp_actor)) -> dict:
    """Кто открывал доступ к файлу — на экране, по тем же правилам, что в чате.

    История доступов — не «данные раздела»: её читает владелец и админ, а не всякий,
    кому открыт раздел. Проверка та же, что у `GET /files/{id}/access` — общий
    `file_access.file_for_grants`; иначе org и master перебором `file_id` читали бы
    причину и срок доступа к чужим личным файлам (OWASP API1:2023).
    """
    viewer = core._webapp_require(who, "files.access")
    with core.pool.connection() as conn:
        file_access.file_for_grants(conn, viewer, file_id)
        grants = file_access.grants_of(conn, file_id)
    return {"ok": True, "data": grants, "count": len(grants)}


@router.get("/webapp/tags/pending")
def webapp_tags_pending(who: dict = Depends(core.webapp_actor)) -> dict:
    """Черновики тегов, ждущие утверждения: словарь экрана — тот же, что в чате."""
    viewer = core._webapp_require(who, "files.access")
    with core.pool.connection() as conn:
        rows = [row for row in tags.list_tags(conn, viewer) if row["status"] != "approved"]
    return {"ok": True, "data": rows, "count": len(rows)}


@router.post("/webapp/tags/{tag_id}/approve")
def webapp_tags_approve(tag_id: int, who: dict = Depends(core.webapp_actor)) -> dict:
    """Утвердить тег с экрана. Право то же, что у `/тег-ок`: только администратор."""
    viewer = core._webapp_require(who, "files.access")
    with core.pool.connection() as conn:
        row = tags.approve_tag(conn, viewer, tag_id)
        core.audit(conn, "human", viewer.get("id"), "tag.approve", "tag", str(tag_id),
              after={"title": row["title"], "via": "webapp"})
    return {"ok": True, **row}

