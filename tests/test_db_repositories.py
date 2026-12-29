"""Tests for ORM schema, Alembic migration 0001, RBAC mutations, and tenant isolation."""
from __future__ import annotations

import datetime as dt
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.schema import CreateTable

from alembic import command
from pharma_ad_compliance.auth import TenantScope
from pharma_ad_compliance.db.models import (
    AuditLog,
    Brand,
    CheckRun,
    KnowledgeEntry,
    Membership,
    OhlpChunk,
    OhlpVersion,
    Organization,
    User,
)
from pharma_ad_compliance.db.repositories import (
    AuditRepository,
    BrandRepository,
    CheckRunRepository,
    KnowledgeRepository,
    OhlpChunkData,
    ProductRepository,
)
from pharma_ad_compliance.db.session import (
    create_db_engine,
    create_session_factory,
    init_schema,
)


@pytest.fixture
async def db_session() -> AsyncSession:
    engine = create_db_engine("sqlite+aiosqlite:///:memory:")
    await init_schema(engine)
    session_factory = create_session_factory(engine)
    async with session_factory() as session:
        yield session
    await engine.dispose()


async def _seed_tenants(session: AsyncSession) -> dict[str, uuid.UUID]:
    org_a = Organization(name="Pharma Alpha", slug="pharma-alpha")
    org_b = Organization(name="Pharma Beta", slug="pharma-beta")
    session.add_all([org_a, org_b])
    await session.flush()

    brand_a1 = Brand(org_id=org_a.id, name="Brand A1")
    brand_a2 = Brand(org_id=org_a.id, name="Brand A2")
    brand_b1 = Brand(org_id=org_b.id, name="Brand B1")
    session.add_all([brand_a1, brand_a2, brand_b1])
    await session.flush()

    admin_a = User(org_id=org_a.id, email="admin@a.example", password_hash="h1")
    reviewer_a = User(org_id=org_a.id, email="rev@a.example", password_hash="h2")
    author_a1 = User(org_id=org_a.id, email="author1@a.example", password_hash="h3")
    admin_b = User(org_id=org_b.id, email="admin@b.example", password_hash="h4")
    session.add_all([admin_a, reviewer_a, author_a1, admin_b])
    await session.flush()

    session.add_all(
        [
            Membership(user_id=admin_a.id, org_id=org_a.id, brand_id=None, role="admin"),
            Membership(user_id=reviewer_a.id, org_id=org_a.id, brand_id=None, role="reviewer"),
            Membership(user_id=author_a1.id, org_id=org_a.id, brand_id=brand_a1.id, role="author"),
            Membership(user_id=admin_b.id, org_id=org_b.id, brand_id=None, role="admin"),
        ]
    )
    await session.flush()

    return {
        "org_a": org_a.id,
        "org_b": org_b.id,
        "brand_a1": brand_a1.id,
        "brand_a2": brand_a2.id,
        "brand_b1": brand_b1.id,
        "admin_a": admin_a.id,
        "reviewer_a": reviewer_a.id,
        "author_a1": author_a1.id,
        "admin_b": admin_b.id,
    }


def test_postgres_ddl_uses_pgvector_1024() -> None:
    ohlp_sql = str(CreateTable(OhlpChunk.__table__).compile(dialect=postgresql.dialect()))
    kb_sql = str(CreateTable(KnowledgeEntry.__table__).compile(dialect=postgresql.dialect()))
    assert "vector(1024)" in ohlp_sql.lower()
    assert "vector(1024)" in kb_sql.lower()


def test_alembic_upgrade_and_downgrade_sqlite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "alembic_test.db"
    url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", url)

    repo_root = Path(__file__).resolve().parent.parent
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "alembic"))

    command.upgrade(cfg, "head")

    engine = sa.create_engine(f"sqlite:///{db_file}")
    inspector = sa.inspect(engine)
    expected_tables = {
        "organizations",
        "brands",
        "products",
        "ohlp_versions",
        "ohlp_chunks",
        "knowledge_entries",
        "users",
        "memberships",
        "check_runs",
        "audit_logs",
    }
    assert expected_tables.issubset(set(inspector.get_table_names()))
    membership_indexes = {idx["name"] for idx in inspector.get_indexes("memberships")}
    assert "uq_memberships_user_org_all_brands" in membership_indexes
    engine.dispose()

    command.downgrade(cfg, "base")

    engine = sa.create_engine(f"sqlite:///{db_file}")
    inspector = sa.inspect(engine)
    assert expected_tables.isdisjoint(set(inspector.get_table_names()))
    engine.dispose()


def test_alembic_postgres_offline_sql(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost:5432/pharma")
    repo_root = Path(__file__).resolve().parent.parent
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "alembic"))

    command.upgrade(cfg, "head", sql=True)
    sql_out = capsys.readouterr().out.lower()
    assert "create extension if not exists vector" in sql_out
    assert "create extension if not exists pg_trgm" in sql_out
    assert "vector(1024)" in sql_out
    assert "fk_products_active_ohlp_version" in sql_out
    assert "uq_memberships_user_org_all_brands" in sql_out


async def test_product_repo_denies_cross_tenant_read(db_session: AsyncSession) -> None:
    ids = await _seed_tenants(db_session)
    scope_a = TenantScope(
        org_id=ids["org_a"], user_id=ids["admin_a"], role="admin", allowed_brand_ids=None
    )
    scope_b = TenantScope(
        org_id=ids["org_b"], user_id=ids["admin_b"], role="admin", allowed_brand_ids=None
    )

    repo = ProductRepository(db_session)
    prod_b = await repo.create(
        scope_b, brand_id=ids["brand_b1"], name="BetaDrug", inn="ibuprofen", drug_class="OTC"
    )
    await db_session.commit()

    assert await repo.get(scope_b, prod_b.id) is not None
    assert await repo.get(scope_a, prod_b.id) is None
    assert await repo.list(scope_a) == []
    assert [p.id for p in await repo.list(scope_b)] == [prod_b.id]


async def test_author_scoped_to_assigned_brands_only(db_session: AsyncSession) -> None:
    ids = await _seed_tenants(db_session)
    admin_a = TenantScope(
        org_id=ids["org_a"], user_id=ids["admin_a"], role="admin", allowed_brand_ids=None
    )
    author_a1 = TenantScope(
        org_id=ids["org_a"],
        user_id=ids["author_a1"],
        role="author",
        allowed_brand_ids=frozenset({ids["brand_a1"]}),
    )

    brand_repo = BrandRepository(db_session)
    assert [b.id for b in await brand_repo.list(author_a1)] == [ids["brand_a1"]]
    assert await brand_repo.get(author_a1, ids["brand_a2"]) is None

    product_repo = ProductRepository(db_session)
    prod_a1 = await product_repo.create(admin_a, brand_id=ids["brand_a1"], name="Drug A1")
    prod_a2 = await product_repo.create(admin_a, brand_id=ids["brand_a2"], name="Drug A2")

    run_repo = CheckRunRepository(db_session)
    run_a1 = await run_repo.create(
        admin_a,
        brand_id=ids["brand_a1"],
        product_id=prod_a1.id,
        source_kind="text",
        creative_sha256="a" * 64,
        is_compliant=True,
    )
    run_a2 = await run_repo.create(
        admin_a,
        brand_id=ids["brand_a2"],
        product_id=prod_a2.id,
        source_kind="text",
        creative_sha256="b" * 64,
        is_compliant=False,
        critical_count=1,
    )
    await db_session.commit()

    assert [p.id for p in await product_repo.list(author_a1)] == [prod_a1.id]
    assert await product_repo.get(author_a1, prod_a1.id) is not None
    assert await product_repo.get(author_a1, prod_a2.id) is None

    assert [r.id for r in await run_repo.list(author_a1)] == [run_a1.id]
    assert await run_repo.get(author_a1, run_a1.id) is not None
    assert await run_repo.get(author_a1, run_a2.id) is None

    with pytest.raises(PermissionError):
        await run_repo.create(
            author_a1,
            brand_id=ids["brand_a2"],
            source_kind="text",
            creative_sha256="c" * 64,
            is_compliant=True,
        )


async def test_knowledge_repo_filters_to_global_plus_own_org(db_session: AsyncSession) -> None:
    ids = await _seed_tenants(db_session)
    global_fas = KnowledgeEntry(
        scope="global",
        org_id=None,
        brand_id=None,
        source="fas",
        case_id="fas-teraflex-2017",
        party="Bayer",
        rule_ids_json=["ART24_P3_NO_SIDE_EFFECTS"],
        short_quote="Препарат безопасен",
        content="Решение ФАС",
        embedding=[0.1, 0.2, 0.3],
    )
    db_session.add(global_fas)
    await db_session.flush()

    kb_repo = KnowledgeRepository(db_session)
    rev_a = TenantScope(
        org_id=ids["org_a"], user_id=ids["reviewer_a"], role="reviewer", allowed_brand_ids=None
    )
    admin_b = TenantScope(
        org_id=ids["org_b"], user_id=ids["admin_b"], role="admin", allowed_brand_ids=None
    )
    author_a1 = TenantScope(
        org_id=ids["org_a"],
        user_id=ids["author_a1"],
        role="author",
        allowed_brand_ids=frozenset({ids["brand_a1"]}),
    )

    approved_a_org = await kb_repo.add_approved(
        rev_a, case_id="org-a-general", rule_ids=["ART24_P5_MANDATORY_DISCLAIMER"]
    )
    approved_a_b2 = await kb_repo.add_approved(
        rev_a,
        case_id="org-a-brand-2",
        brand_id=ids["brand_a2"],
        rule_ids=["ART24_P1_ABSOLUTE_GUARANTEE"],
    )
    approved_b = await kb_repo.add_approved(
        admin_b, case_id="org-b-secret", rule_ids=["ART24_P3_NO_SIDE_EFFECTS"]
    )
    await db_session.commit()

    visible_rev_a = await kb_repo.list_visible(rev_a)
    assert {e.case_id for e in visible_rev_a} == {
        "fas-teraflex-2017",
        "org-a-general",
        "org-a-brand-2",
    }
    assert await kb_repo.get_visible(rev_a, approved_b.id) is None

    visible_author_a1 = await kb_repo.list_visible(author_a1)
    assert {e.case_id for e in visible_author_a1} == {"fas-teraflex-2017", "org-a-general"}
    assert await kb_repo.get_visible(author_a1, approved_a_b2.id) is None
    assert await kb_repo.get_visible(author_a1, approved_a_org.id) is not None

    visible_b = await kb_repo.list_visible(admin_b)
    assert {e.case_id for e in visible_b} == {"fas-teraflex-2017", "org-b-secret"}

    filtered_fas = await kb_repo.list_visible(rev_a, source="fas", rule_id="ART24_P3_NO_SIDE_EFFECTS")
    assert [e.case_id for e in filtered_fas] == ["fas-teraflex-2017"]


async def test_rbac_mutations_and_audit_log(db_session: AsyncSession) -> None:
    ids = await _seed_tenants(db_session)
    admin_a = TenantScope(
        org_id=ids["org_a"], user_id=ids["admin_a"], role="admin", allowed_brand_ids=None
    )
    reviewer_a = TenantScope(
        org_id=ids["org_a"], user_id=ids["reviewer_a"], role="reviewer", allowed_brand_ids=None
    )
    author_a1 = TenantScope(
        org_id=ids["org_a"],
        user_id=ids["author_a1"],
        role="author",
        allowed_brand_ids=frozenset({ids["brand_a1"]}),
    )
    admin_b = TenantScope(
        org_id=ids["org_b"], user_id=ids["admin_b"], role="admin", allowed_brand_ids=None
    )

    product_repo = ProductRepository(db_session)
    prod = await product_repo.create(reviewer_a, brand_id=ids["brand_a1"], name="Drug A1")

    with pytest.raises(PermissionError):
        await product_repo.update_stopwords(author_a1, prod.id, ["запрещено"])
    with pytest.raises(PermissionError):
        await product_repo.create_ohlp_version(
            author_a1, prod.id, version_label="v1", raw_text="text"
        )
    with pytest.raises(PermissionError):
        await KnowledgeRepository(db_session).add_approved(author_a1, case_id="nope")
    with pytest.raises(PermissionError):
        await BrandRepository(db_session).create(reviewer_a, name="Unauthorized Brand")

    updated = await product_repo.update_stopwords(reviewer_a, prod.id, ["исцеляет навсегда"])
    assert updated.stopwords_json == ["исцеляет навсегда"]

    version = await product_repo.create_ohlp_version(
        reviewer_a,
        prod.id,
        version_label="2026-01",
        effective_date=dt.date(2026, 1, 15),
        source_filename="ohlp.pdf",
        raw_text="4.1 Показания к применению...",
        chunks=[
            OhlpChunkData(
                section_code="4.1",
                section_title="Показания",
                content="Взрослым и детям старше 6 лет",
                embedding=[0.0, 1.0],
            )
        ],
    )
    assert isinstance(version, OhlpVersion)
    refreshed_prod = await product_repo.get(reviewer_a, prod.id)
    assert refreshed_prod is not None
    assert refreshed_prod.active_ohlp_version_id == version.id

    chunks = await product_repo.get_ohlp_chunks(author_a1, version.id)
    assert len(chunks) == 1
    assert chunks[0].section_code == "4.1"
    assert chunks[0].embedding == [0.0, 1.0]
    assert await product_repo.get_ohlp_chunks(admin_b, version.id) == []

    audit_repo = AuditRepository(db_session)
    entry = await audit_repo.record(
        reviewer_a,
        "ohlp.upload",
        "ohlp_version",
        str(version.id),
        {"version_label": "2026-01"},
    )
    assert isinstance(entry, AuditLog)
    await db_session.commit()

    with pytest.raises(PermissionError):
        await audit_repo.list(reviewer_a)
    with pytest.raises(PermissionError):
        await audit_repo.list(author_a1)

    logs_a = await audit_repo.list(admin_a)
    assert len(logs_a) == 1
    assert logs_a[0].action == "ohlp.upload"
    assert await audit_repo.list(admin_b) == []

    # Sanity check remaining models imported cleanly
    assert CheckRun.__tablename__ == "check_runs"


async def test_check_run_validates_ohlp_version_brand_scope_and_consistency(
    db_session: AsyncSession,
) -> None:
    ids = await _seed_tenants(db_session)
    admin_a = TenantScope(
        org_id=ids["org_a"], user_id=ids["admin_a"], role="admin", allowed_brand_ids=None
    )
    author_a1 = TenantScope(
        org_id=ids["org_a"],
        user_id=ids["author_a1"],
        role="author",
        allowed_brand_ids=frozenset({ids["brand_a1"]}),
    )

    product_repo = ProductRepository(db_session)
    prod_a1 = await product_repo.create(admin_a, brand_id=ids["brand_a1"], name="Drug A1")
    prod_a2 = await product_repo.create(admin_a, brand_id=ids["brand_a2"], name="Drug A2")
    version_a1 = await product_repo.create_ohlp_version(
        admin_a, prod_a1.id, version_label="v1", raw_text="A1 OHLP"
    )
    version_a2 = await product_repo.create_ohlp_version(
        admin_a, prod_a2.id, version_label="v1", raw_text="A2 OHLP"
    )
    await db_session.commit()

    run_repo = CheckRunRepository(db_session)
    # Brand-restricted author cannot link brand_a2's OHLP version (with or without product_id/brand_id)
    with pytest.raises(PermissionError):
        await run_repo.create(
            author_a1,
            source_kind="text",
            creative_sha256="1" * 64,
            is_compliant=True,
            ohlp_version_id=version_a2.id,
        )
    with pytest.raises(PermissionError):
        await run_repo.create(
            author_a1,
            source_kind="text",
            creative_sha256="2" * 64,
            is_compliant=True,
            brand_id=ids["brand_a1"],
            product_id=prod_a1.id,
            ohlp_version_id=version_a2.id,
        )
    # Admin cannot create a cross-brand CheckRun mixing brand_a1 with brand_a2's OHLP version
    with pytest.raises(ValueError, match="brand"):
        await run_repo.create(
            admin_a,
            source_kind="text",
            creative_sha256="3" * 64,
            is_compliant=True,
            brand_id=ids["brand_a1"],
            ohlp_version_id=version_a2.id,
        )
    # Deriving brand_id from an allowed ohlp_version_id succeeds
    derived = await run_repo.create(
        author_a1,
        source_kind="text",
        creative_sha256="4" * 64,
        is_compliant=True,
        ohlp_version_id=version_a1.id,
    )
    assert derived.brand_id == ids["brand_a1"]


async def test_knowledge_repo_denies_brand_restricted_reviewer_org_wide_entry(
    db_session: AsyncSession,
) -> None:
    ids = await _seed_tenants(db_session)
    scoped_reviewer = TenantScope(
        org_id=ids["org_a"],
        user_id=ids["reviewer_a"],
        role="reviewer",
        allowed_brand_ids=frozenset({ids["brand_a1"]}),
    )
    org_reviewer = TenantScope(
        org_id=ids["org_a"],
        user_id=ids["reviewer_a"],
        role="reviewer",
        allowed_brand_ids=None,
    )
    kb_repo = KnowledgeRepository(db_session)

    with pytest.raises(PermissionError, match="assigned brand"):
        await kb_repo.add_approved(scoped_reviewer, case_id="escalated-org-wide")

    brand_scoped = await kb_repo.add_approved(
        scoped_reviewer, case_id="scoped-brand-1", brand_id=ids["brand_a1"]
    )
    assert brand_scoped.brand_id == ids["brand_a1"]

    org_wide = await kb_repo.add_approved(org_reviewer, case_id="legit-org-wide")
    assert org_wide.brand_id is None
    await db_session.commit()


async def test_membership_partial_unique_index_blocks_duplicate_org_wide_role(
    db_session: AsyncSession,
) -> None:
    from sqlalchemy.exc import IntegrityError

    ids = await _seed_tenants(db_session)
    # admin_a already has (admin_a, org_a, brand_id=None, role="admin") from _seed_tenants.
    db_session.add(
        Membership(user_id=ids["admin_a"], org_id=ids["org_a"], brand_id=None, role="reviewer")
    )
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


def test_get_database_url_prefers_pharma_ad_database_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pharma_ad_compliance.db.session import get_database_url

    monkeypatch.delenv("PHARMA_AD_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="PHARMA_AD_DATABASE_URL"):
        get_database_url()

    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:///fallback.db")
    assert get_database_url() == "sqlite+aiosqlite:///fallback.db"

    monkeypatch.setenv("PHARMA_AD_DATABASE_URL", "sqlite+aiosqlite:///preferred.db")
    assert get_database_url() == "sqlite+aiosqlite:///preferred.db"
