"""Миграция 078: право `files.write` и возврат `files.access` роли `troupe` (V-152, V-156).

Проверяется на живой схеме, поднятой alembic-цепочкой из `db/init`: строка права
`files.write` с группой `content`, держатели прав (`files.access` — четыре роли,
`files.write` — admin/org/master), идемпотентность повторного прогона SQL и то, что
участник с ролью `troupe` получает `files.access` через `v_participant_capabilities`.

Обоснование: V-152, V-156, docs/development/205 §3, FR-K10.
"""

from __future__ import annotations

import pathlib

import psycopg

from tests.conftest import _test_dsn

ROOT = pathlib.Path(__file__).resolve().parents[2]
SQL_078 = ROOT / "db" / "init" / "078_files_roles.sql"


def _holders(capability: str) -> set[str]:
    with psycopg.connect(_test_dsn()) as conn:
        rows = conn.execute(
            "select role from rbac_role_capability where capability = %s",
            (capability,)).fetchall()
    return {row[0] for row in rows}


def test_право_files_write_есть_в_справочнике_и_выдано_трём_ролям(client):
    """`files.write` в `rbac_capability` (группа `content`), держатели — admin/org/master."""
    with psycopg.connect(_test_dsn()) as conn:
        row = conn.execute(
            "select title, grp from rbac_capability where code = 'files.write'").fetchone()
    assert row is not None, "строки files.write нет в rbac_capability"
    assert row[1] == "content"
    assert _holders("files.write") == {"admin", "org", "master"}


def test_files_access_выдан_четырём_ролям_включая_troupe(client):
    """V-152: `files.access` снова у труппы вместе с admin, org и master."""
    assert _holders("files.access") == {"admin", "org", "master", "troupe"}


def test_повторный_прогон_миграции_идемпотентен(client):
    """Повторный накат 078 не меняет число строк в обеих таблицах (on conflict do nothing)."""
    sql = SQL_078.read_text(encoding="utf-8")
    with psycopg.connect(_test_dsn(), autocommit=True) as conn:
        before = (
            conn.execute("select count(*) from rbac_capability").fetchone()[0],
            conn.execute("select count(*) from rbac_role_capability").fetchone()[0],
        )
        conn.execute(sql)
        conn.execute(sql)
        after = (
            conn.execute("select count(*) from rbac_capability").fetchone()[0],
            conn.execute("select count(*) from rbac_role_capability").fetchone()[0],
        )
    assert after == before


def test_труппа_получает_files_access_через_возможности(client):
    """Возможности считаются по `v_participant_capabilities`: у troupe есть `files.access`,
    а `files.write` — нет (V-152: писать в общие папки ей нельзя)."""
    with psycopg.connect(_test_dsn()) as conn:
        pid = conn.execute(
            "insert into participant (tg_chat_id, display_name, person_key, role, status)"
            " values (590001, 'Актёр Труппы', 'актер-труппы', 'troupe', 'active')"
            " returning id").fetchone()[0]
        conn.execute(
            "insert into participant_role (participant_id, role) values (%s, 'troupe')",
            (pid,))
        caps = {row[0] for row in conn.execute(
            "select capability from v_participant_capabilities where participant_id = %s",
            (pid,)).fetchall()}
        conn.commit()
    assert "files.access" in caps
    assert "files.write" not in caps
