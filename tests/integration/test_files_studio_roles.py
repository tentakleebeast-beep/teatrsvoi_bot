"""Кто видит «Файлы студии»: admin, org, master и труппа — только папки спектаклей (V-152).

Решение владельца от 08.11.2026 (V-039 (в), docs/reports/74-questions.md) открыло раздел
admin, org и master по праву `files.access`. Решения V-152, V-153 и V-156 от 21.12.2026
(docs/development/205) вернули `files.access` роли `troupe` и ввели `files.write` на запись
в общие папки: право входа теперь у всех четырёх ролей, а видимость и запись решает домен.

Здесь проверяется поведение на живой схеме: одно право (`files.access`) открывает строку
«Личного» на «Ещё» и данные раздела, а роль без права (точечная отмена через
`participant_capability_override` с `allowed=false` — единственный оставшийся способ её
получить) читает отказ словами (принцип Б3).

Обоснование: V-152, V-153, V-156, V-039 (в), FR-K10, docs/development/205.
"""

from __future__ import annotations

import psycopg
import pytest

from tests.conftest import _test_dsn
from tests.integration.test_files_actions_screen import _file, _webapp_headers
from tests.integration.test_webapp_profile import init_data

ROLES = ("admin", "org", "master", "troupe")


def _chat_headers(chat_id: int) -> dict:
    """Вход в чат: тем же человеком, что и в Mini App, — чтобы сравнить два входа."""
    return {"Authorization": "Bearer test-token", "X-Actor-Chat-Id": str(chat_id)}


def _person(chat_id: int, role: str) -> None:
    """Вход человека с ролью: права считаются по `participant_role`, а не по колонке."""
    with psycopg.connect(_test_dsn()) as conn:
        conn.execute(
            "insert into participant (tg_chat_id, display_name, person_key, role, status)"
            " values (%s,%s,%s,%s,'active') on conflict (tg_chat_id) do nothing",
            (chat_id, f"Человек {chat_id}", f"человек-{chat_id}", role))
        conn.execute(
            "insert into participant_role (participant_id, role)"
            " select id, %s from participant where tg_chat_id = %s on conflict do nothing",
            (role, chat_id))
        conn.commit()


def _deny_files_access(chat_id: int) -> None:
    """Отобрать право у конкретного человека: роль остаётся, права нет (V-152, docs 205 §8)."""
    with psycopg.connect(_test_dsn()) as conn:
        conn.execute(
            "insert into participant_capability_override"
            " (participant_id, capability, allowed, reason)"
            " select id, 'files.access', false, 'тест: роль без права'"
            "   from participant where tg_chat_id = %s"
            " on conflict (participant_id, capability) do update set allowed = false",
            (chat_id,))
        conn.commit()


def _shared_folder(path: str) -> int:
    with psycopg.connect(_test_dsn()) as conn:
        row = conn.execute("select id from folder where scope = 'shared' and path = %s",
                           (path,)).fetchone()
    assert row is not None, f"нет общей папки {path}"
    return int(row[0])


def _into_shared(file_id: int, path: str) -> int:
    folder_id = _shared_folder(path)
    with psycopg.connect(_test_dsn()) as conn:
        conn.execute("insert into file_folder (file_id, folder_id) values (%s,%s)"
                     " on conflict do nothing", (file_id, folder_id))
        conn.execute("update file_object set scope = 'shared' where id = %s", (file_id,))
        conn.commit()
    return folder_id


@pytest.fixture()
def people(client):
    """Четыре роли: по человеку на каждую, со своим номером чата."""
    ids = {"admin": 559001, "org": 559002, "master": 559003, "troupe": 559004}
    for role, chat_id in ids.items():
        _person(chat_id, role)
    return ids


def test_право_выдано_четырём_ролям_а_запись_трём(client):
    """`files.access` — admin, org, master, troupe (V-152); `files.write` — admin, org, master."""
    with psycopg.connect(_test_dsn()) as conn:
        access = {row[0] for row in conn.execute(
            "select role from rbac_role_capability where capability = 'files.access'").fetchall()}
        write = {row[0] for row in conn.execute(
            "select role from rbac_role_capability where capability = 'files.write'").fetchall()}
        capability = conn.execute(
            "select grp from rbac_capability where code = 'files.write'").fetchone()
    assert access == {"admin", "org", "master", "troupe"}, access
    assert write == {"admin", "org", "master"}, write
    assert capability is not None and capability[0] == "content"


def test_раздел_открыт_четырём_ролям_и_закрыт_без_права(client, people):
    """Одно право — один ответ: 200 у всех четырёх ролей, 403 у человека без `files.access`."""
    for role, chat_id in people.items():
        headers = _webapp_headers(client, chat_id)
        listed = client.get("/webapp/files/list", headers=headers)
        assert listed.status_code == 200, f"{role}: {listed.text}"

    _person(559010, "troupe")
    _deny_files_access(559010)
    denied = client.get("/webapp/files/list", headers=_webapp_headers(client, 559010))
    assert denied.status_code == 403, denied.text
    assert denied.json()["code"] == "capability_required"


def test_строка_на_ещё_приходит_четырём_ролям(client, people):
    """Строку «Файлы студии» на «Ещё» отдаёт тот же реестр `SECTIONS` по тому же праву."""
    for role, chat_id in people.items():
        token = client.post("/webapp/auth",
                            json={"init_data": init_data(chat_id)}).json()["token"]
        body = client.get("/webapp/home/data",
                          headers={"Authorization": f"Bearer {token}"}).json()
        urls = [row["url"] for row in body["more"]["personal"]]
        assert "/webapp/files" in urls, f"{role}: строки файлов нет"

    _person(559011, "troupe")
    _deny_files_access(559011)
    token = client.post("/webapp/auth",
                        json={"init_data": init_data(559011)}).json()["token"]
    body = client.get("/webapp/home/data",
                      headers={"Authorization": f"Bearer {token}"}).json()
    urls = [row["url"] for row in body["more"]["personal"]]
    assert "/webapp/files" not in urls, "строка файлов без права"


def test_ссылка_на_просмотр_открыта_всем_с_правом(client, people, monkeypatch):
    """А3, К5: `/view` открыт всем с `files.access`; закрытый общий файл — 403 `file_forbidden`.

    Свой файл получает каждая из четырёх ролей (в т.ч. `troupe` — V-152), а файл в общей
    папке «Соцсети», закрытой для труппы, отвечает 403 с кодом, а не 404 и не пустым ответом.
    """
    from app import files_store

    class _Signer:
        def generate_presigned_url(self, operation: str, Params: dict, ExpiresIn: int) -> str:
            return f"https://files.example.test/{Params['Key']}?X-Amz-Signature=test"

    monkeypatch.setattr(files_store, "public_client", lambda: _Signer())
    for role, chat_id in people.items():
        file_id = _file(chat_id, f"файл {role}.pdf")
        response = client.get(f"/webapp/files/{file_id}/view",
                              headers=_webapp_headers(client, chat_id))
        assert response.status_code == 200, f"{role}: {response.text}"

    closed = _file(people["admin"], "афиша соцсетей.pdf")
    _into_shared(closed, "Соцсети")
    troupe = client.get(f"/webapp/files/{closed}/view",
                        headers=_webapp_headers(client, people["troupe"]))
    assert troupe.status_code == 403, troupe.text
    assert troupe.json()["code"] == "file_forbidden"


def test_история_доступов_видна_владельцу_и_админу_но_не_мастеру(client, people):
    """Право на раздел не открывает историю доступов к чужому личному файлу (FR-K9).

    Экранный маршрут обязан повторять канон `GET /files/{id}/access`: владелец — 200,
    админ с открытым доступом — 200, чужой закрытый файл — 404 (не 403, иначе перебором
    `file_id` видно, какие файлы существуют — OWASP API1:2023). После V-152 труппа право
    имеет, но чужой личный файл для неё по-прежнему неотличим от несуществующего.
    """
    owner_chat = people["org"]
    admin_chat = people["admin"]
    file_id = _file(owner_chat, "смета организатора.pdf")
    assert client.post(f"/admin/files/{file_id}/access",
                       json={"reason": "сверка сметы"}, headers=_chat_headers(admin_chat)
                       ).status_code == 200

    owner = client.get(f"/webapp/files/{file_id}/access",
                       headers=_webapp_headers(client, owner_chat))
    assert owner.status_code == 200 and owner.json()["count"] == 1

    admin = client.get(f"/webapp/files/{file_id}/access",
                       headers=_webapp_headers(client, admin_chat))
    assert admin.status_code == 200 and admin.json()["count"] == 1

    master = client.get(f"/webapp/files/{file_id}/access",
                        headers=_webapp_headers(client, people["master"]))
    assert master.status_code == 404, f"мастер прочитал историю чужого файла: {master.text}"
    assert master.json()["code"] == "file_not_found"

    missing = client.get("/webapp/files/99999999/access",
                         headers=_webapp_headers(client, people["master"]))
    assert missing.status_code == 404, "чужой и несуществующий файл отвечают по-разному"

    troupe = client.get(f"/webapp/files/{file_id}/access",
                        headers=_webapp_headers(client, people["troupe"]))
    assert troupe.status_code == 404, f"труппа прочитала историю чужого личного: {troupe.text}"
    assert troupe.json()["code"] == "file_not_found"


def test_история_доступов_к_общему_файлу_только_у_владельца_и_админа(client, people):
    """Общий файл виден всем с правом раздела, а история его доступов — нет: 403 (FR-K9)."""
    owner_chat, master_chat = people["org"], people["master"]
    file_id = _file(owner_chat, "общая афиша.pdf")
    _into_shared(file_id, "Спектакли")

    master = client.get(f"/webapp/files/{file_id}/access",
                        headers=_webapp_headers(client, master_chat))
    assert master.status_code == 403, f"мастер прочитал историю общего файла: {master.text}"
    assert master.json()["code"] == "access_forbidden"

    chat = client.get(f"/files/{file_id}/access", headers=_chat_headers(master_chat))
    assert chat.status_code == 403, "экран и чат отвечают по-разному"

    owner = client.get(f"/webapp/files/{file_id}/access",
                       headers=_webapp_headers(client, owner_chat))
    assert owner.status_code == 200
