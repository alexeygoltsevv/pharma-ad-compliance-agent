"""Initial corporate RF schema with pgvector/pg_trgm extensions.

Revision ID: 0001
Revises:
Create Date: 2026-12-24
"""
from __future__ import annotations

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

_EMBEDDING_DIM = 1024


def _embedding_type(dialect_name: str) -> sa.types.TypeEngine:
    if dialect_name == "postgresql":
        return Vector(_EMBEDDING_DIM)
    return sa.JSON()


def upgrade() -> None:
    dialect_name = op.get_bind().dialect.name
    if dialect_name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.create_table(
        "organizations",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("slug", sa.String(length=120), nullable=False),
        sa.Column("retention_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_organizations_slug", "organizations", ["slug"], unique=True)

    op.create_table(
        "brands",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("org_id", "name", name="uq_brands_org_name"),
    )
    op.create_index("ix_brands_org_id", "brands", ["org_id"])

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("full_name", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("password_hash", sa.String(length=512), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_users_org_id", "users", ["org_id"])
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    product_constraints: list[sa.Constraint] = [
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["brand_id"], ["brands.id"], ondelete="CASCADE"),
    ]
    if dialect_name != "postgresql":
        # SQLite does not support ALTER TABLE ADD CONSTRAINT; define inline.
        product_constraints.append(
            sa.ForeignKeyConstraint(
                ["active_ohlp_version_id"],
                ["ohlp_versions.id"],
                name="fk_products_active_ohlp_version",
                ondelete="SET NULL",
            )
        )

    op.create_table(
        "products",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("brand_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("inn", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("reg_number", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("drug_class", sa.String(length=32), nullable=False, server_default="UNKNOWN"),
        sa.Column("stopwords_json", sa.JSON(), nullable=False),
        sa.Column("active_ohlp_version_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        *product_constraints,
    )
    op.create_index("ix_products_org_id", "products", ["org_id"])
    op.create_index("ix_products_brand_id", "products", ["brand_id"])
    op.create_index("ix_products_org_brand", "products", ["org_id", "brand_id"])

    op.create_table(
        "ohlp_versions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("version_label", sa.String(length=120), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=True),
        sa.Column("source_filename", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("uploaded_by_user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uploaded_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("product_id", "version_label", name="uq_ohlp_versions_product_label"),
    )
    op.create_index("ix_ohlp_versions_org_id", "ohlp_versions", ["org_id"])
    op.create_index("ix_ohlp_versions_product_id", "ohlp_versions", ["product_id"])

    if dialect_name == "postgresql":
        op.create_foreign_key(
            "fk_products_active_ohlp_version",
            "products",
            "ohlp_versions",
            ["active_ohlp_version_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_table(
        "ohlp_chunks",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("ohlp_version_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("section_code", sa.String(length=32), nullable=False),
        sa.Column("section_title", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", _embedding_type(dialect_name), nullable=True),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["ohlp_version_id"], ["ohlp_versions.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_ohlp_chunks_org_id", "ohlp_chunks", ["org_id"])
    op.create_index("ix_ohlp_chunks_ohlp_version_id", "ohlp_chunks", ["ohlp_version_id"])
    op.create_index("ix_ohlp_chunks_section_code", "ohlp_chunks", ["section_code"])
    op.create_index("ix_ohlp_chunks_org_version", "ohlp_chunks", ["org_id", "ohlp_version_id"])

    op.create_table(
        "knowledge_entries",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("brand_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("case_id", sa.String(length=255), nullable=False),
        sa.Column("party", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("case_date", sa.Date(), nullable=True),
        sa.Column("fine_rub", sa.Integer(), nullable=True),
        sa.Column("url", sa.String(length=1024), nullable=False, server_default=""),
        sa.Column("rule_ids_json", sa.JSON(), nullable=False),
        sa.Column("short_quote", sa.Text(), nullable=False, server_default=""),
        sa.Column("content", sa.Text(), nullable=False, server_default=""),
        sa.Column("original_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("embedding", _embedding_type(dialect_name), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["brand_id"], ["brands.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.CheckConstraint("scope IN ('global', 'org')", name="ck_knowledge_scope_valid"),
        sa.CheckConstraint("source IN ('fas', 'approved')", name="ck_knowledge_source_valid"),
        sa.CheckConstraint(
            "(scope = 'global' AND org_id IS NULL) OR (scope = 'org' AND org_id IS NOT NULL)",
            name="ck_knowledge_scope_org",
        ),
    )
    op.create_index("ix_knowledge_entries_scope", "knowledge_entries", ["scope"])
    op.create_index("ix_knowledge_entries_org_id", "knowledge_entries", ["org_id"])
    op.create_index("ix_knowledge_entries_brand_id", "knowledge_entries", ["brand_id"])
    op.create_index("ix_knowledge_entries_source", "knowledge_entries", ["source"])
    op.create_index("ix_knowledge_entries_case_id", "knowledge_entries", ["case_id"])
    op.create_index("ix_knowledge_scope_org", "knowledge_entries", ["scope", "org_id"])

    op.create_table(
        "memberships",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("brand_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["brand_id"], ["brands.id"], ondelete="CASCADE"),
        sa.CheckConstraint("role IN ('author', 'reviewer', 'admin')", name="ck_memberships_role_valid"),
        sa.UniqueConstraint("user_id", "org_id", "brand_id", name="uq_memberships_user_org_brand"),
    )
    op.create_index("ix_memberships_user_id", "memberships", ["user_id"])
    op.create_index("ix_memberships_org_id", "memberships", ["org_id"])
    op.create_index("ix_memberships_brand_id", "memberships", ["brand_id"])
    op.create_index(
        "uq_memberships_user_org_all_brands",
        "memberships",
        ["user_id", "org_id"],
        unique=True,
        postgresql_where=sa.text("brand_id IS NULL"),
        sqlite_where=sa.text("brand_id IS NULL"),
    )

    op.create_table(
        "check_runs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("brand_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("product_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("ohlp_version_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("source_kind", sa.String(length=32), nullable=False),
        sa.Column("creative_sha256", sa.String(length=64), nullable=False),
        sa.Column("is_compliant", sa.Boolean(), nullable=False),
        sa.Column("critical_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("report_json", sa.JSON(), nullable=False),
        sa.Column("waiver_note", sa.Text(), nullable=True),
        sa.Column("raw_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["brand_id"], ["brands.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["ohlp_version_id"], ["ohlp_versions.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_check_runs_org_id", "check_runs", ["org_id"])
    op.create_index("ix_check_runs_brand_id", "check_runs", ["brand_id"])
    op.create_index("ix_check_runs_product_id", "check_runs", ["product_id"])
    op.create_index("ix_check_runs_user_id", "check_runs", ["user_id"])
    op.create_index("ix_check_runs_creative_sha256", "check_runs", ["creative_sha256"])
    op.create_index("ix_check_runs_raw_expires_at", "check_runs", ["raw_expires_at"])
    op.create_index("ix_check_runs_created_at", "check_runs", ["created_at"])
    op.create_index(
        "ix_check_runs_org_brand_created", "check_runs", ["org_id", "brand_id", "created_at"]
    )

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("action", sa.String(length=120), nullable=False),
        sa.Column("resource_type", sa.String(length=120), nullable=False),
        sa.Column("resource_id", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("details_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_audit_logs_org_id", "audit_logs", ["org_id"])
    op.create_index("ix_audit_logs_user_id", "audit_logs", ["user_id"])
    op.create_index("ix_audit_logs_action", "audit_logs", ["action"])
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"])
    op.create_index("ix_audit_logs_org_created", "audit_logs", ["org_id", "created_at"])


def downgrade() -> None:
    dialect_name = op.get_bind().dialect.name
    op.drop_table("audit_logs")
    op.drop_table("check_runs")
    op.drop_index("uq_memberships_user_org_all_brands", table_name="memberships")
    op.drop_table("memberships")
    op.drop_table("knowledge_entries")
    op.drop_table("ohlp_chunks")
    if dialect_name == "postgresql":
        op.drop_constraint("fk_products_active_ohlp_version", "products", type_="foreignkey")
    op.drop_table("ohlp_versions")
    op.drop_table("products")
    op.drop_table("users")
    op.drop_table("brands")
    op.drop_table("organizations")
