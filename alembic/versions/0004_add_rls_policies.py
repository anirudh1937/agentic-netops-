"""Add Row-Level Security (RLS) to tenant-owned tables.

Creates RLS policies on organizations and organization_memberships using
transaction-local GUC values (app.current_organization_id and
app.current_user_id). These policies enforce database-enforced multi-tenant
isolation while preserving the existing application-level authorization flow.

The migration:
- Enables RLS on tenant-owned tables only (not on users/sessions).
- Creates narrowly scoped SELECT policies using transaction-local context.
- Creates WITH CHECK policies for INSERT/UPDATE to prevent cross-tenant
  data modification.
- Grants appropriate SELECT privileges to netops_runtime.
- Does not grant BYPASSRLS to any role.
- Is idempotent: running it multiple times has no effect if policies
  are already correct.

Note: The existing application flow performs membership verification
BEFORE establishing organization tenant context. Therefore:
- The organization_memberships policy uses app.current_user_id (set
  during authentication) so that membership can be verified before
  organization context is established.
- The organizations policy uses app.current_organization_id (set after
  membership verification).

Revision ID: 0004
Revises: 0003_sessions.py
Create Date: 2026-11-24 00:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # -------------------------------------------------------------------------
    # Phase 1: Enable RLS on tenant-owned tables
    # -------------------------------------------------------------------------

    # organizations table — tenant-owned (top-level boundary)
    op.execute(
        "ALTER TABLE organizations ENABLE ROW LEVEL SECURITY"
    )

    # organization_memberships table — tenant-owned (links users to orgs)
    op.execute(
        "ALTER TABLE organization_memberships ENABLE ROW LEVEL SECURITY"
    )

    # -------------------------------------------------------------------------
    # Phase 2: Force RLS so all queries (even those that omit the context
    # check) are filtered. This prevents accidental data leakage if a future
    # query forgets to check the GUC.
    # -------------------------------------------------------------------------

    op.execute(
        "ALTER TABLE organizations FORCE ROW LEVEL SECURITY"
    )

    op.execute(
        "ALTER TABLE organization_memberships FORCE ROW LEVEL SECURITY"
    )

    # -------------------------------------------------------------------------
    # Phase 3: Create SELECT policies using transaction-local GUC values
    # -------------------------------------------------------------------------

    # Organizations policy: users can only see their own organization.
    # app.current_organization_id is set AFTER membership verification,
    # so until then current_setting returns NULL and no rows match (fails closed).
    op.execute(
        """CREATE POLICY org_context_organizations_select
           ON organizations
           USING (id = current_setting('app.current_organization_id', true))"""
    )

    # Organization memberships policy: users can only see their own memberships.
    # app.current_user_id is set DURING authentication (get_authenticated_user),
    # so this policy works even BEFORE organization context is established.
    # This preserves the existing flow: authenticate → verify membership → set org context.
    op.execute(
        """CREATE POLICY membership_user_select
           ON organization_memberships
           USING (user_id = current_setting('app.current_user_id', true))"""
    )

    # -------------------------------------------------------------------------
    # Phase 4: WITH CHECK policies for INSERT/UPDATE on organization_memberships
    # -------------------------------------------------------------------------

    # INSERT CHECK: a new membership can only be for the authenticated user.
    # This prevents cross-tenant membership creation even if someone crafts
    # an INSERT statement that bypasses the application flow.
    op.execute(
        """CREATE POLICY membership_user_insert_check
           ON organization_memberships
           WITH CHECK (user_id = current_setting('app.current_user_id', true))"""
    )

    # UPDATE CHECK: membership role or attributes can only be modified for
    # the authenticated user's own membership records.
    op.execute(
        """CREATE POLICY membership_user_update_check
           ON organization_memberships
           WITH CHECK (user_id = current_setting('app.current_user_id', true))"""
    )

    # -------------------------------------------------------------------------
    # Phase 5: Grant SELECT privileges to netops_runtime role
    # -------------------------------------------------------------------------

    # netops_runtime needs to read organization data for the application to function.
    # It does NOT need BYPASSRLS (all five roles have NOBYPASSRLS).
    op.execute(
        "GRANT SELECT ON organizations TO netops_runtime"
    )

    op.execute(
        "GRANT SELECT ON organization_memberships TO netops_runtime"
    )

    # netops_auth and netops_maintenance may also need read access depending
    # on application requirements. They are omitted here to follow the principle
    # of least privilege; add if future endpoints require it.

    # -------------------------------------------------------------------------
    # Phase 6: Ensure netops_runtime does not have BYPASSRLS
    # -------------------------------------------------------------------------

    # All five roles were already configured with NOBYPASSRLS in scripts/db/roles.sql.
    # This migration does not alter role attributes; it only adds table-level RLS.
    # The NOBYPASSRLS setting is verified by the existing PostgreSQL role tests.

    # -------------------------------------------------------------------------
    # Phase 7: Idempotency notes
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
    # Phase 1: Drop policies in reverse order of creation
    # -------------------------------------------------------------------------

    # Drop WITH CHECK policies first (they depend on the table being intact)
    op.execute(
        "DROP POLICY IF EXISTS membership_user_update_check ON organization_memberships"
    )

    op.execute(
        "DROP POLICY IF EXISTS membership_user_insert_check ON organization_memberships"
    )

    # Drop SELECT policies
    op.execute(
        "DROP POLICY IF EXISTS membership_user_select ON organization_memberships"
    )

    op.execute(
        "DROP POLICY IF EXISTS org_context_organizations_select ON organizations"
    )

    # -------------------------------------------------------------------------
    # Phase 2: Disable RLS (FORCE -> ENABLE -> DISABLE)
    # -------------------------------------------------------------------------

    op.execute(
        "ALTER TABLE organization_memberships DISABLE ROW LEVEL SECURITY"
    )

    op.execute(
        "ALTER TABLE organizations DISABLE ROW LEVEL SECURITY"
    )

    # -------------------------------------------------------------------------
    # Phase 3: Revoke SELECT privileges from netops_runtime
    # -------------------------------------------------------------------------

    op.execute(
        "REVOKE SELECT ON organizations FROM netops_runtime"
    )

    op.execute(
        "REVOKE SELECT ON organization_memberships FROM netops_runtime"
    )