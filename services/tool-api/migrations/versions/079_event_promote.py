"""db/init/079_event_promote.sql

Revision ID: 079_event_promote
Revises: 078_files_roles
Create Date: 2026-11-05

Обоснование: единственный источник схемы — db/init/*.sql (docs/reports/132).
Файл сформирован scripts/gen_alembic_revisions.py; руками не правится.
"""

from __future__ import annotations

from alembic import op

revision = "079_event_promote"
down_revision = "078_files_roles"
branch_labels = None
depends_on = None

SQL_FILE = "079_event_promote.sql"
SQL_SHA256 = "bd7c31c7a5c5dda89759cd215de600ed8177234517a60ec719871351815c133d"


def upgrade() -> None:
    """Накат db/init/079_event_promote.sql целиком."""
    # Импорт внутри функции: `alembic heads/history` читают ревизии без env.py,
    # а путь к пакету `migrations` добавляет env.py от своего __file__, не от cwd.
    from migrations.sql import run_sql  # noqa: PLC0415

    run_sql(op, SQL_FILE, SQL_SHA256)


def downgrade() -> None:
    raise NotImplementedError(
        "откат схемы не поддерживается (решение 518): миграции аддитивные")
