"""SQLAlchemy async models for the Agentic NetOps SaaS backend.

Milestone 8.1 initial schema:
- organizations
- users
- organization_memberships

All tables use UUID primary keys and timezone-aware timestamps.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
    true,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
import sqlalchemy as sa

from app.db.types import GUID, UTCDateTime

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base declarative class for all SQLAlchemy models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Organization(Base):
    """A customer organization (tenant).

    Organizations are the top-level tenant boundary. All device, telemetry,
    and alert data is scoped to an organization.
    """

    __tablename__ = "organizations"

    id: Mapped[str] = mapped_column(
        GUID(), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    memberships: Mapped[list["OrganizationMembership"]] = relationship(
        "OrganizationMembership",
        back_populates="organization",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Organization(id={self.id!r}, name={self.name!r}, slug={self.slug!r})>"


class User(Base):
    """A global user identity.

    Users are not tenant-scoped; they can belong to multiple organizations
    through organization_memberships.
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(
        GUID(), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    full_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    memberships: Mapped[list["OrganizationMembership"]] = relationship(
        "OrganizationMembership",
        back_populates="user",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<User(id={self.id!r}, email={self.email!r})>"


class OrganizationMembership(Base):
    """Membership linking a user to an organization with a role.

    A user can belong to multiple organizations, each with their own role.
    """

    __tablename__ = "organization_memberships"

    id: Mapped[str] = mapped_column(
        GUID(), primary_key=True, default=uuid.uuid4
    )
    organization_id: Mapped[str] = mapped_column(
        GUID(),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[str] = mapped_column(
        GUID(),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    joined_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )

    organization: Mapped["Organization"] = relationship("Organization", back_populates="memberships")
    user: Mapped["User"] = relationship("User", back_populates="memberships")

    __table_args__ = (
        CheckConstraint(
            "role IN ('org_admin', 'org_member')",
            # The naming convention resolves this to
            # ck_organization_memberships_role.
            name="role",
        ),
        UniqueConstraint(
            "organization_id",
            "user_id",
            name="uq_organization_memberships_organization_id_user_id",
        ),
        UniqueConstraint(
            "organization_id",
            "id",
            name="uq_organization_memberships_organization_id_id",
        ),
    )

    def __repr__(self) -> str:
        return f"<OrganizationMembership(id={self.id!r}, organization_id={self.organization_id!r}, user_id={self.user_id!r}, role={self.role!r})>"


class DeviceTelemetry(Base):
    """Historical telemetry reading stored for a device interface.

    Each row represents a single telemetry poll result for a specific
    device/interface combination, scoped to an organization. The ``vendor``
    field identifies the connector that produced the reading.

    ``telemetry_json`` holds the normalized ``NetworkTelemetry`` shape.
    ``diagnosis_json`` holds the output of ``diagnose_network_issue``
    computed at fetch time. ``error`` is set when the latest poll attempt
    failed.

    Tenant isolation is enforced via PostgreSQL RLS on the ``device_telemetry``
    table, using ``app.current_organization_id`` as the organization scoping
    variable.
    """

    __tablename__ = "device_telemetry"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.UUID(),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        sa.UUID(),
        sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        sa.UUID(),
        sa.ForeignKey("devices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    interface: Mapped[str] = mapped_column(
        sa.String(255),
        nullable=False,
        comment="Interface name (e.g., GigabitEthernet0/0).",
    )
    timestamp: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        comment="Device-reported collection timestamp (ISO 8601).",
    )
    fetched_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
        comment="Server-side timestamp of the poll attempt (ISO 8601).",
    )
    source: Mapped[str] = mapped_column(
        sa.String(32),
        nullable=False,
        server_default="cisco",
        comment="Vendor identifier (cisco, juniper, arista).",
    )
    telemetry_json: Mapped[dict | None] = mapped_column(
        sa.JSON(),
        nullable=True,
        comment="Stored NetworkTelemetry data as JSON.",
    )
    diagnosis_json: Mapped[dict | None] = mapped_column(
        sa.JSON(),
        nullable=True,
        comment="Stored diagnosis result as JSON.",
    )
    error: Mapped[str | None] = mapped_column(
        sa.Text(),
        nullable=True,
        comment="Error message if the latest poll attempt failed.",
    )
    last_successful_timestamp: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=True,
        comment="Timestamp of the last successful device measurement.",
    )
    last_successful_fetched_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=True,
        comment="Server-side timestamp of the last successful poll attempt.",
    )
    last_poll_outcome: Mapped[str] = mapped_column(
        sa.String(32),
        nullable=False,
        server_default="success",
        comment="Outcome of the last poll attempt (success / failure).",
    )
    consecutive_failures: Mapped[int] = mapped_column(
        sa.Integer(),
        nullable=False,
        server_default="0",
        comment="Count of consecutive failed poll attempts.",
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
        comment="Record creation timestamp.",
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
        onupdate=sa.text("now()"),
        comment="Last update timestamp.",
    )

    def __repr__(self) -> str:
        return (
            f"<DeviceTelemetry(id={self.id!r}, organization_id="
            f"{self.organization_id!r}, device_id={self.device_id!r}, "
            f"interface={self.interface!r})>"
        )


class Investigation(Base):
    """AI network investigation record, scoped to an organization.

    Each row represents an investigation request submitted by an authenticated
    user, tied to an organization, and optionally to a specific device. The
    result stores the AI-generated summary, observed facts, possible explanations,
    and diagnostic steps grounded in actual telemetry.

    Tenant isolation is enforced via PostgreSQL RLS on the ``investigations``
    table, using ``app.current_organization_id`` as the organization scoping
    variable. The ``user_id`` records the authenticated user who submitted
    the investigation; it is not a foreign key to users.id because user
    identities are managed externally and may not map to the users table.

    The ``status`` field tracks the investigation lifecycle: ``pending``,
    ``completed``, ``failed``, or ``insufficient_evidence``.

    The ``result_json`` field stores the structured investigation output
    as PostgreSQL JSONB, containing the ``summary``, ``observed_facts``,
    ``possible_explanations``, ``supporting_measurements``,
    ``confidence_or_uncertainty``, ``missing_information``, and
    ``recommended_diagnostic_steps`` as defined in the Phase 8B architecture.

    The ``created_at`` and ``updated_at`` timestamps are timezone-aware and
    follow the project's UTCDateTime convention. The ``completed_at`` timestamp
    is set when the investigation reaches a terminal status.
    """

    __tablename__ = "investigations"

    id: Mapped[str] = mapped_column(
        GUID(),
        primary_key=True,
        default=uuid.uuid4,
    )
    organization_id: Mapped[str] = mapped_column(
        GUID(),
        sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[str] = mapped_column(
        GUID(),
        nullable=False,
        comment="Authenticated user who submitted the investigation.",
    )
    device_id: Mapped[str | None] = mapped_column(
        GUID(),
        sa.ForeignKey("devices.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Optional device under investigation, scoped to the organization.",
    )
    question: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        comment="The user's investigation question in natural language.",
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default="pending",
        comment="Investigation lifecycle status: pending, completed, failed, "
        "insufficient_evidence.",
    )
    result_json: Mapped[dict | None] = mapped_column(
        sa.JSON(),
        nullable=True,
        comment="Structured investigation output as JSONB; contains "
        "\"summary\", \"observed_facts\", \"possible_explanations\", "
        "\"supporting_measurements\", \"confidence_or_uncertainty\", "
        "\"missing_information\", and \"recommended_diagnostic_steps\". "
        "Never stores passwords, API keys, or Cisco credentials.",
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
        comment="Record creation timestamp.",
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
        onupdate=sa.text("now()"),
        comment="Last update timestamp.",
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=True,
        comment="Timestamp when the investigation reached a terminal status.",
    )

    def __repr__(self) -> str:
        return (
            f"<Investigation(id={self.id!r}, organization_id="
            f"{self.organization_id!r}, status={self.status!r}, "
            f"device_id={self.device_id!r})>"
        )
