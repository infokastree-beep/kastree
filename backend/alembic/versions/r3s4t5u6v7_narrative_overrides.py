"""Narrative overrides and append-only edit history for an open draft.

Revision ID: r3s4t5u6v7
Revises: q2r3s4t5u6
Create Date: 2026-12-23

Additive. Composite foreign keys keep org_id, company_id, and
draft_version_id on the same practice. History is append-only. A closed
draft refuses inserts and updates. Deleting a draft that has history is
restricted. Upgrade and downgrade reapply least privilege. Neither grants
ALL.
"""

from pathlib import Path
from typing import Sequence, Union

from alembic import op

revision: str = "r3s4t5u6v7"
down_revision: Union[str, None] = "q2r3s4t5u6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PRIVILEGES = (
    Path(__file__).resolve().parents[2] / "scripts" / "findraft_table_privileges.sql"
)

_POLICY = """
          USING (
            org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
          )
          WITH CHECK (
            org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid
          )
"""


def _rls(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY {table}_org_isolation
          ON {table}
          FOR ALL
          {_POLICY}
        """
    )


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE findraft_narrative_overrides (
          id UUID PRIMARY KEY,
          org_id UUID NOT NULL REFERENCES organisations (id) ON DELETE CASCADE,
          company_id UUID NOT NULL,
          draft_version_id UUID NOT NULL,
          section_id VARCHAR(80) NOT NULL,
          body TEXT NOT NULL,
          row_version INTEGER NOT NULL DEFAULT 1,
          updated_by_user_id UUID NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
          created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          CONSTRAINT findraft_narrative_overrides_section_key
            UNIQUE (draft_version_id, section_id),
          CONSTRAINT findraft_narrative_overrides_company_fk
            FOREIGN KEY (org_id, company_id)
            REFERENCES companies (org_id, id) ON DELETE CASCADE,
          CONSTRAINT findraft_narrative_overrides_draft_fk
            FOREIGN KEY (draft_version_id, org_id, company_id)
            REFERENCES findraft_draft_versions (id, org_id, company_id)
            ON DELETE RESTRICT,
          CONSTRAINT findraft_narrative_overrides_section_check
            CHECK (char_length(section_id) BETWEEN 1 AND 80),
          CONSTRAINT findraft_narrative_overrides_body_check
            CHECK (char_length(body) BETWEEN 1 AND 20000),
          CONSTRAINT findraft_narrative_overrides_row_version_check
            CHECK (row_version >= 1)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX idx_findraft_narrative_overrides_org_id
          ON findraft_narrative_overrides (org_id)
        """
    )
    op.execute(
        """
        CREATE INDEX idx_findraft_narrative_overrides_draft_id
          ON findraft_narrative_overrides (draft_version_id)
        """
    )
    op.execute(
        """
        CREATE TABLE findraft_narrative_history (
          id UUID PRIMARY KEY,
          org_id UUID NOT NULL REFERENCES organisations (id) ON DELETE CASCADE,
          company_id UUID NOT NULL,
          draft_version_id UUID NOT NULL,
          section_id VARCHAR(80) NOT NULL,
          action VARCHAR(16) NOT NULL,
          previous_text TEXT,
          new_text TEXT,
          changed_by_user_id UUID NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
          created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          CONSTRAINT findraft_narrative_history_company_fk
            FOREIGN KEY (org_id, company_id)
            REFERENCES companies (org_id, id) ON DELETE CASCADE,
          CONSTRAINT findraft_narrative_history_draft_fk
            FOREIGN KEY (draft_version_id, org_id, company_id)
            REFERENCES findraft_draft_versions (id, org_id, company_id)
            ON DELETE RESTRICT,
          CONSTRAINT findraft_narrative_history_section_check
            CHECK (char_length(section_id) BETWEEN 1 AND 80),
          CONSTRAINT findraft_narrative_history_action_check
            CHECK (action IN ('edit', 'reset')),
          CONSTRAINT findraft_narrative_history_previous_check
            CHECK (
              previous_text IS NULL
              OR char_length(previous_text) BETWEEN 1 AND 20000
            ),
          CONSTRAINT findraft_narrative_history_new_check
            CHECK (
              (
                action = 'edit'
                AND new_text IS NOT NULL
                AND char_length(new_text) BETWEEN 1 AND 20000
              )
              OR (action = 'reset' AND new_text IS NULL)
            )
        )
        """
    )
    op.execute(
        """
        CREATE INDEX idx_findraft_narrative_history_org_id
          ON findraft_narrative_history (org_id)
        """
    )
    op.execute(
        """
        CREATE INDEX idx_findraft_narrative_history_draft_id
          ON findraft_narrative_history (draft_version_id)
        """
    )
    _rls("findraft_narrative_overrides")
    _rls("findraft_narrative_history")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION findraft_narrative_draft_guard()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
          parent_status text;
          parent_frozen boolean;
          draft_id uuid;
        BEGIN
          IF TG_OP = 'DELETE' THEN
            draft_id := OLD.draft_version_id;
          ELSE
            draft_id := NEW.draft_version_id;
          END IF;
          SELECT status, is_frozen INTO parent_status, parent_frozen
          FROM findraft_draft_versions
          WHERE id = draft_id;
          IF parent_status IS NULL THEN
            RAISE EXCEPTION 'draft is missing; writes are refused';
          END IF;
          IF parent_status IN ('locked', 'final') THEN
            RAISE EXCEPTION 'draft is %; writes are refused', parent_status;
          END IF;
          IF parent_frozen THEN
            RAISE EXCEPTION 'draft is frozen; writes are refused';
          END IF;
          IF TG_OP = 'DELETE' THEN
            RETURN OLD;
          END IF;
          RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER findraft_narrative_overrides_draft_guard
        BEFORE INSERT OR UPDATE OR DELETE ON findraft_narrative_overrides
        FOR EACH ROW
        EXECUTE FUNCTION findraft_narrative_draft_guard();
        """
    )
    op.execute(
        """
        CREATE TRIGGER findraft_narrative_history_draft_guard
        BEFORE INSERT OR UPDATE ON findraft_narrative_history
        FOR EACH ROW
        EXECUTE FUNCTION findraft_narrative_draft_guard();
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION findraft_narrative_history_append_only()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
          RAISE EXCEPTION 'narrative history is append-only';
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER findraft_narrative_history_append_only
        BEFORE UPDATE OR DELETE ON findraft_narrative_history
        FOR EACH ROW
        EXECUTE FUNCTION findraft_narrative_history_append_only();
        """
    )
    op.execute(_PRIVILEGES.read_text())


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS findraft_narrative_history_append_only "
        "ON findraft_narrative_history"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS findraft_narrative_history_draft_guard "
        "ON findraft_narrative_history"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS findraft_narrative_overrides_draft_guard "
        "ON findraft_narrative_overrides"
    )
    op.execute("DROP FUNCTION IF EXISTS findraft_narrative_history_append_only()")
    op.execute("DROP FUNCTION IF EXISTS findraft_narrative_draft_guard()")
    op.execute("DROP TABLE IF EXISTS findraft_narrative_history")
    op.execute("DROP TABLE IF EXISTS findraft_narrative_overrides")
    op.execute(_PRIVILEGES.read_text())
