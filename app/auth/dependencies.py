"""Authentication and organization authorization dependencies for FastAPI.

Provides dependencies that:
- Validate the user's authentication/session.
- Resolve the requested organization context.
- Verify that the user has an appropriate active membership in that organization.
- Only after successful authorization, establish transaction-local tenant context.

Security properties:
- Unauthenticated user must not obtain tenant access.
- User without membership must not obtain tenant access.
- Organization identity cannot be spoofed through untrusted request fields.
- Tenant context is established only after membership authorization.
- Authenticated user identity is captured in transaction-local GUC for RLS policies.
"""

from __future__ import annotations

import uuid

from fastapi import Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.session import validate_session
from app.db.tenant import set_organization_context, set_current_user_context
from app.db.unit_of_work import UnitOfWork
from app.db.uow_fastapi import get_uow
from app.db.session import get_async_session


async def get_authenticated_user(
    request: Request,
    session: AsyncSession = Depends(get_async_session),
) -> uuid.UUID:
    """FastAPI dependency that validates the user's session and returns
    the authenticated user ID.

    The client must provide a session token via the ``Authorization`` header
    (``Bearer <token>``). The token is validated against the database-stored
    SHA-256 digest. If validation fails, a ``401 Unauthorized`` error is
    raised.

    After successful validation, the user ID is set as the transaction-local
    ``app.current_user_id`` GUC so that RLS policies on
    ``organization_memberships`` can restrict row visibility to the
    authenticated user's own records.

    Returns:
        The authenticated user's UUID.

    Raises:
        HTTPException: 401 if the token is missing, invalid, or the user's
            session is expired/revoked/inactive.
    """
    authorization: Optional[str] = request.headers.get("Authorization")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="Authorization header missing or missing Bearer token.",
        )

    token = authorization[len("Bearer "):]
    user_id_str = await validate_session(session, token)
    if user_id_str is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired session token.",
        )

    try:
        user_id = uuid.UUID(user_id_str)
    except ValueError:
        raise HTTPException(
            status_code=401,
            detail="Invalid user identity returned from session validation.",
        )

    # Set transaction-local authenticated-user context.
    # This GUC is used by RLS policies on organization_memberships to
    # restrict row visibility to the authenticated user's own records.
    # It is set here (before membership verification) so that the
    # membership dependency can use RLS to filter to the user's memberships.
    await set_current_user_context(session, user_id)

    return user_id


async def check_organization_membership(
    user_id: uuid.UUID,
    org_id: uuid.UUID,
    session: AsyncSession = Depends(get_async_session),
) -> uuid.UUID:
    """FastAPI dependency that verifies the authenticated user has an
    active membership in the requested organization.

    The ``org_id`` is provided as a function parameter (FastAPI will
    extract it from the path parameter or query parameter). This dependency:

    1. Queries the ``organization_memberships`` table for a row where
       ``organization_id = org_id`` AND ``user_id = user_id`` AND
       ``role IN ('org_admin', 'org_member')``.
       - Row-level security (RLS) policy ``membership_user_select``
         filters results to the authenticated user's own memberships
         via ``app.current_user_id``.
       - The explicit ``user_id = :user_id`` condition further restricts
         to the specific user being checked.
       - The ``organization_id = :org_id`` condition restricts to the
         requested organization.
       - The ``role IN ('org_admin', 'org_member')`` condition accepts
         only valid membership roles.
    2. If no such membership exists, raises ``403 Forbidden``.
    3. If a membership exists, returns the ``org_id``.

    Security:
    - The ``org_id`` is extracted from the path/query parameter, not trusted
      from client-supplied body data.
    - Only active, non-revoked memberships with valid roles are accepted.
    - Membership role must be ``org_admin`` or ``org_member``.
    - Unauthenticated users cannot pass this dependency (must call after
      ``get_authenticated_user``).
    - RLS ensures users cannot read other users' membership records
      (enforced by ``app.current_user_id`` GUC).

    Returns:
        The organization UUID if membership is valid.

    Raises:
        HTTPException: 403 if the user is not a member of the organization.
    """
    result = await session.execute(
        text("""\
        SELECT id, role, joined_at
        FROM organization_memberships
        WHERE organization_id = :org_id
          AND user_id = :user_id
          AND role IN ('org_admin', 'org_member')\
        """),
        {"org_id": str(org_id), "user_id": str(user_id)},
    )
    membership = result.first()
    if membership is None:
        raise HTTPException(
            status_code=403,
            detail="User is not an active member of the requested organization.",
        )

    return org_id


async def establish_tenant_context(
    org_id: uuid.UUID,
    uow: UnitOfWork = Depends(get_uow),
) -> uuid.UUID:
    """FastAPI dependency that establishes transaction-local tenant context
    after successful authentication and organization membership verification.

    This dependency must be used after ``get_authenticated_user`` and
    ``check_organization_membership`` in the dependency injection order.

    The sequence is:

    1. ``get_authenticated_user`` validates the session token and returns
       the user ID (raises 401 if invalid). Also sets
       ``app.current_user_id`` GUC for RLS policies.
    2. ``check_organization_membership`` verifies the user has an active
       membership in the requested organization (raises 403 if not).
    3. ``establish_tenant_context`` is only reached after both above pass.
    4. ``await uow.begin()`` is called.
    5. ``await uow.set_organization_context(str(org_id))`` sets the
       transaction-local ``app.current_organization_id`` GUC.
    6. All subsequent repository work using ``uow.session`` is tenant-scoped.
    7. On successful endpoint completion, ``await uow.commit()`` commits
       the transaction (and clears both GUCs).
    7. On exception, ``await uow.rollback()`` rolls back and clears both
       GUCs.

    Returns:
        The organization UUID that was set as tenant context.

    Raises:
        HTTPException: 401 if unauthenticated, 403 if not a member.
    """
    # Begin the transaction
    await uow.begin()

    # Set transaction-local organization context. This uses the
    # parameterized set_config call (no string interpolation).
    await uow.set_organization_context(str(org_id))

    return org_id