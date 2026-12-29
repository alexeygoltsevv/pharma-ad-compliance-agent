"""RBAC, multi-tenant IDOR, ОХЛП upload, batch-cap, and Passport API tests."""
from __future__ import annotations

import hashlib
import io
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import docx
import jwt
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pharma_ad_compliance.agents import parser_agent
from pharma_ad_compliance.auth import create_access_token, hash_password
from pharma_ad_compliance.db.models import (
    EMBEDDING_DIM,
    AuditLog,
    Brand,
    CheckRun,
    KnowledgeEntry,
    Membership,
    OhlpChunk,
    OhlpVersion,
    Organization,
    Product,
    User,
)
from pharma_ad_compliance.db.session import (
    create_db_engine,
    create_session_factory,
    init_schema,
)
from pharma_ad_compliance.rag.embeddings import EmbeddingError
from pharma_ad_compliance.renderers.export import build_annotated_segments, build_word_diff
from pharma_ad_compliance.schemas import (
    BatchComplianceReport,
    BatchItemReport,
    ComplianceReport,
    DrugClass,
    PipelineEvent,
    ProductContext,
    ProgressCallback,
    RewriteScore,
    RewriteVariant,
    RuleId,
    Severity,
    Violation,
)
from pharma_ad_compliance.service import CheckResult, DemoPreset, HealthStatus

_JWT_SECRET = "test-jwt-secret-key-at-least-32-bytes-long!"


def _sample_report(
    *,
    creative_id: str = "rbac-1",
    extracted_text: str = "Препарат полностью безопасен и не имеет побочных эффектов.",
) -> ComplianceReport:
    return ComplianceReport(
        creative_id=creative_id,
        source_kind="text",
        drug_class=DrugClass.OTC,
        extracted_text=extracted_text,
        violations=[
            Violation(
                rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
                severity=Severity.CRITICAL,
                quote="полностью безопасен",
                explanation="Гарантия безопасности запрещена ч. 1 п. 8 ст. 24 ФЗ-38.",
                suggested_fix="хорошо переносится по данным клинических исследований",
            )
        ],
        rewrite_variants=(
            RewriteVariant(
                text=(
                    "Препарат способствует снижению симптомов. "
                    "Имеются противопоказания, проконсультируйтесь со специалистом."
                ),
                frame="mechanism",
                compliance_passed=True,
                recheck_violations=(),
                quality_score=RewriteScore(
                    total=85,
                    breakdown={
                        "concreteness": 17,
                        "mechanism": 17,
                        "jtbd": 17,
                        "voice_and_structure": 17,
                        "register": 17,
                    },
                    notes="OK",
                ),
            ),
        ),
    )


def _sample_check_result(report: ComplianceReport | None = None) -> CheckResult:
    rep = report or _sample_report()
    return CheckResult(
        report=rep,
        elapsed_s=0.15,
        annotated_segments=build_annotated_segments(rep.extracted_text, rep.violations),
        variant_diffs={
            str(v.frame): build_word_diff(rep.extracted_text, v.text)
            for v in rep.rewrite_variants
        },
    )


class _StubService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.result = _sample_check_result()

    def health(self) -> HealthStatus:
        return HealthStatus(
            status="ok",
            version="0.1.0",
            model="Qwen/Qwen2.5-72B-Instruct",
            fast_model="Qwen/Qwen2.5-14B-Instruct",
            auth_mode="openai_compatible",
            approved_reports_count=0,
        )

    def list_presets(self) -> list[DemoPreset]:
        return []

    async def _run(
        self,
        method: str,
        kwargs: dict[str, Any],
        on_progress: ProgressCallback | None = None,
    ) -> CheckResult:
        self.calls.append((method, kwargs))
        if on_progress is not None:
            on_progress(
                PipelineEvent(
                    stage="done",
                    status="completed",
                    message="Готово",
                    progress_pct=100,
                    elapsed_s=0.15,
                )
            )
        return self.result

    async def check_text(
        self,
        text: str,
        *,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
        product_context: ProductContext | None = None,
        retriever: Any = None,
        tenant_scope: Any = None,
    ) -> CheckResult:
        return await self._run(
            "check_text",
            {
                "text": text,
                "include_rewrite": include_rewrite,
                "variants": variants,
                "user_feedback": user_feedback,
                "product_context": product_context,
                "retriever": retriever,
                "tenant_scope": tenant_scope,
            },
            on_progress,
        )

    async def check_url(
        self,
        url: str,
        *,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
        product_context: ProductContext | None = None,
        retriever: Any = None,
        tenant_scope: Any = None,
    ) -> CheckResult:
        return await self._run(
            "check_url",
            {
                "url": url,
                "product_context": product_context,
                "retriever": retriever,
                "tenant_scope": tenant_scope,
            },
            on_progress,
        )

    async def check_bytes(
        self,
        data: bytes,
        *,
        filename: str,
        kind: str,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
        product_context: ProductContext | None = None,
        retriever: Any = None,
        tenant_scope: Any = None,
    ) -> CheckResult:
        return await self._run(
            "check_bytes",
            {
                "data": data,
                "filename": filename,
                "kind": kind,
                "product_context": product_context,
                "retriever": retriever,
                "tenant_scope": tenant_scope,
            },
            on_progress,
        )

    async def check_preset(
        self,
        preset_id: str,
        *,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
        product_context: ProductContext | None = None,
        retriever: Any = None,
        tenant_scope: Any = None,
    ) -> CheckResult:
        return await self._run(
            "check_preset",
            {
                "preset_id": preset_id,
                "product_context": product_context,
                "retriever": retriever,
                "tenant_scope": tenant_scope,
            },
            on_progress,
        )

    async def check_batch(
        self,
        items: list[tuple[str, bytes]],
        *,
        batch_id: str | None = None,
        include_rewrite: bool = True,
        variants: int = 3,
        user_feedback: list[str] | None = None,
        on_progress: ProgressCallback | None = None,
        product_context: ProductContext | None = None,
        retriever: Any = None,
        tenant_scope: Any = None,
    ) -> BatchComplianceReport:
        parser_agent.validate_batch_limits([len(data) for _, data in items])
        self.calls.append(
            (
                "check_batch",
                {
                    "count": len(items),
                    "filenames": [name for name, _ in items],
                    "batch_id": batch_id,
                    "product_context": product_context,
                    "retriever": retriever,
                    "tenant_scope": tenant_scope,
                },
            )
        )
        return BatchComplianceReport(
            batch_id=batch_id,
            items=tuple(
                BatchItemReport(
                    filename=name,
                    image_size=(600, 400),
                    report=_sample_report(creative_id=name),
                )
                for name, _ in items
            ),
        )

    def approve(
        self,
        report: ComplianceReport,
        feedback: list[str] | None = None,
    ) -> tuple[Path, int]:
        raise AssertionError("RBAC mode must store approvals in DB, not local filesystem")


def _make_docx_bytes(text: str) -> bytes:
    document = docx.Document()
    for line in text.splitlines():
        document.add_paragraph(line)
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def _make_pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    data = bytes(doc.tobytes())
    doc.close()
    return data


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def rbac_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[dict[str, Any]]:
    monkeypatch.setenv("PHARMA_AD_JWT_SECRET", _JWT_SECRET)
    monkeypatch.setenv("PHARMA_AD_AUTH_MODE", "rbac")

    db_path = tmp_path / "rbac_test.db"
    engine = create_db_engine(f"sqlite+aiosqlite:///{db_path}")
    await init_schema(engine)
    session_factory = create_session_factory(engine)

    async with session_factory() as session:
        org_a = Organization(name="Фарма А", slug="pharma-a", retention_days=30)
        org_b = Organization(name="Фарма Б", slug="pharma-b", retention_days=14)
        session.add_all([org_a, org_b])
        await session.flush()

        brand_a1 = Brand(org_id=org_a.id, name="Бренд А1")
        brand_a2 = Brand(org_id=org_a.id, name="Бренд А2")
        brand_b1 = Brand(org_id=org_b.id, name="Бренд Б1")
        session.add_all([brand_a1, brand_a2, brand_b1])
        await session.flush()

        prod_a1 = Product(
            org_id=org_a.id,
            brand_id=brand_a1.id,
            name="ТераФарм",
            inn="ибупрофен",
            drug_class="OTC",
            stopwords_json=["чудо-средство"],
        )
        prod_a2 = Product(
            org_id=org_a.id,
            brand_id=brand_a2.id,
            name="КардиоНорм",
            inn="бисопролол",
            drug_class="RX",
            stopwords_json=[],
        )
        prod_b1 = Product(
            org_id=org_b.id,
            brand_id=brand_b1.id,
            name="ЧужойПрепарат",
            inn="парацетамол",
            drug_class="OTC",
            stopwords_json=[],
        )
        session.add_all([prod_a1, prod_a2, prod_b1])
        await session.flush()

        pw_hash = hash_password("StrongPass123!")
        admin_a = User(
            org_id=org_a.id,
            email="admin@a.ru",
            full_name="Админ А",
            password_hash=pw_hash,
        )
        reviewer_a = User(
            org_id=org_a.id,
            email="reviewer@a.ru",
            full_name="Ревьюер А",
            password_hash=pw_hash,
        )
        author_a1 = User(
            org_id=org_a.id,
            email="author@a.ru",
            full_name="Автор А1",
            password_hash=pw_hash,
        )
        mixed_a = User(
            org_id=org_a.id,
            email="mixed@a.ru",
            full_name="Смешанный А",
            password_hash=pw_hash,
        )
        inactive_a = User(
            org_id=org_a.id,
            email="inactive@a.ru",
            full_name="Отключенный",
            password_hash=pw_hash,
            is_active=False,
        )
        admin_b = User(
            org_id=org_b.id,
            email="admin@b.ru",
            full_name="Админ Б",
            password_hash=pw_hash,
        )
        session.add_all([admin_a, reviewer_a, author_a1, mixed_a, inactive_a, admin_b])
        await session.flush()

        session.add_all(
            [
                Membership(user_id=admin_a.id, org_id=org_a.id, brand_id=None, role="admin"),
                Membership(user_id=reviewer_a.id, org_id=org_a.id, brand_id=None, role="reviewer"),
                Membership(user_id=author_a1.id, org_id=org_a.id, brand_id=brand_a1.id, role="author"),
                Membership(user_id=mixed_a.id, org_id=org_a.id, brand_id=brand_a1.id, role="author"),
                Membership(user_id=mixed_a.id, org_id=org_a.id, brand_id=brand_a2.id, role="reviewer"),
                Membership(user_id=inactive_a.id, org_id=org_a.id, brand_id=None, role="admin"),
                Membership(user_id=admin_b.id, org_id=org_b.id, brand_id=None, role="admin"),
            ]
        )

        run_b1 = CheckRun(
            org_id=org_b.id,
            brand_id=brand_b1.id,
            product_id=prod_b1.id,
            user_id=admin_b.id,
            source_kind="text",
            creative_sha256=hashlib.sha256(b"org-b-secret").hexdigest(),
            is_compliant=False,
            critical_count=1,
            report_json=_sample_report(creative_id="org-b-run").model_dump(mode="json"),
        )
        run_a2 = CheckRun(
            org_id=org_a.id,
            brand_id=brand_a2.id,
            product_id=prod_a2.id,
            user_id=reviewer_a.id,
            source_kind="text",
            creative_sha256=hashlib.sha256(b"brand-a2-run").hexdigest(),
            is_compliant=True,
            critical_count=0,
            report_json=_sample_report(creative_id="brand-a2-run").model_dump(mode="json"),
        )
        session.add_all([run_b1, run_a2])
        await session.commit()

        ids = {
            "org_a": org_a.id,
            "org_b": org_b.id,
            "brand_a1": brand_a1.id,
            "brand_a2": brand_a2.id,
            "brand_b1": brand_b1.id,
            "prod_a1": prod_a1.id,
            "prod_a2": prod_a2.id,
            "prod_b1": prod_b1.id,
            "admin_a": admin_a.id,
            "reviewer_a": reviewer_a.id,
            "author_a1": author_a1.id,
            "mixed_a": mixed_a.id,
            "admin_b": admin_b.id,
            "run_b1": run_b1.id,
            "run_a2": run_a2.id,
        }

    tokens = {
        "admin_a": create_access_token(ids["admin_a"], ids["org_a"], "admin"),
        "reviewer_a": create_access_token(ids["reviewer_a"], ids["org_a"], "reviewer"),
        "author_a1": create_access_token(ids["author_a1"], ids["org_a"], "author"),
        "mixed_a": create_access_token(ids["mixed_a"], ids["org_a"], "reviewer"),
        "admin_b": create_access_token(ids["admin_b"], ids["org_b"], "admin"),
    }

    embed_calls: list[list[str]] = []

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        embed_calls.append(list(texts))
        return [[0.1] * EMBEDDING_DIM for _ in texts]

    from pharma_ad_compliance.server import create_app

    stub = _StubService()
    app = create_app(
        service=stub,  # type: ignore[arg-type]
        auth_mode="rbac",
        session_factory=session_factory,
        embed_fn=fake_embed,
    )
    yield {
        "app": app,
        "client": TestClient(app),
        "stub": stub,
        "session_factory": session_factory,
        "ids": ids,
        "tokens": tokens,
        "embed_calls": embed_calls,
    }
    await engine.dispose()


async def test_health_login_me_and_token_validation(rbac_env: dict[str, Any]) -> None:
    client: TestClient = rbac_env["client"]
    ids: dict[str, UUID] = rbac_env["ids"]
    session_factory = rbac_env["session_factory"]

    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["auth_mode"] == "openai_compatible"
    assert health.json()["api_auth_mode"] == "rbac"

    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/presets").status_code == 401

    bad_pw = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@a.ru", "password": "wrong"},
    )
    assert bad_pw.status_code == 401

    inactive = client.post(
        "/api/v1/auth/login",
        json={"email": "inactive@a.ru", "password": "StrongPass123!"},
    )
    assert inactive.status_code == 401

    expired = jwt.encode(
        {
            "sub": str(ids["admin_a"]),
            "org_id": str(ids["org_a"]),
            "role": "admin",
            "exp": int((datetime.now(UTC) - timedelta(minutes=5)).timestamp()),
        },
        _JWT_SECRET,
        algorithm="HS256",
    )
    assert client.get("/api/v1/auth/me", headers=_auth_header(expired)).status_code == 401

    login = client.post(
        "/api/v1/auth/login",
        json={"email": "  ADMIN@A.RU ", "password": "StrongPass123!"},
    )
    assert login.status_code == 200
    login_body = login.json()
    assert login_body["token_type"] == "bearer"
    assert login_body["user"]["role"] == "admin"
    assert login_body["user"]["org_name"] == "Фарма А"

    me = client.get("/api/v1/auth/me", headers=_auth_header(login_body["access_token"]))
    assert me.status_code == 200
    assert me.json()["email"] == "admin@a.ru"
    assert me.json()["brand_ids"] is None

    async with session_factory() as session:
        logs = (
            await session.execute(select(AuditLog).where(AuditLog.action == "auth.login"))
        ).scalars().all()
        assert len(logs) == 1
        assert logs[0].user_id == ids["admin_a"]


async def test_author_cannot_approve_report_or_upload_ohlp(rbac_env: dict[str, Any]) -> None:
    client: TestClient = rbac_env["client"]
    ids: dict[str, UUID] = rbac_env["ids"]
    tokens: dict[str, str] = rbac_env["tokens"]
    session_factory = rbac_env["session_factory"]

    ohlp_text = (
        "4.1 Показания к применению\nСимптоматическое лечение боли.\n"
        "4.3 Противопоказания\nГиперчувствительность.\n"
        "4.8 Нежелательные реакции\nВозможна тошнота."
    )
    report_payload = _sample_report().model_dump(mode="json")

    author_hdr = _auth_header(tokens["author_a1"])
    assert (
        client.post(
            "/api/v1/reports/approve",
            headers=author_hdr,
            json={"report": report_payload, "brand_id": str(ids["brand_a1"])},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/products/{ids['prod_a1']}/ohlp",
            headers=author_hdr,
            data={"version_label": "v1", "text": ohlp_text},
        ).status_code
        == 403
    )
    assert (
        client.put(
            f"/api/v1/products/{ids['prod_a1']}/stopwords",
            headers=author_hdr,
            json={"stopwords": ["запрещено"]},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/brands",
            headers=author_hdr,
            json={"name": "Новый Бренд"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/products",
            headers=author_hdr,
            json={"brand_id": str(ids["brand_a1"]), "name": "Новый Препарат"},
        ).status_code
        == 403
    )

    reviewer_hdr = _auth_header(tokens["reviewer_a"])
    admin_hdr = _auth_header(tokens["admin_a"])

    # Brand creation requires admin; reviewer cannot create brands.
    assert (
        client.post(
            "/api/v1/brands",
            headers=reviewer_hdr,
            json={"name": "НельзяРевьюеру"},
        ).status_code
        == 403
    )
    brand_resp = client.post(
        "/api/v1/brands",
        headers=admin_hdr,
        json={"name": "Бренд А3", "description": "Кардиология"},
    )
    assert brand_resp.status_code == 201
    new_brand_id = brand_resp.json()["id"]

    prod_resp = client.post(
        "/api/v1/products",
        headers=reviewer_hdr,
        json={
            "brand_id": new_brand_id,
            "name": "АнгиоФарм",
            "inn": "амлодипин",
            "drug_class": "RX",
            "stopwords": ["100% эффект"],
        },
    )
    assert prod_resp.status_code == 201
    new_prod_id = prod_resp.json()["id"]

    sw_resp = client.put(
        f"/api/v1/products/{new_prod_id}/stopwords",
        headers=reviewer_hdr,
        json={"stopwords": ["гарантия", "панацея", "  "]},
    )
    assert sw_resp.status_code == 200
    assert sw_resp.json()["stopwords"] == ["гарантия", "панацея"]

    ohlp_resp = client.post(
        f"/api/v1/products/{new_prod_id}/ohlp",
        headers=reviewer_hdr,
        data={"version_label": "2026-01", "effective_date": "2026-01-15", "text": ohlp_text},
    )
    assert ohlp_resp.status_code == 201
    ohlp_body = ohlp_resp.json()
    assert ohlp_body["chunks_count"] == 3
    assert ohlp_body["embeddings_computed"] is True
    assert set(ohlp_body["sections"]) == {"4.1", "4.3", "4.8"}

    approve_resp = client.post(
        "/api/v1/reports/approve",
        headers=reviewer_hdr,
        json={"report": report_payload, "feedback": ["Одобрено юристом"], "brand_id": new_brand_id},
    )
    assert approve_resp.status_code == 200
    assert approve_resp.json()["approved_reports_count"] == 1
    assert approve_resp.json()["entry_id"]

    async with session_factory() as session:
        chunks = (await session.execute(select(OhlpChunk))).scalars().all()
        assert len(chunks) == 3
        assert all(c.embedding == [0.1] * EMBEDDING_DIM for c in chunks)

        kb = (await session.execute(select(KnowledgeEntry))).scalars().all()
        assert len(kb) == 1
        assert kb[0].org_id == ids["org_a"]
        assert kb[0].source == "approved"
        assert kb[0].embedding == [0.1] * EMBEDDING_DIM

        actions = set((await session.execute(select(AuditLog.action))).scalars().all())
        assert {
            "brand.create",
            "product.create",
            "product.stopwords.update",
            "ohlp.upload",
            "report.approve",
        }.issubset(actions)


async def test_mixed_brand_roles_prevent_privilege_escalation(rbac_env: dict[str, Any]) -> None:
    client: TestClient = rbac_env["client"]
    ids: dict[str, UUID] = rbac_env["ids"]
    tokens: dict[str, str] = rbac_env["tokens"]

    mixed_hdr = _auth_header(tokens["mixed_a"])
    report_payload = _sample_report().model_dump(mode="json")

    # Author on brand A1 -> forbidden on brand A1 mutations.
    assert (
        client.put(
            f"/api/v1/products/{ids['prod_a1']}/stopwords",
            headers=mixed_hdr,
            json={"stopwords": ["x"]},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/products/{ids['prod_a1']}/ohlp",
            headers=mixed_hdr,
            data={"version_label": "v1", "text": "4.1 Показания\nТест."},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/reports/approve",
            headers=mixed_hdr,
            json={"report": report_payload, "brand_id": str(ids["brand_a1"])},
        ).status_code
        == 403
    )
    # Org-wide approve without brand_id is also forbidden for brand-scoped user.
    assert (
        client.post(
            "/api/v1/reports/approve",
            headers=mixed_hdr,
            json={"report": report_payload},
        ).status_code
        == 403
    )

    # Reviewer on brand A2 -> allowed on brand A2.
    assert (
        client.put(
            f"/api/v1/products/{ids['prod_a2']}/stopwords",
            headers=mixed_hdr,
            json={"stopwords": ["только для A2"]},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/reports/approve",
            headers=mixed_hdr,
            json={"report": report_payload, "brand_id": str(ids["brand_a2"])},
        ).status_code
        == 200
    )


async def test_cross_tenant_product_and_history_access_denied(rbac_env: dict[str, Any]) -> None:
    client: TestClient = rbac_env["client"]
    ids: dict[str, UUID] = rbac_env["ids"]
    tokens: dict[str, str] = rbac_env["tokens"]

    org_a_hdr = _auth_header(tokens["reviewer_a"])
    author_a1_hdr = _auth_header(tokens["author_a1"])

    # Org A cannot see or touch Org B brands, products, or check runs.
    brands_a = client.get("/api/v1/brands", headers=org_a_hdr).json()
    assert {b["name"] for b in brands_a} == {"Бренд А1", "Бренд А2"}

    products_a = client.get("/api/v1/products", headers=org_a_hdr).json()
    assert {p["name"] for p in products_a} == {"ТераФарм", "КардиоНорм"}

    assert (
        client.get("/api/v1/products", headers=org_a_hdr, params={"brand_id": str(ids["brand_b1"])}).json()
        == []
    )
    assert (
        client.put(
            f"/api/v1/products/{ids['prod_b1']}/stopwords",
            headers=org_a_hdr,
            json={"stopwords": ["hack"]},
        ).status_code
        in (403, 404)
    )
    assert (
        client.post(
            f"/api/v1/products/{ids['prod_b1']}/ohlp",
            headers=org_a_hdr,
            data={"version_label": "v1", "text": "4.1 Показания\nВзлом."},
        ).status_code
        in (403, 404)
    )
    assert (
        client.post(
            "/api/v1/check",
            headers=org_a_hdr,
            data={"mode": "text", "text": "Тест", "product_id": str(ids["prod_b1"])},
        ).status_code
        in (403, 404)
    )
    assert (
        client.post(
            "/api/v1/check/stream",
            headers=org_a_hdr,
            data={"mode": "text", "text": "Тест", "product_id": str(ids["prod_b1"])},
        ).status_code
        in (403, 404)
    )
    assert (
        client.post(
            "/api/v1/check/batch",
            headers=org_a_hdr,
            data={"product_id": str(ids["prod_b1"])},
            files=[("files[]", ("a.png", b"\x89PNGfake", "image/png"))],
        ).status_code
        in (403, 404)
    )
    history_a = client.get("/api/v1/history", headers=org_a_hdr).json()
    assert [row["id"] for row in history_a] == [str(ids["run_a2"])]

    assert (
        client.get(f"/api/v1/history/{ids['run_b1']}", headers=org_a_hdr).status_code
        in (403, 404)
    )
    assert (
        client.post(
            "/api/v1/reports/passport",
            headers=org_a_hdr,
            json={"check_run_id": str(ids["run_b1"]), "format": "pdf"},
        ).status_code
        in (403, 404)
    )
    assert (
        client.post(
            "/api/v1/reports/approve",
            headers=org_a_hdr,
            json={
                "report": _sample_report().model_dump(mode="json"),
                "check_run_id": str(ids["run_b1"]),
            },
        ).status_code
        in (403, 404)
    )

    # Intra-org brand isolation: author assigned only to brand A1 cannot see brand A2.
    assert [b["name"] for b in client.get("/api/v1/brands", headers=author_a1_hdr).json()] == [
        "Бренд А1"
    ]
    assert client.get("/api/v1/history", headers=author_a1_hdr).json() == []
    assert (
        client.get(f"/api/v1/history/{ids['run_a2']}", headers=author_a1_hdr).status_code
        in (403, 404)
    )
    assert (
        client.post(
            "/api/v1/check",
            headers=author_a1_hdr,
            data={"mode": "text", "text": "Тест", "product_id": str(ids["prod_a2"])},
        ).status_code
        in (403, 404)
    )


async def test_ohlp_upload_docx_pdf_and_embedding_degradation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PHARMA_AD_JWT_SECRET", _JWT_SECRET)
    engine = create_db_engine(f"sqlite+aiosqlite:///{tmp_path / 'embed_fail.db'}")
    await init_schema(engine)
    session_factory = create_session_factory(engine)

    try:
        async with session_factory() as session:
            org = Organization(name="ТестОрг", slug="test-org")
            session.add(org)
            await session.flush()
            brand = Brand(org_id=org.id, name="Бренд")
            session.add(brand)
            await session.flush()
            prod = Product(org_id=org.id, brand_id=brand.id, name="Препарат")
            session.add(prod)
            await session.flush()
            user = User(org_id=org.id, email="r@t.ru", password_hash=hash_password("pw"))
            session.add(user)
            await session.flush()
            session.add(Membership(user_id=user.id, org_id=org.id, brand_id=None, role="reviewer"))
            await session.commit()
            org_id, brand_id, prod_id, user_id = org.id, brand.id, prod.id, user.id

        async def broken_embed(_texts: list[str]) -> list[list[float]]:
            raise EmbeddingError("embedding server down")

        from pharma_ad_compliance.server import create_app

        app = create_app(
            service=_StubService(),  # type: ignore[arg-type]
            auth_mode="rbac",
            session_factory=session_factory,
            embed_fn=broken_embed,
        )
        client = TestClient(app)
        hdr = _auth_header(create_access_token(user_id, org_id, "reviewer"))

        docx_bytes = _make_docx_bytes(
            "4.1 Показания к применению\nСнижение температуры.\n"
            "4.3 Противопоказания\nЯзвенная болезнь."
        )
        r_docx = client.post(
            f"/api/v1/products/{prod_id}/ohlp",
            headers=hdr,
            data={"version_label": "docx-v1"},
            files={
                "file": (
                    "ohlp.docx",
                    docx_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert r_docx.status_code == 201
        assert r_docx.json()["chunks_count"] == 2
        assert r_docx.json()["embeddings_computed"] is False

        pdf_bytes = _make_pdf_bytes(
            "4.1 Показания к применению\nHeadache relief.\n"
            "4.3 Противопоказания\nAllergy."
        )
        r_pdf = client.post(
            f"/api/v1/products/{prod_id}/ohlp",
            headers=hdr,
            data={"version_label": "pdf-v2"},
            files={"file": ("ohlp.pdf", pdf_bytes, "application/pdf")},
        )
        assert r_pdf.status_code == 201
        assert r_pdf.json()["embeddings_computed"] is False

        # Approval also degrades gracefully when embedding endpoint is unavailable.
        r_app = client.post(
            "/api/v1/reports/approve",
            headers=hdr,
            json={"report": _sample_report().model_dump(mode="json"), "brand_id": str(brand_id)},
        )
        assert r_app.status_code == 200

        async with session_factory() as session:
            versions = (await session.execute(select(OhlpVersion))).scalars().all()
            assert len(versions) == 2
            chunks = (await session.execute(select(OhlpChunk))).scalars().all()
            assert chunks and all(c.embedding is None for c in chunks)
            kb = (await session.execute(select(KnowledgeEntry))).scalars().all()
            assert len(kb) == 1 and kb[0].embedding is None
    finally:
        await engine.dispose()


async def test_check_stream_docx_pptx_and_product_context_persistence(
    rbac_env: dict[str, Any],
) -> None:
    client: TestClient = rbac_env["client"]
    stub: _StubService = rbac_env["stub"]
    ids: dict[str, UUID] = rbac_env["ids"]
    tokens: dict[str, str] = rbac_env["tokens"]
    session_factory = rbac_env["session_factory"]

    reviewer_hdr = _auth_header(tokens["reviewer_a"])
    author_hdr = _auth_header(tokens["author_a1"])

    # Seed an active ОХЛП version for prod_a1.
    r_ohlp = client.post(
        f"/api/v1/products/{ids['prod_a1']}/ohlp",
        headers=reviewer_hdr,
        data={"version_label": "v2026", "text": "4.1 Показания к применению\nБоль и жар."},
    )
    assert r_ohlp.status_code == 201

    # Brand-restricted author omitting product_id is rejected before running LLM.
    r_missing_prod = client.post(
        "/api/v1/check",
        headers=author_hdr,
        data={"mode": "text", "text": "Тестовый текст."},
    )
    assert r_missing_prod.status_code == 400
    assert stub.calls == []

    # Check with product_id passes ProductContext, retriever, tenant_scope and persists CheckRun.
    r_check = client.post(
        "/api/v1/check",
        headers=author_hdr,
        data={"mode": "text", "text": "Тестовый текст.", "product_id": str(ids["prod_a1"])},
    )
    assert r_check.status_code == 200
    run_id = r_check.headers.get("x-check-run-id")
    assert run_id
    method, kwargs = stub.calls[-1]
    assert method == "check_text"
    ctx: ProductContext = kwargs["product_context"]
    assert ctx.name == "ТераФарм"
    assert ctx.ohlp_version_label == "v2026"
    assert ctx.stopwords == ("чудо-средство",)
    assert len(ctx.ohlp_sections) == 1
    assert kwargs["retriever"] is not None
    assert kwargs["tenant_scope"].org_id == ids["org_a"]

    # DOCX and PPTX modes dispatch properly.
    r_docx = client.post(
        "/api/v1/check",
        headers=reviewer_hdr,
        data={"mode": "docx"},
        files={
            "file": (
                "press.docx",
                b"PK-fake-docx",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert r_docx.status_code == 200
    assert stub.calls[-1][1]["kind"] == "docx"

    r_pptx = client.post(
        "/api/v1/check",
        headers=reviewer_hdr,
        data={"mode": "pptx"},
        files={
            "file": (
                "deck.pptx",
                b"PK-fake-pptx",
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            )
        },
    )
    assert r_pptx.status_code == 200
    assert stub.calls[-1][1]["kind"] == "pptx"

    # Streaming check persists CheckRun + AuditLog and emits check_run_id in result SSE frame.
    r_stream = client.post(
        "/api/v1/check/stream",
        headers=author_hdr,
        data={"mode": "text", "text": "Стрим проверка.", "product_id": str(ids["prod_a1"])},
    )
    assert r_stream.status_code == 200
    assert "event: result" in r_stream.text
    result_frame = [
        block
        for block in r_stream.text.strip().split("\n\n")
        if block.startswith("event: result")
    ][-1]
    result_data_line = next(
        line for line in result_frame.splitlines() if line.startswith("data:")
    )
    stream_payload = json.loads(result_data_line.removeprefix("data:").strip())
    stream_run_id = stream_payload.get("check_run_id")
    assert stream_run_id

    history = client.get("/api/v1/history", headers=author_hdr).json()
    assert len(history) == 2
    assert {row["id"] for row in history} == {run_id, stream_run_id}

    detail = client.get(f"/api/v1/history/{run_id}", headers=author_hdr)
    assert detail.status_code == 200
    assert detail.json()["report_json"]["drug_class"] == "OTC"

    async with session_factory() as session:
        logs = (
            await session.execute(select(AuditLog).where(AuditLog.action == "check.run"))
        ).scalars().all()
        assert len(logs) == 4


async def _call_asgi(
    app: Any,
    *,
    method: str,
    path: str,
    headers: list[tuple[bytes, bytes]],
    chunks: list[bytes],
) -> tuple[int, dict[bytes, bytes], bytes, int]:
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": headers,
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
    }
    receive_calls = 0
    chunk_iter = iter(chunks)

    async def receive() -> dict[str, Any]:
        nonlocal receive_calls
        receive_calls += 1
        try:
            body = next(chunk_iter)
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.request", "body": body, "more_body": receive_calls < len(chunks)}

    status_code = 0
    resp_headers: dict[bytes, bytes] = {}
    body_parts: list[bytes] = []

    async def send(message: dict[str, Any]) -> None:
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
            for key, value in message.get("headers", []):
                resp_headers[key.lower()] = value
        elif message["type"] == "http.response.body":
            body_parts.append(message.get("body", b""))

    await app(scope, receive, send)
    return status_code, resp_headers, b"".join(body_parts), receive_calls


async def test_batch_endpoint_rejects_over_20_files_or_over_total_cap_with_413(
    rbac_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pharma_ad_compliance.server as server_mod

    client: TestClient = rbac_env["client"]
    app = rbac_env["app"]
    stub: _StubService = rbac_env["stub"]
    ids: dict[str, UUID] = rbac_env["ids"]
    tokens: dict[str, str] = rbac_env["tokens"]
    hdr = _auth_header(tokens["reviewer_a"])

    # Valid batch with files[] persists CheckRun and returns BatchComplianceReport.
    r_ok = client.post(
        "/api/v1/check/batch",
        headers=hdr,
        data={"batch_id": "camp-1", "product_id": str(ids["prod_a1"])},
        files=[
            ("files[]", ("b1.png", b"\x89PNG-1", "image/png")),
            ("files[]", ("b2.png", b"\x89PNG-2", "image/png")),
        ],
    )
    assert r_ok.status_code == 200
    assert r_ok.headers.get("x-check-run-id")
    parsed_batch = BatchComplianceReport.model_validate(r_ok.json())
    assert parsed_batch.batch_id == "camp-1"
    assert len(parsed_batch.items) == 2
    assert stub.calls[-1][1]["retriever"] is None

    # >20 files rejected with HTTP 413.
    stub.calls.clear()
    too_many = [("files[]", (f"img-{i}.png", b"\x89PNG", "image/png")) for i in range(21)]
    r_21 = client.post("/api/v1/check/batch", headers=hdr, files=too_many)
    assert r_21.status_code == 413
    assert stub.calls == []

    # Pre-parse ASGI guard enforces batch Content-Length cap before reading body.
    monkeypatch.setattr(parser_agent, "MAX_BATCH_TOTAL_BYTES", 100)
    monkeypatch.setattr(parser_agent, "MAX_FILE_BYTES", 64)
    monkeypatch.setattr(server_mod, "_MULTIPART_OVERHEAD_BYTES", 50)

    status, _h, body, recv_calls = await _call_asgi(
        app,
        method="POST",
        path="/api/v1/check/batch",
        headers=[
            (b"authorization", f"Bearer {tokens['reviewer_a']}".encode("ascii")),
            (b"content-type", b"multipart/form-data; boundary=----b"),
            (b"content-length", b"151"),  # 100 + 50 + 1
        ],
        chunks=[b"never-read"],
    )
    assert status == 413
    assert "лимит" in json.loads(body.decode("utf-8"))["detail"].lower()
    assert recv_calls == 0

    # Chunked batch upload aborts mid-stream without reading trailing chunks.
    status2, _h2, _b2, recv_calls2 = await _call_asgi(
        app,
        method="POST",
        path="/api/v1/check/batch",
        headers=[
            (b"authorization", f"Bearer {tokens['reviewer_a']}".encode("ascii")),
            (b"content-type", b"multipart/form-data; boundary=----b"),
        ],
        chunks=[b"A" * 100, b"B" * 100, b"C" * 100],
    )
    assert status2 == 413
    assert recv_calls2 == 2

    # Unauthenticated batch request fails with 401 before reading body.
    status3, h3, _b3, recv_calls3 = await _call_asgi(
        app,
        method="POST",
        path="/api/v1/check/batch",
        headers=[
            (b"content-type", b"multipart/form-data; boundary=----b"),
            (b"content-length", b"999999999"),
        ],
        chunks=[b"never-read"],
    )
    assert status3 == 401
    assert h3[b"www-authenticate"] == b"Bearer"
    assert recv_calls3 == 0

    # Single-file ОХЛП upload endpoint stays capped at MAX_FILE_BYTES + overhead.
    status4, _h4, _b4, recv_calls4 = await _call_asgi(
        app,
        method="POST",
        path=f"/api/v1/products/{ids['prod_a1']}/ohlp",
        headers=[
            (b"authorization", f"Bearer {tokens['reviewer_a']}".encode("ascii")),
            (b"content-type", b"multipart/form-data; boundary=----b"),
            (b"content-length", b"115"),  # 64 + 50 + 1
        ],
        chunks=[b"never-read"],
    )
    assert status4 == 413
    assert recv_calls4 == 0


def test_passport_endpoint_returns_valid_pdf_with_attachment_header(
    rbac_env: dict[str, Any],
) -> None:
    client: TestClient = rbac_env["client"]
    ids: dict[str, UUID] = rbac_env["ids"]
    tokens: dict[str, str] = rbac_env["tokens"]
    hdr = _auth_header(tokens["reviewer_a"])

    report = _sample_report()

    # In RBAC mode, omitting check_run_id must be rejected (HTTP 400).
    r_missing = client.post(
        "/api/v1/reports/passport",
        headers=hdr,
        json={"report": report.model_dump(mode="json"), "format": "pdf"},
    )
    assert r_missing.status_code == 400
    assert "check_run_id" in r_missing.json()["detail"]

    # CheckRun lookup inside authorized org returns authoritative PDF and HTML.
    r_run_pdf = client.post(
        "/api/v1/reports/passport",
        headers=hdr,
        json={
            "check_run_id": str(ids["run_a2"]),
            "format": "pdf",
            "waiver_note": "Согласовано под ответственность бренд-директора.",
            "passport_id": 'PP-1"\r\nX-Injected: yes',
        },
    )
    assert r_run_pdf.status_code == 200
    assert r_run_pdf.headers["content-type"].startswith("application/pdf")
    assert r_run_pdf.content.startswith(b"%PDF-")
    assert "attachment;" in r_run_pdf.headers["content-disposition"]
    assert 'filename="passport-' in r_run_pdf.headers["content-disposition"]
    assert "\r" not in r_run_pdf.headers["content-disposition"]
    assert "x-injected" not in {k.lower() for k in r_run_pdf.headers}
    assert r_run_pdf.headers["x-content-type-options"] == "nosniff"

    # HTML export escapes untrusted waiver note.
    r_html = client.post(
        "/api/v1/reports/passport",
        headers=hdr,
        json={
            "check_run_id": str(ids["run_a2"]),
            "format": "html",
            "waiver_note": "<script>alert(1)</script>",
        },
    )
    assert r_html.status_code == 200
    assert r_html.headers["content-type"].startswith("text/html")
    assert "<script>alert(1)</script>" not in r_html.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r_html.text

    # BatchComplianceReport passport PDF + batch_item_index drill-down.
    r_batch_check = client.post(
        "/api/v1/check/batch",
        headers=hdr,
        data={"batch_id": "b-pass", "product_id": str(ids["prod_a1"])},
        files=[
            ("files[]", ("one.png", b"\x89PNG-1", "image/png")),
            ("files[]", ("two.png", b"\x89PNG-2", "image/png")),
        ],
    )
    assert r_batch_check.status_code == 200
    batch_run_id = r_batch_check.headers["x-check-run-id"]

    r_batch = client.post(
        "/api/v1/reports/passport",
        headers=hdr,
        json={"check_run_id": batch_run_id, "format": "pdf"},
    )
    assert r_batch.status_code == 200
    assert r_batch.content.startswith(b"%PDF-")

    r_item_html = client.post(
        "/api/v1/reports/passport",
        headers=hdr,
        json={"check_run_id": batch_run_id, "batch_item_index": 1, "format": "html"},
    )
    assert r_item_html.status_code == 200
    assert "Один креатив" in r_item_html.text
    assert "Фарма А" in r_item_html.text
    assert "ТераФарм" in r_item_html.text

    r_item_pdf = client.post(
        "/api/v1/reports/passport",
        headers=hdr,
        json={"check_run_id": batch_run_id, "batch_item_index": 0, "format": "pdf"},
    )
    assert r_item_pdf.status_code == 200
    assert r_item_pdf.content.startswith(b"%PDF-")

    assert (
        client.post(
            "/api/v1/reports/passport",
            headers=hdr,
            json={"check_run_id": batch_run_id, "batch_item_index": 9, "format": "html"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v1/reports/passport",
            headers=hdr,
            json={"check_run_id": str(ids["run_a2"]), "batch_item_index": 0, "format": "html"},
        ).status_code
        == 400
    )


def test_rbac_middleware_does_not_collide_with_api_token(
    rbac_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PHARMA_AD_API_TOKEN", "legacy-static-token")
    client: TestClient = rbac_env["client"]
    tokens: dict[str, str] = rbac_env["tokens"]

    # JWT succeeds even though PHARMA_AD_API_TOKEN is set to something else.
    assert client.get("/api/v1/auth/me", headers=_auth_header(tokens["admin_a"])).status_code == 200
    # Legacy static token is rejected in RBAC mode.
    assert client.get("/api/v1/auth/me", headers=_auth_header("legacy-static-token")).status_code == 401


def test_local_mode_disables_rbac_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    from pharma_ad_compliance.server import create_app

    monkeypatch.delenv("PHARMA_AD_AUTH_MODE", raising=False)
    monkeypatch.delenv("PHARMA_AD_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    app = create_app(service=_StubService())  # type: ignore[arg-type]
    client = TestClient(app)

    assert client.get("/api/v1/health").json()["api_auth_mode"] == "local"
    assert client.get("/api/v1/health").json()["auth_mode"] == "openai_compatible"
    assert client.post("/api/v1/auth/login", json={"email": "a@b.ru", "password": "pw"}).status_code == 404
    assert client.get("/api/v1/auth/me").status_code == 404
    assert client.get("/api/v1/brands").status_code == 404
    assert client.get("/api/v1/products").status_code == 404
    assert client.get("/api/v1/history").status_code == 404


def test_passport_check_run_id_ignores_client_spoofed_metadata(
    rbac_env: dict[str, Any],
) -> None:
    client: TestClient = rbac_env["client"]
    ids: dict[str, UUID] = rbac_env["ids"]
    tokens: dict[str, str] = rbac_env["tokens"]
    hdr = _auth_header(tokens["reviewer_a"])

    ohlp_resp = client.post(
        f"/api/v1/products/{ids['prod_a1']}/ohlp",
        headers=hdr,
        data={"version_label": "AUTH-OHLP-v9", "text": "4.1 Показания\nБоль."},
    )
    assert ohlp_resp.status_code == 201

    check_resp = client.post(
        "/api/v1/check",
        headers=hdr,
        data={"mode": "text", "text": "Авторский текст", "product_id": str(ids["prod_a1"])},
    )
    assert check_resp.status_code == 200
    run_id = check_resp.headers["x-check-run-id"]
    expected_sha = hashlib.sha256("Авторский текст".encode()).hexdigest()

    resp = client.post(
        "/api/v1/reports/passport",
        headers=hdr,
        json={
            "check_run_id": run_id,
            "format": "html",
            "org_name": "FORGED_ORG",
            "brand_name": "FORGED_BRAND",
            "product_name": "FORGED_PRODUCT",
            "ohlp_version": "FORGED_OHLP",
            "creative_sha256": "0" * 64,
            "passport_id": "FORGED-ID",
            "waiver_note": "Обоснованное исключение MLR.",
        },
    )
    assert resp.status_code == 200
    html = resp.text
    for forged in (
        "FORGED_ORG",
        "FORGED_BRAND",
        "FORGED_PRODUCT",
        "FORGED_OHLP",
        "0" * 64,
        "FORGED-ID",
    ):
        assert forged not in html
    assert "Фарма А" in html
    assert "Бренд А1" in html
    assert "ТераФарм" in html
    assert "AUTH-OHLP-v9" in html
    assert expected_sha in html
    assert "Обоснованное исключение MLR." in html
    assert "FORGED-ID" not in resp.headers["content-disposition"]


async def test_short_lived_session_retriever_closes_session_before_llm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import asynccontextmanager

    from pharma_ad_compliance.auth import TenantScope
    from pharma_ad_compliance.server import create_app

    monkeypatch.setenv("PHARMA_AD_JWT_SECRET", _JWT_SECRET)
    engine = create_db_engine(f"sqlite+aiosqlite:///{tmp_path / 'short_session.db'}")
    await init_schema(engine)
    raw_factory = create_session_factory(engine)
    active_sessions = 0
    max_active_during_llm = -1
    observed_ohlp_count = 0

    class _TrackingSessionFactory:
        @asynccontextmanager
        async def __call__(self) -> AsyncIterator[Any]:
            nonlocal active_sessions
            active_sessions += 1
            try:
                async with raw_factory() as session:
                    yield session
            finally:
                active_sessions -= 1

    tracking_factory = _TrackingSessionFactory()

    class _SessionSpyService(_StubService):
        async def check_text(
            self,
            text: str,
            *,
            include_rewrite: bool = True,
            variants: int = 3,
            user_feedback: list[str] | None = None,
            on_progress: ProgressCallback | None = None,
            product_context: ProductContext | None = None,
            retriever: Any = None,
            tenant_scope: TenantScope | None = None,
        ) -> CheckResult:
            nonlocal max_active_during_llm, observed_ohlp_count
            max_active_during_llm = active_sessions
            assert active_sessions == 0
            assert retriever is not None
            assert tenant_scope is not None
            assert product_context is not None and product_context.product_id is not None
            ctx = await retriever.retrieve(
                scope=tenant_scope,
                query_text=text,
                product_id=UUID(product_context.product_id),
            )
            observed_ohlp_count = len(ctx.ohlp_sections)
            # Session must already be closed immediately after retrieve() returns.
            assert active_sessions == 0
            return self.result

    async def fake_embed(texts: list[str]) -> list[list[float]]:
        return [[0.2] * EMBEDDING_DIM for _ in texts]

    try:
        async with raw_factory() as session:
            org = Organization(name="Орг", slug="org-s")
            session.add(org)
            await session.flush()
            brand = Brand(org_id=org.id, name="Бренд")
            session.add(brand)
            await session.flush()
            prod = Product(org_id=org.id, brand_id=brand.id, name="Преп")
            session.add(prod)
            await session.flush()
            user = User(org_id=org.id, email="u@s.ru", password_hash=hash_password("pw"))
            session.add(user)
            await session.flush()
            session.add(Membership(user_id=user.id, org_id=org.id, brand_id=None, role="reviewer"))
            await session.commit()
            org_id, prod_id, user_id = org.id, prod.id, user.id

        app = create_app(
            service=_SessionSpyService(),  # type: ignore[arg-type]
            auth_mode="rbac",
            session_factory=tracking_factory,  # type: ignore[arg-type]
            embed_fn=fake_embed,
        )
        client = TestClient(app)
        hdr = _auth_header(create_access_token(user_id, org_id, "reviewer"))

        r_ohlp = client.post(
            f"/api/v1/products/{prod_id}/ohlp",
            headers=hdr,
            data={"version_label": "v1", "text": "4.1 Показания к применению\nСнижение боли."},
        )
        assert r_ohlp.status_code == 201

        r_check = client.post(
            "/api/v1/check",
            headers=hdr,
            data={"mode": "text", "text": "Снижение боли", "product_id": str(prod_id)},
        )
        assert r_check.status_code == 200
        assert max_active_during_llm == 0
        assert observed_ohlp_count == 1
        assert active_sessions == 0
    finally:
        await engine.dispose()


async def test_login_offloads_argon2_verification_with_dummy_hash(
    rbac_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    import pharma_ad_compliance.server as server_mod

    client: TestClient = rbac_env["client"]
    to_thread_calls: list[tuple[Any, tuple[Any, ...]]] = []
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        to_thread_calls.append((func, args))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", spy_to_thread)

    # Nonexistent account still runs verify_password off the event loop using the dummy hash.
    r_missing = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@a.ru", "password": "SomePassword!"},
    )
    assert r_missing.status_code == 401
    verify_calls = [args for fn, args in to_thread_calls if fn is server_mod.verify_password]
    assert len(verify_calls) == 1
    assert verify_calls[0][1] == server_mod._dummy_password_hash()

    # Inactive account also runs verify_password off the event loop using the dummy hash.
    r_inactive = client.post(
        "/api/v1/auth/login",
        json={"email": "inactive@a.ru", "password": "StrongPass123!"},
    )
    assert r_inactive.status_code == 401
    verify_calls = [args for fn, args in to_thread_calls if fn is server_mod.verify_password]
    assert len(verify_calls) == 2
    assert verify_calls[1][1] == server_mod._dummy_password_hash()

    # Valid account runs verify_password off the event loop with stored hash.
    r_ok = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@a.ru", "password": "StrongPass123!"},
    )
    assert r_ok.status_code == 200
    verify_calls = [args for fn, args in to_thread_calls if fn is server_mod.verify_password]
    assert len(verify_calls) == 3
    assert verify_calls[2][1] != server_mod._dummy_password_hash()


async def test_passport_persists_and_audits_waiver_note(rbac_env: dict[str, Any]) -> None:
    client: TestClient = rbac_env["client"]
    ids: dict[str, UUID] = rbac_env["ids"]
    tokens: dict[str, str] = rbac_env["tokens"]
    session_factory = rbac_env["session_factory"]
    hdr = _auth_header(tokens["reviewer_a"])

    waiver_text = "Согласовано MLR №42 до 31.12.2026"
    r_first = client.post(
        "/api/v1/reports/passport",
        headers=hdr,
        json={
            "check_run_id": str(ids["run_a2"]),
            "format": "html",
            "waiver_note": f"  {waiver_text}  ",
        },
    )
    assert r_first.status_code == 200
    assert waiver_text in r_first.text

    # History endpoint now exposes persisted waiver_note.
    r_hist = client.get(f"/api/v1/history/{ids['run_a2']}", headers=hdr)
    assert r_hist.status_code == 200
    assert r_hist.json()["waiver_note"] == waiver_text

    # Subsequent export without re-sending waiver_note keeps persisted waiver.
    r_second = client.post(
        "/api/v1/reports/passport",
        headers=hdr,
        json={"check_run_id": str(ids["run_a2"]), "format": "html"},
    )
    assert r_second.status_code == 200
    assert waiver_text in r_second.text

    expected_sha = hashlib.sha256(waiver_text.encode("utf-8")).hexdigest()
    async with session_factory() as session:
        logs = (
            await session.execute(
                select(AuditLog).where(
                    AuditLog.action == "passport.export",
                    AuditLog.resource_id == str(ids["run_a2"]),
                )
            )
        ).scalars().all()
        assert len(logs) == 2
        for log in logs:
            assert log.details_json["has_waiver"] is True
            assert log.details_json["waiver_note"] == waiver_text
            assert log.details_json["waiver_sha256"] == expected_sha


async def test_ohlp_upload_rejects_wrong_embedding_dim_with_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    monkeypatch.setenv("PHARMA_AD_JWT_SECRET", _JWT_SECRET)
    engine = create_db_engine(f"sqlite+aiosqlite:///{tmp_path / 'bad_dim_ohlp.db'}")
    await init_schema(engine)
    session_factory = create_session_factory(engine)
    try:
        async with session_factory() as session:
            org = Organization(name="DimOrg", slug="dim-org")
            session.add(org)
            await session.flush()
            brand = Brand(org_id=org.id, name="DimBrand")
            session.add(brand)
            await session.flush()
            prod = Product(org_id=org.id, brand_id=brand.id, name="DimProd")
            session.add(prod)
            await session.flush()
            user = User(org_id=org.id, email="r@dim.ru", password_hash=hash_password("pw"))
            session.add(user)
            await session.flush()
            session.add(Membership(user_id=user.id, org_id=org.id, brand_id=None, role="reviewer"))
            await session.commit()
            org_id, prod_id, user_id = org.id, prod.id, user.id

        async def embed_768(texts: list[str]) -> list[list[float]]:
            return [[0.1] * 768 for _ in texts]

        from pharma_ad_compliance.server import create_app

        app = create_app(
            service=_StubService(),  # type: ignore[arg-type]
            auth_mode="rbac",
            session_factory=session_factory,
            embed_fn=embed_768,
        )
        client = TestClient(app)
        hdr = _auth_header(create_access_token(user_id, org_id, "reviewer"))
        with caplog.at_level(logging.WARNING, logger="pharma_ad_compliance.server"):
            resp = client.post(
                f"/api/v1/products/{prod_id}/ohlp",
                headers=hdr,
                data={"version_label": "v-768", "text": "4.1 Показания\nБоль."},
            )
        assert resp.status_code == 201
        assert resp.json()["embeddings_computed"] is False
        assert "dimension mismatch" in caplog.text.lower()
        async with session_factory() as session:
            chunks = (await session.execute(select(OhlpChunk))).scalars().all()
            assert chunks and all(c.embedding is None for c in chunks)
    finally:
        await engine.dispose()


def test_upload_ohlp_closes_file_on_403_and_check_batch_closes_form_on_error(
    rbac_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from starlette.datastructures import FormData
    from starlette.datastructures import UploadFile as StarletteUploadFile

    client: TestClient = rbac_env["client"]
    ids: dict[str, UUID] = rbac_env["ids"]
    tokens: dict[str, str] = rbac_env["tokens"]

    closed_files: list[str] = []
    real_close = StarletteUploadFile.close

    async def spy_close(self: StarletteUploadFile) -> None:
        closed_files.append(str(self.filename or ""))
        await real_close(self)

    monkeypatch.setattr(StarletteUploadFile, "close", spy_close)

    r_403 = client.post(
        f"/api/v1/products/{ids['prod_a1']}/ohlp",
        headers=_auth_header(tokens["author_a1"]),
        data={"version_label": "v-forbidden"},
        files={"file": ("secret_ohlp.txt", b"4.1 text", "text/plain")},
    )
    assert r_403.status_code == 403
    assert "secret_ohlp.txt" in closed_files

    form_closed = False
    real_form_close = FormData.close

    async def spy_form_close(self: FormData) -> None:
        nonlocal form_closed
        form_closed = True
        await real_form_close(self)

    monkeypatch.setattr(FormData, "close", spy_form_close)
    # Sending only an arbitrary field name triggers 400; form.close() must still run.
    r_bad = client.post(
        "/api/v1/check/batch",
        headers=_auth_header(tokens["reviewer_a"]),
        files={"arbitrary": ("ignored.png", b"\x89PNG", "image/png")},
    )
    assert r_bad.status_code == 400
    assert form_closed is True


async def test_lazy_engine_disposed_on_lifespan_shutdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.ext.asyncio import AsyncEngine

    import pharma_ad_compliance.server as server_mod

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'life.db'}"
    seed_engine = create_db_engine(db_url)
    await init_schema(seed_engine)
    await seed_engine.dispose()

    monkeypatch.setenv("PHARMA_AD_JWT_SECRET", _JWT_SECRET)
    monkeypatch.setenv("PHARMA_AD_AUTH_MODE", "rbac")
    monkeypatch.setenv("PHARMA_AD_DATABASE_URL", db_url)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    created_engines: list[AsyncEngine] = []
    disposed_engines: list[AsyncEngine] = []
    real_create_engine = server_mod.create_db_engine
    real_dispose = AsyncEngine.dispose

    def tracked_create_engine(url: str) -> AsyncEngine:
        engine = real_create_engine(url)
        created_engines.append(engine)
        return engine

    async def spy_dispose(self: AsyncEngine, *args: Any, **kwargs: Any) -> Any:
        disposed_engines.append(self)
        return await real_dispose(self, *args, **kwargs)

    monkeypatch.setattr(server_mod, "create_db_engine", tracked_create_engine)
    monkeypatch.setattr(AsyncEngine, "dispose", spy_dispose)
    app = server_mod.create_app(service=_StubService())  # type: ignore[arg-type]
    with TestClient(app) as client:
        resp = client.post("/api/v1/auth/login", json={"email": "a@b.ru", "password": "pw"})
        assert resp.status_code == 401
    assert len(created_engines) == 1
    assert created_engines[0] in disposed_engines
