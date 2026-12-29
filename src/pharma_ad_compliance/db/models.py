"""SQLAlchemy 2.0 ORM schema for corporate RF multi-tenant storage + pgvector RAG."""
from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any, Literal

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

EMBEDDING_DIM = 1024
KnowledgeScope = Literal["global", "org"]
KnowledgeSource = Literal["fas", "approved"]


def _utcnow() -> datetime:
    return datetime.now(UTC)


class EmbeddingVector(TypeDecorator[list[float] | None]):
    """Dialect-aware embedding column: pgvector `vector(dim)` on PostgreSQL, JSON elsewhere."""

    impl = sa.JSON
    cache_ok = True

    def __init__(self, dim: int = EMBEDDING_DIM) -> None:
        super().__init__()
        self.dim = dim

    def load_dialect_impl(self, dialect: sa.Dialect) -> sa.types.TypeEngine[Any]:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Vector(self.dim))
        return dialect.type_descriptor(sa.JSON())


class Base(DeclarativeBase):
    """Declarative base shared by all corporate ORM models."""


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    slug: Mapped[str] = mapped_column(sa.String(120), unique=True, index=True, nullable=False)
    retention_days: Mapped[int] = mapped_column(sa.Integer, default=30, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), default=_utcnow, nullable=False
    )


class Brand(Base):
    __tablename__ = "brands"
    __table_args__ = (sa.UniqueConstraint("org_id", "name", name="uq_brands_org_name"),)

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    description: Mapped[str] = mapped_column(sa.Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), default=_utcnow, nullable=False
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    email: Mapped[str] = mapped_column(sa.String(320), unique=True, index=True, nullable=False)
    full_name: Mapped[str] = mapped_column(sa.String(255), default="", nullable=False)
    password_hash: Mapped[str] = mapped_column(sa.String(512), nullable=False)
    is_active: Mapped[bool] = mapped_column(sa.Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), default=_utcnow, nullable=False
    )


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (sa.Index("ix_products_org_brand", "org_id", "brand_id"),)

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    brand_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("brands.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(sa.String(255), nullable=False)
    inn: Mapped[str] = mapped_column(sa.String(255), default="", nullable=False)
    reg_number: Mapped[str] = mapped_column(sa.String(120), default="", nullable=False)
    drug_class: Mapped[str] = mapped_column(sa.String(32), default="UNKNOWN", nullable=False)
    stopwords_json: Mapped[list[str]] = mapped_column(sa.JSON, default=list, nullable=False)
    active_ohlp_version_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey(
            "ohlp_versions.id",
            name="fk_products_active_ohlp_version",
            ondelete="SET NULL",
            use_alter=True,
        ),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), default=_utcnow, nullable=False
    )


class OhlpVersion(Base):
    __tablename__ = "ohlp_versions"
    __table_args__ = (
        sa.UniqueConstraint("product_id", "version_label", name="uq_ohlp_versions_product_label"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("products.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    version_label: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    effective_date: Mapped[date | None] = mapped_column(sa.Date, nullable=True)
    source_filename: Mapped[str] = mapped_column(sa.String(512), default="", nullable=False)
    raw_text: Mapped[str] = mapped_column(sa.Text, nullable=False)
    uploaded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), default=_utcnow, nullable=False
    )


class OhlpChunk(Base):
    __tablename__ = "ohlp_chunks"
    __table_args__ = (sa.Index("ix_ohlp_chunks_org_version", "org_id", "ohlp_version_id"),)

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    ohlp_version_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("ohlp_versions.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    section_code: Mapped[str] = mapped_column(sa.String(32), index=True, nullable=False)
    section_title: Mapped[str] = mapped_column(sa.String(255), default="", nullable=False)
    content: Mapped[str] = mapped_column(sa.Text, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(
        EmbeddingVector(EMBEDDING_DIM), nullable=True
    )


class KnowledgeEntry(Base):
    __tablename__ = "knowledge_entries"
    __table_args__ = (
        sa.CheckConstraint("scope IN ('global', 'org')", name="ck_knowledge_scope_valid"),
        sa.CheckConstraint("source IN ('fas', 'approved')", name="ck_knowledge_source_valid"),
        sa.CheckConstraint(
            "(scope = 'global' AND org_id IS NULL) OR (scope = 'org' AND org_id IS NOT NULL)",
            name="ck_knowledge_scope_org",
        ),
        sa.Index("ix_knowledge_scope_org", "scope", "org_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    scope: Mapped[str] = mapped_column(sa.String(16), index=True, nullable=False)
    org_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    brand_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("brands.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    source: Mapped[str] = mapped_column(sa.String(32), index=True, nullable=False)
    case_id: Mapped[str] = mapped_column(sa.String(255), index=True, nullable=False)
    party: Mapped[str] = mapped_column(sa.String(255), default="", nullable=False)
    case_date: Mapped[date | None] = mapped_column(sa.Date, nullable=True)
    fine_rub: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    url: Mapped[str] = mapped_column(sa.String(1024), default="", nullable=False)
    rule_ids_json: Mapped[list[str]] = mapped_column(sa.JSON, default=list, nullable=False)
    short_quote: Mapped[str] = mapped_column(sa.Text, default="", nullable=False)
    content: Mapped[str] = mapped_column(sa.Text, default="", nullable=False)
    original_text: Mapped[str] = mapped_column(sa.Text, default="", nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(
        EmbeddingVector(EMBEDDING_DIM), nullable=True
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), default=_utcnow, nullable=False
    )


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        sa.CheckConstraint("role IN ('author', 'reviewer', 'admin')", name="ck_memberships_role_valid"),
        sa.UniqueConstraint(
            "user_id", "org_id", "brand_id", name="uq_memberships_user_org_brand"
        ),
        sa.Index(
            "uq_memberships_user_org_all_brands",
            "user_id",
            "org_id",
            unique=True,
            sqlite_where=sa.text("brand_id IS NULL"),
            postgresql_where=sa.text("brand_id IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    brand_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("brands.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    role: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), default=_utcnow, nullable=False
    )


class CheckRun(Base):
    __tablename__ = "check_runs"
    __table_args__ = (
        sa.Index("ix_check_runs_org_brand_created", "org_id", "brand_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    brand_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("brands.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("products.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    ohlp_version_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("ohlp_versions.id", ondelete="SET NULL"),
        nullable=True,
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    source_kind: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    creative_sha256: Mapped[str] = mapped_column(sa.String(64), index=True, nullable=False)
    is_compliant: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    critical_count: Mapped[int] = mapped_column(sa.Integer, default=0, nullable=False)
    report_json: Mapped[dict[str, Any]] = mapped_column(sa.JSON, default=dict, nullable=False)
    waiver_note: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    raw_expires_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), index=True, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), default=_utcnow, index=True, nullable=False
    )


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (sa.Index("ix_audit_logs_org_created", "org_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    action: Mapped[str] = mapped_column(sa.String(120), index=True, nullable=False)
    resource_type: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    resource_id: Mapped[str] = mapped_column(sa.String(255), default="", nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(sa.JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), default=_utcnow, index=True, nullable=False
    )
