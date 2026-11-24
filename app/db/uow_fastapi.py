"""FastAPI dependency providing a request-scoped Unit of Work.

Integrates the existing :class:`app.db.unit_of_work.UnitOfWork` with
FastAPI's dependency lifecycle. One Unit of Work per request, with correct
asynchronous session lifecycle, transaction ownership, commit/rollback, and
session cleanup. The dependency handles session cleanup in all cases while
letting endpoint code control transaction boundaries (begin/commit/rollback).
"""

from __future__ import annotations

from typing import Generator, Optional

from fastapi import Depends

from app.db.unit_of_work import UnitOfWork


async def get_uow() -> Generator[UnitOfWork, None, None]:
    """FastAPI dependency providing a request-scoped Unit of Work.

    Yields a :class:`app.db.unit_of_work.UnitOfWork` that manages an
    ``AsyncSession`` for the duration of the request. The dependency:

    - Creates one ``UnitOfWork`` per request.
    - Enters the UoW context manager, which creates and manages an
      ``AsyncSession``.
    - On exit (regardless of success/failure/cancellation), always
      exits the context manager to close the session and roll back any
      uncommitted transaction.
    - Lets endpoint code control transaction boundaries:
      call ``await uow.begin()`` before performing data work,
      ``await uow.commit()`` on success, ``await uow.rollback()`` on
      failure.

    Example endpoint pattern::

        @app.post("/organizations/{org_id}/members")
        async def add_member(
            org_id: str,
            uow: UnitOfWork = Depends(get_uow),
        ) -> dict:
            await uow.begin()
            await uow.set_organization_context(org_id)
            # ... perform repository work using uow.session ...
            await uow.commit()
            return {"status": "ok"}

    The ``finally`` block in the dependency ensures that even if the
    endpoint raises an exception or the request is cancelled, the
    UnitOfWork ``__aexit__`` is called, which rolls back any uncommitted
    transaction and closes the session.
    """
    uow = UnitOfWork()
    try:
        await uow.__aenter__()
        yield uow
    finally:
        # Always exit the context manager to close the session and
        # roll back any uncommitted transaction, regardless of how the
        # endpoint exited (normal return, exception, or cancellation).
        await uow.__aexit__(None, None, None)