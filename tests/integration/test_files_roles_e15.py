"""Ролевой доступ к файлам E15: матрица «роль × папка × действие» (V-152…V-157).

Проверено на живой схеме и по API (чат `/files/*`, `/folders/*` и Mini App `/webapp/...`):
труппа видит из общих папок только папки спектаклей (по `folder.project_id`, не по пути),
закрытая общая папка/файл отвечает 403 `folder_forbidden`/`file_forbidden`, а чужой личный
по-прежнему 404 (FR-K8); мастер пишет строго внутри папки спектакля (`folders.can_write`),
структурой общих папок не управляет; организатор правит и удаляет чужой файл в активной
общей папке (V-154), но не личный; ссылка на Drive без папки — 400 `folder_required` (V-157).

Обоснование: V-152…V-157, FR-K8, FR-K10, docs/development/205 §4–§9.
"""

from __future__ import annotations

import json
import uuid

import psycopg
import pytest

from tests.conftest import _test_dsn
from tests.integration.test_webapp_profile import BOT_TOKEN, init_data

ROOT_FILES = ("Хозяйство", "Соцсети", "Документы", "Спектакли")


# --- обвязка -----------------------------------------------------------------

def _webapp_headers(client, chat_id: int) -> dict:
    from app import core

    core.BOT_TOKEN = BOT_TOKEN
    answer = client.post("/webapp/auth", json={"init_data": init_data(chat_id)})
    assert answer.status_code == 200, answer.text
    return {"Authorization": f"Bearer {answer.json()['token']}"}


def _chat_headers(chat_id: int) -> dict:
    return {"Authorization": "Bearer test-token", "X-Actor-Chat-Id": str(chat_id)}


def _stub_upload(monkeypatch) -> None:
    """Подменяет хранилище: права папки проверяются до него, а запись — в БД."""
    from app import files_store

    def fake_presign(participant_id: int, name: str, mime: str) -> dict:
        return {"upload_url": "https://files.example.test/put", "object_key":
                f"p{participant_id}/{uuid.uuid4().hex}.png", "expires_in": 900}

    monkeypatch.setattr(files_store, "presign_put", fake_presign)
    monkeypatch.setattr(files_store, "head_of", lambda key: (128, "image/png"))
    monkeypatch.setattr(files_store, "head_bytes",
                        lambda key, size=16: b"\x89PNG\r\n\x1a\n" + b"0" * 8)


class _Signer:
    def generate_presigned_url(self, operation: str, Params: dict, ExpiresIn: int) -> str:
        return f"https://files.example.test/{Params['Key']}?X-Signature=test"


@pytest.fixture()
def signer(monkeypatch):
    from app import files_store

    monkeypatch.setattr(files_store, "public_client", lambda: _Signer())
    return None


def _add_person(conn, chat_id: int, role: str) -> int:
    pid = int(conn.execute(
        "insert into participant (tg_chat_id, display_name, person_key, role, status)"
        " values (%s,%s,%s,%s,'active') returning id",
        (chat_id, f"Человек {chat_id}", f"человек-{chat_id}", role)).fetchone()[0])
    conn.execute("insert into participant_role (participant_id, role) values (%s,%s)",
                 (pid, role))
    return pid


def _add_folder(conn, *, scope: str, path: str, participant_id: int | None = None,
                parent_id: int | None = None, deleted: bool = False) -> int:
    name = path.rsplit("/", 1)[-1]
    row = conn.execute(
        "insert into folder (scope, participant_id, parent_id, name, path, deleted_at)"
        " values (%s,%s,%s,%s,%s, case when %s then now() end) returning id",
        (scope, participant_id, parent_id, name, path, deleted)).fetchone()
    return int(row[0])


def _file(conn, participant_id: int, name: str, folder_id: int | None = None, *,
          scope: str = "personal", storage: str = "garage") -> int:
    key = f"p{participant_id}/{uuid.uuid4().hex}.png" if storage == "garage" else None
    file_id = int(conn.execute(
        "insert into file_object (participant_id, name, mime, size_bytes, scope,"
        " uploaded_via, object_key, bucket, kind, storage)"
        " values (%s,%s,'image/png',100,%s,'webapp',%s,%s,'image',%s) returning id",
        (participant_id, name, scope, key, "svoi-private" if key else None,
         storage)).fetchone()[0])
    if folder_id is not None:
        conn.execute("insert into file_folder (file_id, folder_id) values (%s,%s)",
                     (file_id, folder_id))
    return file_id


def _audit(file_id: int, action: str) -> list[dict]:
    with psycopg.connect(_test_dsn()) as conn:
        rows = conn.execute(
            "select actor_id, before, after from audit_event"
            " where entity_type = 'file_object' and entity_id = %s and action = %s"
            " order by id", (str(file_id), action)).fetchall()
    out = []
    for actor, before, after in rows:
        out.append({"actor_id": actor,
                    "before": before if isinstance(before, dict) else json.loads(before or "{}"),
                    "after": after if isinstance(after, dict) else json.loads(after or "{}")})
    return out


@pytest.fixture()
def world(client):
    """Студия: спектакль «Пурга» с подпапками, корни «Соцсети»/«Хозяйство», люди четырёх ролей."""
    chats = {"admin": 590101, "org": 590102, "master": 590103, "troupe": 590104,
             "stranger": 590105}
    with psycopg.connect(_test_dsn()) as conn:
        people = {role: {"chat": chat,
                         "id": _add_person(conn, chat,
                                           "troupe" if role == "stranger" else role)}
                  for role, chat in chats.items()}
        project_id = int(conn.execute(
            "insert into project (name, kind, status) values (%s,'show','active') returning id",
            (f"Пурга-{uuid.uuid4().hex[:6]}",)).fetchone()[0])
        folders = {}
        rows = conn.execute("select id, path from folder where deleted_at is null").fetchall()
        paths = {path: int(folder_id) for folder_id, path in rows}
        show_id = int(conn.execute(
            "select id from folder where project_id = %s", (project_id,)).fetchone()[0])
        show_path = next(path for path, folder_id in paths.items() if folder_id == show_id)
        folders["show_path"] = show_path
        folders["show"] = show_id
        for part in ("тексты", "партитуры", "заметки", "музыка", "шумы"):
            folders[part] = paths[f"{show_path}/{part}"]
        folders["spec_root"] = paths["Спектакли"]
        folders["soc"] = paths["Соцсети"]
        folders["hoz"] = paths["Хозяйство"]
        # «Прочее» рядом со спектаклями: без project_id и не предок спектакля — труппе не видно
        folders["other"] = _add_folder(conn, scope="shared", path="Спектакли/Прочее",
                                       parent_id=folders["spec_root"])
        folders["master_personal"] = _add_folder(
            conn, scope="personal", path="Личное мастера", participant_id=people["master"]["id"])
        folders["troupe_personal"] = _add_folder(
            conn, scope="personal", path="Личное труппы", participant_id=people["troupe"]["id"])
        folders["stranger_personal"] = _add_folder(
            conn, scope="personal", path="Личное постороннего",
            participant_id=people["stranger"]["id"])
        files = {
            "show": _file(conn, people["master"]["id"], "текст спектакля.png",
                          folders["тексты"], scope="shared"),
            "soc": _file(conn, people["admin"]["id"], "афиша соцсетей.png",
                         folders["soc"], scope="shared"),
            "master_personal": _file(conn, people["master"]["id"], "личное мастера.png"),
            "troupe_personal": _file(conn, people["troupe"]["id"], "моё труппы.png"),
        }
        conn.commit()
    return {"people": people, "folders": folders, "files": files}


# --- труппа: чтение ----------------------------------------------------------

def test_труппа_видит_в_дереве_только_папки_спектаклей(client, world):
    """V-152: дерево труппы — «Спектакли» и поддерево спектакля; флаги записи/управления false."""
    troupe = _webapp_headers(client, world["people"]["troupe"]["chat"])
    share = world["folders"]
    paths = {row["path"] for row in
             client.get("/webapp/folders?scope=shared", headers=troupe).json()["data"]}
    expected = {"Спектакли", share["show_path"],
                *[f"{share['show_path']}/{part}" for part in
                  ("тексты", "партитуры", "заметки", "музыка", "шумы")]}
    assert paths == expected, paths
    for forbidden in ("Соцсети", "Хозяйство", "Документы", "Спектакли/Прочее"):
        assert forbidden not in paths

    rows = client.get("/webapp/folders?scope=shared", headers=troupe).json()["data"]
    assert all(row["can_write"] is False and row["can_manage"] is False for row in rows)

    chat = client.get("/folders?scope=shared", headers=_chat_headers(
        world["people"]["troupe"]["chat"])).json()["data"]
    assert {row["path"] for row in chat} == expected, "чат и экран отдают разное дерево"

    admin = _webapp_headers(client, world["people"]["admin"]["chat"])
    admin_rows = client.get("/webapp/folders?scope=shared", headers=admin).json()["data"]
    admin_paths = {row["path"] for row in admin_rows}
    assert set(ROOT_FILES) <= admin_paths and "Спектакли/Прочее" in admin_paths
    assert all(row["can_write"] and row["can_manage"] for row in admin_rows)

    master = _webapp_headers(client, world["people"]["master"]["chat"])
    master_rows = {row["path"]: row for row in
                   client.get("/webapp/folders?scope=shared", headers=master).json()["data"]}
    assert set(ROOT_FILES) <= set(master_rows), "мастер с files.write видит все общие папки"
    assert all(row["can_manage"] is False for row in master_rows.values())
    for path, row in master_rows.items():
        inside_show = path.startswith(share["show_path"] + "/")
        assert row["can_write"] is inside_show, f"{path}: can_write={row['can_write']}"
    personal = client.get("/webapp/folders?scope=personal", headers=master).json()["data"]
    assert personal and all(row["can_write"] and row["can_manage"] for row in personal)


def test_труппа_открывает_папку_спектакля_и_получает_403_на_соцсети(client, world, signer):
    """Прямой запрос: папка спектакля — 200, «Соцсети» — 403, чужая личная — 404."""
    troupe = _webapp_headers(client, world["people"]["troupe"]["chat"])
    folders = world["folders"]

    opened = client.get(f"/webapp/folder/{folders['тексты']}/files", headers=troupe)
    assert opened.status_code == 200, opened.text
    body = opened.json()
    assert body["folder"]["can_write"] is False and body["folder"]["can_manage"] is False
    assert [item["id"] for item in body["data"]] == [world["files"]["show"]]
    item = body["data"][0]
    assert item["owner"] is False and item["can_edit"] is False and item["can_delete"] is False

    denied = client.get(f"/webapp/folder/{folders['soc']}/files", headers=troupe)
    assert denied.status_code == 403, denied.text
    assert denied.json()["code"] == "folder_forbidden"

    chat = _chat_headers(world["people"]["troupe"]["chat"])
    for path in (f"/folders/{folders['soc']}/files", f"/folders/{folders['soc']}/zip"):
        denied = client.get(path, headers=chat)
        assert denied.status_code == 403, f"{path}: {denied.status_code} {denied.text}"
        assert denied.json()["code"] == "folder_forbidden"
    assert client.get(f"/folders/{folders['тексты']}/files", headers=chat).status_code == 200

    personal = client.get(f"/webapp/folder/{folders['troupe_personal']}/files", headers=troupe)
    assert personal.status_code == 200, personal.text
    foreign = client.get(f"/webapp/folder/{folders['master_personal']}/files", headers=troupe)
    assert foreign.status_code == 404, foreign.text
    assert foreign.json()["code"] == "folder_not_found"


def test_труппа_видит_файл_спектакля_и_403_на_файле_соцсетей(client, world, signer):
    """Файл спектакля — 200, файл «Соцсетей» — 403 `file_forbidden`, чужой личный — 404."""
    troupe = _webapp_headers(client, world["people"]["troupe"]["chat"])
    chat = _chat_headers(world["people"]["troupe"]["chat"])
    files = world["files"]

    for path in (f"/webapp/files/{files['show']}/view", f"/webapp/files/{files['show']}/link"):
        answer = client.get(path, headers=troupe)
        assert answer.status_code == 200, f"{path}: {answer.text}"

    for path in (f"/webapp/files/{files['soc']}/view", f"/webapp/files/{files['soc']}/link"):
        denied = client.get(path, headers=troupe)
        assert denied.status_code == 403, f"{path}: {denied.text}"
        assert denied.json()["code"] == "file_forbidden"

    foreign = client.get(f"/webapp/files/{files['master_personal']}/view", headers=troupe)
    assert foreign.status_code == 404 and foreign.json()["code"] == "file_not_found"
    missing = client.get("/webapp/files/99999999/view", headers=troupe)
    assert missing.status_code == 404 and missing.json()["code"] == "file_not_found"

    from_chat = client.get(f"/files/{files['soc']}", headers=chat)
    assert from_chat.status_code == 403 and from_chat.json()["code"] == "file_forbidden"
    own = client.get(f"/files/{files['troupe_personal']}", headers=chat)
    assert own.status_code == 200, own.text


def test_труппа_ищет_только_видимое_и_видит_свои_файлы(client, world):
    """Поиск не показывает «Соцсети» и чужой личный; «Мои файлы» — только свои; строка есть."""
    troupe = _webapp_headers(client, world["people"]["troupe"]["chat"])
    files = world["files"]

    found = client.get("/webapp/files/search", params={"q": ""}, headers=troupe)
    assert found.status_code == 200, found.text
    names = {row["name"] for row in found.json()["data"]}
    assert "текст спектакля.png" in names
    assert "моё труппы.png" in names
    assert "афиша соцсетей.png" not in names
    assert "личное мастера.png" not in names

    listed = client.get("/webapp/files/list", headers=troupe)
    assert listed.status_code == 200, listed.text
    ids = {row["id"] for row in listed.json()["data"]}
    assert ids == {files["troupe_personal"]}

    token = client.post("/webapp/auth", json={
        "init_data": init_data(world["people"]["troupe"]["chat"])}).json()["token"]
    home = client.get("/webapp/home/data", headers={"Authorization": f"Bearer {token}"}).json()
    assert "/webapp/files" in [row["url"] for row in home["more"]["personal"]]


# --- труппа: запись в общие запрещена ---------------------------------------

def test_труппа_не_пишет_в_общие_папки(client, world, monkeypatch):
    """Нет `files.write`: presign, commit, link, перенос, структура — 403 и без новых строк."""
    _stub_upload(monkeypatch)
    troupe = _webapp_headers(client, world["people"]["troupe"]["chat"])
    chat = _chat_headers(world["people"]["troupe"]["chat"])
    pid = world["people"]["troupe"]["id"]
    folders = world["folders"]

    with psycopg.connect(_test_dsn()) as conn:
        before = conn.execute("select count(*) from file_object").fetchone()[0]

    presign = client.post("/webapp/files/presign",
                          json={"name": "кадр.png", "mime": "image/png", "size": 10,
                                "folder_id": folders["тексты"]}, headers=troupe)
    assert presign.status_code == 403, presign.text
    assert presign.json()["code"] == "folder_forbidden"

    commit = client.post("/webapp/files/commit",
                         json={"object_key": f"p{pid}/кадр.png", "name": "кадр.png",
                               "mime": "image/png", "folder_id": folders["тексты"]},
                         headers=troupe)
    assert commit.status_code == 403, commit.text
    assert commit.json()["code"] == "folder_forbidden"

    link = client.post("/webapp/files/link",
                       json={"url": "https://drive.google.com/file/d/trp0000001/view",
                             "folder_id": folders["тексты"]}, headers=troupe)
    assert link.status_code == 403, link.text
    assert link.json()["code"] == "folder_forbidden"

    move = client.post(f"/files/{world['files']['troupe_personal']}/folder",
                       json={"folder_id": folders["тексты"]}, headers=chat)
    assert move.status_code == 403, move.text
    assert move.json()["code"] == "folder_forbidden"

    created = client.post("/webapp/folders",
                          json={"name": "Новая общая", "scope": "shared"}, headers=troupe)
    assert created.status_code == 403 and created.json()["code"] == "folder_forbidden"
    renamed = client.post(f"/webapp/folders/{folders['тексты']}/rename",
                          json={"name": "чужое"}, headers=troupe)
    assert renamed.status_code == 403 and renamed.json()["code"] == "folder_forbidden"
    deleted = client.post(f"/webapp/folders/{folders['тексты']}/delete", headers=troupe)
    assert deleted.status_code == 403 and deleted.json()["code"] == "folder_forbidden"

    with psycopg.connect(_test_dsn()) as conn:
        after = conn.execute("select count(*) from file_object").fetchone()[0]
    assert after == before, "отказ записи в общую папку оставил строку file_object"

    own = client.post("/webapp/files/presign",
                      json={"name": "моё.png", "mime": "image/png", "size": 10,
                            "folder_id": folders["troupe_personal"]}, headers=troupe)
    assert own.status_code == 200, own.text
    assert own.json()["folder"]["scope"] == "personal"

    committed = client.post("/webapp/files/commit",
                            json={"object_key": f"p{pid}/{uuid.uuid4().hex}.png",
                                  "name": "моё 2.png", "mime": "image/png",
                                  "folder_id": folders["troupe_personal"]}, headers=troupe)
    assert committed.status_code == 200, committed.text
    assert committed.json()["file"]["folder_id"] == folders["troupe_personal"]


# --- мастер: запись строго внутри папки спектакля ----------------------------

def test_мастер_пишет_в_подпапку_спектакля_и_не_пишет_в_соцсети(client, world, monkeypatch):
    """V-153: presign/commit/link/порядок/перенос в подпапку спектакля — 200, вне её — 403."""
    _stub_upload(monkeypatch)
    master = _webapp_headers(client, world["people"]["master"]["chat"])
    chat = _chat_headers(world["people"]["master"]["chat"])
    pid = world["people"]["master"]["id"]
    folders = world["folders"]

    presign = client.post("/webapp/files/presign",
                          json={"name": "трек.png", "mime": "image/png", "size": 10,
                                "folder_id": folders["тексты"]}, headers=master)
    assert presign.status_code == 200, presign.text

    for wrong in (folders["soc"], folders["hoz"], folders["spec_root"], folders["show"]):
        denied = client.post("/webapp/files/presign",
                             json={"name": "трек.png", "mime": "image/png", "size": 10,
                                   "folder_id": wrong}, headers=master)
        assert denied.status_code == 403, f"folder {wrong}: {denied.text}"
        assert denied.json()["code"] == "folder_forbidden"

    with psycopg.connect(_test_dsn()) as conn:
        before = conn.execute("select count(*) from file_object").fetchone()[0]

    committed = client.post("/webapp/files/commit",
                            json={"object_key": f"p{pid}/{uuid.uuid4().hex}.png",
                                  "name": "мастер-текст.png", "mime": "image/png",
                                  "folder_id": folders["тексты"]}, headers=master)
    assert committed.status_code == 200, committed.text
    file_id = committed.json()["file"]["id"]
    assert committed.json()["file"]["folder"] == f"{folders['show_path']}/тексты"
    with psycopg.connect(_test_dsn()) as conn:
        stored = conn.execute("select scope from file_object where id = %s",
                              (file_id,)).fetchone()
        linked = conn.execute("select folder_id from file_folder where file_id = %s",
                              (file_id,)).fetchall()
    assert stored[0] == "shared"
    assert [int(row[0]) for row in linked] == [folders["тексты"]]

    denied_commit = client.post("/webapp/files/commit",
                                json={"object_key": f"p{pid}/{uuid.uuid4().hex}.png",
                                      "name": "чужое.png", "mime": "image/png",
                                      "folder_id": folders["soc"]}, headers=master)
    assert denied_commit.status_code == 403, denied_commit.text
    assert denied_commit.json()["code"] == "folder_forbidden"
    with psycopg.connect(_test_dsn()) as conn:
        after = conn.execute("select count(*) from file_object").fetchone()[0]
    assert after == before + 1, "отказ commit оставил лишнюю строку"

    linked_ok = client.post("/webapp/files/link",
                            json={"url": "https://drive.google.com/file/d/mst0000001/view",
                                  "folder_id": folders["заметки"]}, headers=master)
    assert linked_ok.status_code == 200, linked_ok.text
    assert linked_ok.json()["file"]["folder_id"] == folders["заметки"]
    linked_no = client.post("/webapp/files/link",
                            json={"url": "https://drive.google.com/file/d/mst0000002/view",
                                  "folder_id": folders["soc"]}, headers=master)
    assert linked_no.status_code == 403 and linked_no.json()["code"] == "folder_forbidden"

    order_ok = client.post(f"/webapp/folder/{folders['тексты']}/order",
                           json={"file_ids": [file_id]}, headers=master)
    assert order_ok.status_code == 200, order_ok.text
    order_no = client.post(f"/webapp/folder/{folders['soc']}/order",
                           json={"file_ids": []}, headers=master)
    assert order_no.status_code == 403 and order_no.json()["code"] == "folder_forbidden"

    for path, body in ((f"/webapp/folders/{folders['тексты']}/rename", {"name": "чужое"}),
                       (f"/webapp/folders/{folders['тексты']}/delete", None),
                       ("/webapp/folders", {"name": "Новая общая", "scope": "shared"})):
        denied = client.post(path, json=body, headers=master) if body is not None \
            else client.post(path, headers=master)
        assert denied.status_code == 403, f"{path}: {denied.text}"
        assert denied.json()["code"] == "folder_forbidden"

    move_ok = client.post(f"/files/{world['files']['master_personal']}/folder",
                          json={"folder_id": folders["тексты"]}, headers=chat)
    assert move_ok.status_code == 200, move_ok.text
    move_no = client.post(f"/files/{world['files']['master_personal']}/folder",
                          json={"folder_id": folders["soc"]}, headers=chat)
    assert move_no.status_code == 403 and move_no.json()["code"] == "folder_forbidden"


# --- организатор: чужой файл в общей папке (V-154) ---------------------------

def test_организатор_правит_и_удаляет_чужой_файл_в_общей_папке(client, world, signer):
    """V-154: org с files.write меняет имя/описание и удаляет любой файл общей папки."""
    org = _webapp_headers(client, world["people"]["org"]["chat"])
    master_pid = world["people"]["master"]["id"]
    with psycopg.connect(_test_dsn()) as conn:
        file_id = _file(conn, master_pid, "чужой в спектакле.png",
                        world["folders"]["тексты"], scope="shared")
        conn.commit()

    meta = client.post(f"/webapp/files/{file_id}/meta",
                       json={"name": "переименовал организатор.png",
                             "description": "общая правка"}, headers=org)
    assert meta.status_code == 200, meta.text
    assert meta.json()["name"] == "переименовал организатор.png"
    assert meta.json()["description"] == "общая правка"
    with psycopg.connect(_test_dsn()) as conn:
        stored = conn.execute("select name, description from file_object where id = %s",
                              (file_id,)).fetchone()
    assert tuple(stored) == ("переименовал организатор.png", "общая правка")

    events = _audit(file_id, "file.meta")
    assert len(events) == 1
    assert events[0]["actor_id"] == world["people"]["org"]["id"]
    assert events[0]["before"]["name"] == "чужой в спектакле.png"
    assert events[0]["after"]["name"] == "переименовал организатор.png"

    deleted = client.delete(f"/webapp/files/{file_id}", headers=org)
    assert deleted.status_code == 200, deleted.text
    with psycopg.connect(_test_dsn()) as conn:
        row = conn.execute("select deleted_at from file_object where id = %s",
                           (file_id,)).fetchone()
    assert row[0] is not None
    assert client.get(f"/webapp/files/{file_id}/view", headers=org).status_code == 404
    delete_events = _audit(file_id, "file.delete")
    assert len(delete_events) == 1
    assert delete_events[0]["actor_id"] == world["people"]["org"]["id"]


def test_чужой_файл_не_правит_никто_кроме_организатора_и_владельца(client, world):
    """Админ, мастер и труппа чужой файл не трогают; org не трогает личный файл мастера."""
    master_pid = world["people"]["master"]["id"]
    admin_pid = world["people"]["admin"]["id"]
    with psycopg.connect(_test_dsn()) as conn:
        in_shared = _file(conn, master_pid, "файл мастера в общей.png",
                          world["folders"]["тексты"], scope="shared")
        admin_shared = _file(conn, admin_pid, "файл админа в общей.png",
                             world["folders"]["тексты"], scope="shared")
        conn.commit()
    personal = world["files"]["master_personal"]

    admin = _webapp_headers(client, world["people"]["admin"]["chat"])
    master = _webapp_headers(client, world["people"]["master"]["chat"])
    org = _webapp_headers(client, world["people"]["org"]["chat"])
    troupe = _webapp_headers(client, world["people"]["troupe"]["chat"])

    for path, headers in ((f"/webapp/files/{in_shared}/meta", admin),
                          (f"/webapp/files/{in_shared}/meta", troupe),
                          (f"/webapp/files/{admin_shared}/meta", master),
                          (f"/webapp/files/{personal}/meta", org)):
        answer = client.post(path, json={"description": "чужое"}, headers=headers)
        assert answer.status_code == 404, f"{path}: {answer.status_code} {answer.text}"
        assert answer.json()["code"] == "file_not_found"

    for path, headers in ((f"/webapp/files/{in_shared}", admin),
                          (f"/webapp/files/{in_shared}", troupe),
                          (f"/webapp/files/{admin_shared}", master),
                          (f"/webapp/files/{personal}", org)):
        answer = client.delete(path, headers=headers)
        assert answer.status_code == 404, f"{path}: {answer.status_code} {answer.text}"



def test_организатор_правит_свой_файл_всегда(client, world):
    """Правило «своё можно всегда» не сломано: org правит и удаляет свой личный файл."""
    org_pid = world["people"]["org"]["id"]
    with psycopg.connect(_test_dsn()) as conn:
        own_id = _file(conn, org_pid, "своё организатора.png")
        conn.commit()
    org = _webapp_headers(client, world["people"]["org"]["chat"])
    meta = client.post(f"/webapp/files/{own_id}/meta",
                       json={"description": "своё"}, headers=org)
    assert meta.status_code == 200, meta.text
    assert client.delete(f"/webapp/files/{own_id}", headers=org).status_code == 200


# --- ссылка на Drive без папки (V-157) ---------------------------------------

def test_ссылка_на_drive_без_папки_отказ_400(client, world):
    """V-157: ссылка без `folder_id` — 400 `folder_required`; порядок проверок — адрес раньше папки."""
    org = _webapp_headers(client, world["people"]["org"]["chat"])
    with psycopg.connect(_test_dsn()) as conn:
        before = conn.execute("select count(*) from file_object").fetchone()[0]

    url = "https://drive.google.com/file/d/nofolder001/view"
    for payload in ({"url": url}, {"url": url, "folder_id": None}):
        denied = client.post("/webapp/files/link", json=payload, headers=org)
        assert denied.status_code == 400, denied.text
        assert denied.json()["code"] == "folder_required"
        assert "папке" in denied.json()["detail"]
    with psycopg.connect(_test_dsn()) as conn:
        after = conn.execute("select count(*) from file_object").fetchone()[0]
    assert after == before, "отказ без папки создал строку file_object"

    for bad_url, code in (
            ("http://drive.google.com/file/d/nofolder002/view", "link_not_https"),
            ("https://example.com/file/d/nofolder003", "link_host_not_allowed"),
            ("https://drive.google.com/", "link_not_parsed")):
        answer = client.post("/webapp/files/link", json={"url": bad_url}, headers=org)
        assert answer.status_code == 400 and answer.json()["code"] == code, answer.text

    missing = client.post("/webapp/files/link",
                          json={"url": "https://drive.google.com/file/d/nofolder004/view",
                                "folder_id": 999_999}, headers=org)
    assert missing.status_code == 404 and missing.json()["code"] == "folder_not_found"

    foreign = client.post("/webapp/files/link",
                          json={"url": "https://drive.google.com/file/d/nofolder005/view",
                                "folder_id": world["folders"]["stranger_personal"]},
                          headers=org)
    assert foreign.status_code == 403 and foreign.json()["code"] == "folder_forbidden"

    org_pid = world["people"]["org"]["id"]
    with psycopg.connect(_test_dsn()) as conn:
        org_folder = _add_folder(conn, scope="personal", path="Личное организатора",
                                 participant_id=org_pid)
        conn.commit()
    personal = client.post("/webapp/files/link",
                           json={"url": "https://drive.google.com/file/d/nofolder006/view",
                                 "folder_id": org_folder}, headers=org)
    assert personal.status_code == 200, personal.text
    assert personal.json()["file"]["folder_id"] == org_folder
    with psycopg.connect(_test_dsn()) as conn:
        scope = conn.execute("select scope from file_object where id = %s",
                             (personal.json()["file"]["id"],)).fetchone()[0]
    assert scope == "personal"

    master = _webapp_headers(client, world["people"]["master"]["chat"])
    shared = client.post("/webapp/files/link",
                         json={"url": "https://drive.google.com/file/d/nofolder007/view",
                               "folder_id": world["folders"]["тексты"]}, headers=master)
    assert shared.status_code == 200, shared.text
    assert shared.json()["file"]["folder_id"] == world["folders"]["тексты"]
    with psycopg.connect(_test_dsn()) as conn:
        scope = conn.execute("select scope from file_object where id = %s",
                             (shared.json()["file"]["id"],)).fetchone()[0]
    assert scope == "shared"


def test_старая_ссылка_без_папки_видна_только_автору(client, world, signer):
    """Старые ссылки без папки не трогаем: видны автору, чужим — нет (docs 205 §8)."""
    master_pid = world["people"]["master"]["id"]
    with psycopg.connect(_test_dsn()) as conn:
        old_id = int(conn.execute(
            "insert into file_object (participant_id, name, scope, uploaded_via,"
            " drive_file_id, drive_url, storage, kind)"
            " values (%s,'старая ссылка','personal','human_drive',"
            " 'oldnofolder01','https://drive.google.com/file/d/oldnofolder01/view',"
            " 'drive','text') returning id", (master_pid,)).fetchone()[0])
        conn.commit()

    master = _webapp_headers(client, world["people"]["master"]["chat"])
    troupe = _webapp_headers(client, world["people"]["troupe"]["chat"])
    listed = client.get("/webapp/files/list", headers=master)
    assert old_id in {row["id"] for row in listed.json()["data"]}
    assert client.get(f"/webapp/files/{old_id}/view", headers=master).status_code == 200
    assert client.get(f"/webapp/files/{old_id}/view", headers=troupe).status_code == 404
    search = client.get("/webapp/files/search", params={"q": "старая"}, headers=troupe)
    assert all(row["id"] != old_id for row in search.json()["data"])


# --- старые данные и гранты --------------------------------------------------

def test_старый_грант_и_личная_папка_мастера_работают(client, world, signer):
    """Грант `file_access`, выданный до 078, открывает админу личный файл; своё у мастера — как было."""
    master_pid = world["people"]["master"]["id"]
    file_id = world["files"]["master_personal"]
    admin = _webapp_headers(client, world["people"]["admin"]["chat"])
    master = _webapp_headers(client, world["people"]["master"]["chat"])

    closed = client.get(f"/webapp/files/{file_id}/view", headers=admin)
    assert closed.status_code == 404, closed.text
    grant = client.post(f"/admin/files/{file_id}/access", json={"reason": "сверка"},
                        headers=_chat_headers(world["people"]["admin"]["chat"]))
    assert grant.status_code == 200, grant.text
    opened = client.get(f"/webapp/files/{file_id}/view", headers=admin)
    assert opened.status_code == 200, opened.text
    assert opened.json()["as_admin"] is True

    # личный файл мастера: просмотр, правка и удаление своего работают без files.write
    with psycopg.connect(_test_dsn()) as conn:
        own_id = _file(conn, master_pid, "своё мастера.png")
        conn.commit()
    assert client.get(f"/webapp/files/{own_id}/view", headers=master).status_code == 200
    assert client.post(f"/webapp/files/{own_id}/meta", json={"description": "своё"},
                       headers=master).status_code == 200
    assert client.delete(f"/webapp/files/{own_id}", headers=master).status_code == 200


def test_файл_с_shared_без_активной_общей_папки_не_общий(client, world):
    """`scope='shared'` без связи с активной общей папкой общим не считается (docs 205 §8)."""
    master_pid = world["people"]["master"]["id"]
    with psycopg.connect(_test_dsn()) as conn:
        deleted_folder = _add_folder(conn, scope="shared", path="Закрытая",
                                     deleted=True)
        orphan = _file(conn, master_pid, "осиротевший.png", scope="shared")
        conn.execute("insert into file_folder (file_id, folder_id) values (%s,%s)",
                     (orphan, deleted_folder))
        conn.commit()

    troupe = _webapp_headers(client, world["people"]["troupe"]["chat"])
    org = _webapp_headers(client, world["people"]["org"]["chat"])
    assert client.get(f"/webapp/files/{orphan}/view", headers=troupe).status_code == 404
    assert client.post(f"/webapp/files/{orphan}/meta", json={"description": "нельзя"},
                       headers=org).status_code == 404
    assert client.delete(f"/webapp/files/{orphan}", headers=org).status_code == 404
