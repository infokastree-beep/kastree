"""Revision q2r3s4t5u6 adds carried_forward. The reader maps it."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import text

from app.db import SyncSessionLocal
from app.services.schema_revision import code_heads
from findraft.models.year_end import YearEnd

_MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "q2r3s4t5u6_carried_forward.py"
)


def test_migration_adds_carried_forward_without_a_default() -> None:
    source = _MIGRATION.read_text()
    executable = source.split('"""', 2)[-1]
    assert 'revision: str = "q2r3s4t5u6"' in source
    assert 'down_revision: Union[str, None] = "p1q2r3s4t5"' in source
    assert "ADD COLUMN carried_forward JSONB" in source
    assert "DROP COLUMN IF EXISTS carried_forward" in source
    assert "findraft_table_privileges.sql" in source
    assert "GRANT ALL" not in executable
    assert "SET DEFAULT" not in source
    assert "carried_forward" in YearEnd.__table__.columns
    assert code_heads() == ("r3s4t5u6v7",)


def test_carried_forward_is_nullable_with_no_server_default() -> None:
    with SyncSessionLocal() as session:
        row = session.execute(
            text(
                """
                SELECT is_nullable, column_default, data_type
                  FROM information_schema.columns
                 WHERE table_schema = 'public'
                   AND table_name = 'findraft_year_ends'
                   AND column_name = 'carried_forward'
                """
            )
        ).one()
    assert row.is_nullable == "YES"
    assert row.column_default is None
    assert row.data_type == "jsonb"
