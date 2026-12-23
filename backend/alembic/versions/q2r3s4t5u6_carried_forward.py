"""Nullable carried-forward record on a year end. Existing rows stay NULL.

Revision ID: q2r3s4t5u6
Revises: p1q2r3s4t5
Create Date: 2026-12-23

findraft_year_ends.carried_forward JSONB NULL. No server default. No
backfill. A null means this year end was not opened by roll-forward.
Upgrade and downgrade reapply least privilege. Neither grants ALL.
"""

from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "q2r3s4t5u6"
down_revision: Union[str, None] = "p1q2r3s4t5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PRIVILEGES = (
    Path(__file__).resolve().parents[2] / "scripts" / "findraft_table_privileges.sql"
)


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE findraft_year_ends
          ADD COLUMN carried_forward JSONB
        """
    )
    op.execute(_PRIVILEGES.read_text())


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE findraft_year_ends
          DROP COLUMN IF EXISTS carried_forward
        """
    )
    op.execute(_PRIVILEGES.read_text())
