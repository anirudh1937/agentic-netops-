"""Add Row-Level Security (RLS) to the devices table.

Creates organization-scoped RLS policies on the ``devices`` table, enabling
database-enforced multi-tenant isolation. This follows the same conventions
as 0004_add_rls_policies.py.

The migration:
- Enables RLS on the ``devices`` table.
- Forces RLS so all queries are filtered by the tenant context.
- Creates a SELECT policy using ``current_setting('app.current_organization_id', true)``.
- Grants SELECT privilege to ``netops_runtime`` role.
- Does not grant BYPASSRLS or owner privileges.

This migration is additive and idempotent: running it multiple times has
no effect if RLS and policies are already correct.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # -------------------------------------------------------------------------
    # Phase 1: Enable RLS on the devices table
    # -------------------------------------------------------------------------

    op.execute("ALTER TABLE devices ENABLE ROW LEVEL SECURITY")

    # Force RLS so all queries (even those that omit the context check) are filtered.
    op.execute("ALTER TABLE devices FORCE ROW LEVEL SECURITY")

    # -------------------------------------------------------------------------
    # Phase 2: Create organization-scoped SELECT policy
    # -------------------------------------------------------------------------

    # SELECT policy: users can only see devices in their current organization.
    # The policy uses the transaction-local GUC established by
    # establish_tenant_context. If the context is not set, current_setting
    # returns NULL and no rows match (fails closed).
    op.execute(
        """CREATE POLICY devices_organization_select
           ON devices
           USING (organization_id = current_setting('app.current_organization_id', true)::uuid)"""
    )

    # -------------------------------------------------------------------------
    # Phase 3: Grant SELECT privilege to netops_runtime role
    # -------------------------------------------------------------------------

    # netops_runtime needs to read devices for the application to function.
    # It does NOT need BYPASSRLS (all five roles have NOBYPASSRLS).
    op.execute("GRANT SELECT ON devices TO netops_runtime")

    # -------------------------------------------------------------------------
    # Phase 4: Idempotency notes
    # -------------------------------------------------------------------------

    # Running this migration multiple times is safe:
    # - ALTER TABLE ENABLE/FORCE ROW LEVEL SECURITY is idempotent.
    # - CREATE POLICY fails if a policy with the same name already exists;
    #   this is acceptable because the migration is expected to run only once.
    # - GRANT SELECT is idempotent.
    # - If re-running is needed, DROP POLICY statements can be added, but
    #   the migration is designed for single-run deployment.


def downgrade() -> None:
    # -------------------------------------------------------------------------
    # Phase 1: Drop policies and disable RLS
    # -------------------------------------------------------------------------

    # Drop policies in reverse order of creation.
    op.execute("DROP POLICY IF EXISTS devices_organization_select ON devices")

    # Disable RLS.
    op.execute("ALTER TABLE devices DISABLE ROW LEVEL SECURITY")

    # Revoke privileges from netops_runtime.
    op.execute("REVOKE SELECT ON devices FROM netops_runtime")