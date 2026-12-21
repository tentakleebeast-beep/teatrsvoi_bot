"""db/init/078_files_roles.sql

Revision ID: 078_files_roles
Revises: 077_event_participant
Create Date: 2026-11-05

Обоснование: единственный источник схемы — db/init/*.sql (docs/reports/132).
Файл сформирован scripts/gen_alembic_revisions.py; руками не правится.
"""

from __future__ import annotations

from alembic import op

revision = "078_files_roles"
down_revision = "077_event_participant"
branch_labels = None
depends_on = None

SQL_FILE = "078_files_roles.sql"
SQL_SHA256 = "6fe41f704eec5a5bf1fc46cab27e78b2e7397a0563f652ab4a1b0dcd3d5d5bbe"


def upgrade() -> None:
    """Накат db/init/078_files_roles.sql целиком."""
    # Импорт внутри функции: `alembic heads/history` читают ревизии без env.py,
    # а путь к пакету `migrations` добавляет env.py от своего __file__, не от cwd.
    from migrations.sql import run_sql  # noqa: PLC0415

    run_sql(op, SQL_FILE, SQL_SHA256)


def downgrade() -> None:
    raise NotImplementedError(
        "откат схемы не поддерживается (решение 518): миграции аддитивные")
