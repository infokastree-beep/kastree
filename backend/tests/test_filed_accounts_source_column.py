"""Revision p1q2r3s4t5 widens the comparative source check."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db import SyncSessionLocal, set_rls_org_id
from app.services.schema_revision import code_heads
from tests.test_prior_year_comparatives import _open_year

_MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "p1q2r3s4t5_filed_accounts_comparative_source.py"
)
_ALLOWED = (
    "product1_tb",
    "first_period",
    "manual",
    "final_snapshot",
    "filed_accounts",
)


def test_migration_only_widens_the_source_check() -> None:
    source = _MIGRATION.read_text()
    executable = source.split('"""', 2)[-1]
    assert 'revision: str = "p1q2r3s4t5"' in source
    assert 'down_revision: Union[str, None] = "o1p2q3r4s5"' in source
    assert "filed_accounts" in source
    for value in ("product1_tb", "first_period", "manual", "final_snapshot"):
        assert value in source
    assert "ADD COLUMN" not in source
    assert "DROP COLUMN" not in source
    assert "findraft_table_privileges.sql" in source
    assert "GRANT ALL" not in executable
    assert "def downgrade()" in source
    assert "'product1_tb', 'first_period', 'manual', 'final_snapshot'" in source


def test_code_head_is_the_filed_accounts_revision() -> None:
    assert code_heads() == ("p1q2r3s4t5",)


@pytest.mark.asyncio
async def test_constraint_accepts_known_sources_and_rejects_others(
    api_client: AsyncClient,
    provisioned_org: dict[str, object],
) -> None:
    year_end_id, _headers, _company = await _open_year(api_client, provisioned_org)
    org_id = provisioned_org["org_id"]
    assert isinstance(org_id, uuid.UUID)
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        clause = session.execute(
            text(
                """
                SELECT check_clause
                FROM information_schema.check_constraints
                WHERE constraint_schema = 'public'
                  AND constraint_name = 'findraft_year_ends_comparative_source_check'
                """
            )
        ).scalar_one()
        compact = clause.replace(" ", "")
        for value in _ALLOWED:
            assert value in compact
            session.execute(
                text(
                    """
                    UPDATE findraft_year_ends
                       SET comparative_source = :source
                     WHERE id = :year_end
                    """
                ),
                {"source": value, "year_end": year_end_id},
            )
            session.flush()
        session.rollback()
    with SyncSessionLocal() as session:
        set_rls_org_id(session, org_id)
        with pytest.raises(IntegrityError):
            session.execute(
                text(
                    """
                    UPDATE findraft_year_ends
                       SET comparative_source = 'not_a_source'
                     WHERE id = :year_end
                    """
                ),
                {"year_end": year_end_id},
            )
            session.flush()
        session.rollback()
