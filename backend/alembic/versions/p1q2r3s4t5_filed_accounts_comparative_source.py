"""Allow filed_accounts as a comparative source. Existing values stay allowed.

Revision ID: p1q2r3s4t5
Revises: o1p2q3r4s5
Create Date: 2026-12-23

Widens findraft_year_ends_comparative_source_check. The four existing
values stay allowed, so code that writes only those values keeps working
against this schema. No column is added. Upgrade and downgrade reapply
least privilege. Neither grants ALL.
"""

from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "p1q2r3s4t5"
down_revision: Union[str, None] = "o1p2q3r4s5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PRIVILEGES = (
    Path(__file__).resolve().parents[2] / "scripts" / "findraft_table_privileges.sql"
)

_OLD_VALUES = "'product1_tb', 'first_period', 'manual', 'final_snapshot'"
_NEW_VALUES = (
    "'product1_tb', 'first_period', 'manual', 'final_snapshot', 'filed_accounts'"
)


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE findraft_year_ends
          DROP CONSTRAINT IF EXISTS findraft_year_ends_comparative_source_check
        """
    )
    op.execute(
        f"""
        ALTER TABLE findraft_year_ends
          ADD CONSTRAINT findraft_year_ends_comparative_source_check
          CHECK (
            comparative_source IS NULL
            OR comparative_source IN ({_NEW_VALUES})
          )
        """
    )
    op.execute(_PRIVILEGES.read_text())


def downgrade() -> None:
    op.execute(
        """
        UPDATE findraft_year_ends
           SET comparative_source = NULL
         WHERE comparative_source = 'filed_accounts'
        """
    )
    op.execute(
        """
        ALTER TABLE findraft_year_ends
          DROP CONSTRAINT IF EXISTS findraft_year_ends_comparative_source_check
        """
    )
    op.execute(
        f"""
        ALTER TABLE findraft_year_ends
          ADD CONSTRAINT findraft_year_ends_comparative_source_check
          CHECK (
            comparative_source IS NULL
            OR comparative_source IN ({_OLD_VALUES})
          )
        """
    )
    op.execute(_PRIVILEGES.read_text())
