"""Tests for ОХЛП/ИМП section parser, RF embeddings client, and hybrid RAG retriever."""
from __future__ import annotations

import datetime as dt
import json
import math
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from pharma_ad_compliance.auth import TenantScope
from pharma_ad_compliance.db.models import EMBEDDING_DIM, Brand, KnowledgeEntry, Organization, User
from pharma_ad_compliance.db.repositories import (
    KnowledgeRepository,
    OhlpChunkData,
    ProductRepository,
)
from pharma_ad_compliance.db.session import (
    create_db_engine,
    create_session_factory,
    init_schema,
)
from pharma_ad_compliance.rag import (
    HybridRetriever,
    OhlpSection,
    RetrievedContext,
    embed_texts,
    get_article24_text,
    parse_ohlp_sections,
    seed_fas_decisions,
)
from pharma_ad_compliance.rag.embeddings import EmbeddingError, load_embedding_config
from pharma_ad_compliance.rag.retriever import (
    _build_pg_knowledge_fts_stmt,
    _build_pg_knowledge_vec_stmt,
    _build_pg_ohlp_fts_stmt,
    _build_pg_ohlp_vec_stmt,
)
from pharma_ad_compliance.schemas import RuleId


@pytest.fixture
async def db_session() -> AsyncSession:
    engine = create_db_engine("sqlite+aiosqlite:///:memory:")
    await init_schema(engine)
    session_factory = create_session_factory(engine)
    async with session_factory() as session:
        yield session
    await engine.dispose()


async def _seed_orgs_and_brands(session: AsyncSession) -> dict[str, uuid.UUID]:
    org_a = Organization(name="Alpha Pharma", slug="alpha-pharma")
    org_b = Organization(name="Beta Pharma", slug="beta-pharma")
    session.add_all([org_a, org_b])
    await session.flush()

    brand_a1 = Brand(org_id=org_a.id, name="Brand A1")
    brand_a2 = Brand(org_id=org_a.id, name="Brand A2")
    brand_b1 = Brand(org_id=org_b.id, name="Brand B1")
    session.add_all([brand_a1, brand_a2, brand_b1])
    await session.flush()

    user_a = User(org_id=org_a.id, email="rev@alpha.example", password_hash="h1")
    user_b = User(org_id=org_b.id, email="rev@beta.example", password_hash="h2")
    session.add_all([user_a, user_b])
    await session.flush()

    return {
        "org_a": org_a.id,
        "org_b": org_b.id,
        "brand_a1": brand_a1.id,
        "brand_a2": brand_a2.id,
        "brand_b1": brand_b1.id,
        "user_a": user_a.id,
        "user_b": user_b.id,
    }


def _scope(
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    role: str = "reviewer",
    allowed_brand_ids: frozenset[uuid.UUID] | None = None,
) -> TenantScope:
    return TenantScope(
        org_id=org_id,
        user_id=user_id,
        role=role,  # type: ignore[arg-type]
        allowed_brand_ids=allowed_brand_ids,
    )


# ─── ОХЛП / ИМП section parser ───────────────────────────────────────────────


def test_parse_ohlp_sections_splits_standard_russian_headings() -> None:
    long_indication = " ".join(
        f"Предложение номер {i}: симптоматическое лечение острого воспалительного процесса у взрослых пациентов."
        for i in range(1, 35)
    )
    assert len(long_indication) > 1800

    raw_ohlp = f"""Министерство здравоохранения Российской Федерации. Регистрационный документ.

1. Наименование лекарственного препарата
Тестофен, таблетки покрытые плёночной оболочкой, 50 мг.

2. Качественный и количественный состав
Действующее вещество: тестофена гидрохлорид 50 мг.

3. Лекарственная форма
Таблетки круглые, двояковыпуклые.

4.1 Показания к применению
{long_indication}

4.2 Режим дозирования и способ применения
Внутрь, по 1 таблетке 2 раза в сутки.
1. Принять таблетку целиком после еды.
2. Запить достаточным количеством воды.

4.3 Противопоказания
Гиперчувствительность к действующему веществу. Детский возраст до 18 лет.

4.4 Особые указания и меры предосторожности при применении
С осторожностью при печёночной недостаточности.

4.8 Нежелательные реакции
Часто: головная боль, тошнота. Редко: кожная сыпь.

5. Фармакологические свойства
Нестероидное противовоспалительное средство.

6. Фармацевтические свойства
Хранить при температуре не выше 25 °C.
"""
    sections = parse_ohlp_sections(raw_ohlp)
    assert all(isinstance(s, OhlpSection) for s in sections)

    codes = [s.code for s in sections]
    assert "other" in codes
    assert "1" in codes
    assert "2" in codes
    assert "3" in codes
    assert "4.1" in codes
    assert "4.2" in codes
    assert "4.3" in codes
    assert "4.4" in codes
    assert "4.8" in codes
    assert "5" in codes
    assert "6" in codes

    # Long 4.1 section must split into multiple chunks <= 1500 chars with overlap.
    sec_41 = [s for s in sections if s.code == "4.1"]
    assert len(sec_41) >= 2
    for chunk in sec_41:
        assert chunk.title == "Показания к применению"
        assert 0 < len(chunk.content) <= 1500
    # Verify genuine overlap between consecutive chunks.
    first_tail = sec_41[0].content[-120:]
    words = first_tail.split()
    assert any(
        " ".join(words[i : i + 3]) in sec_41[1].content
        for i in range(max(1, len(words) - 2))
    )

    sec_42 = [s for s in sections if s.code == "4.2"]
    assert len(sec_42) == 1
    assert "1. Принять таблетку целиком после еды." in sec_42[0].content
    assert "2. Запить достаточным количеством воды." in sec_42[0].content

    sec_43 = [s for s in sections if s.code == "4.3"]
    assert len(sec_43) == 1
    assert "Гиперчувствительность" in sec_43[0].content

    sec_48 = [s for s in sections if s.code == "4.8"]
    assert len(sec_48) == 1
    assert "головная боль" in sec_48[0].content


def test_parse_ohlp_sections_detects_unnumbered_imp_prose_headings() -> None:
    raw_imp = """Показания к применению
Симптоматическая терапия болевого синдрома.

Способ применения и дозы
По 1 капсуле в день.

Противопоказания
Беременность и период лактации.

Особые указания
Противопоказания указаны выше и должны учитываться врачом.

Побочное действие
Аллергические реакции.
"""
    sections = parse_ohlp_sections(raw_imp)
    assert [(s.code, s.title) for s in sections] == [
        ("4.1", "Показания к применению"),
        ("4.2", "Способ применения и дозы"),
        ("4.3", "Противопоказания"),
        ("4.4", "Особые указания"),
        ("4.8", "Побочное действие"),
    ]
    # Mid-section prose starting with "Противопоказания" must not trigger a split.
    assert "Противопоказания указаны выше" in sections[3].content


def test_parse_ohlp_sections_handles_inline_variant_and_edge_cases() -> None:
    assert parse_ohlp_sections("") == []
    assert parse_ohlp_sections("   \n\t  ") == []

    plain = parse_ohlp_sections("Произвольный текст без заголовков ОХЛП.")
    assert len(plain) == 1
    assert plain[0].code == "other"

    inline = parse_ohlp_sections(
        "Режим дозирования: по 10 мг утром.\nНежелательные реакции: сухость во рту."
    )
    assert [(s.code, s.content) for s in inline] == [
        ("4.2", "по 10 мг утром."),
        ("4.8", "сухость во рту."),
    ]

    # Single giant token without whitespace still respects max_chunk_chars and overlaps.
    giant = "А" * 320
    chunks = parse_ohlp_sections(giant, max_chunk_chars=120, overlap_chars=20)
    assert len(chunks) >= 3
    assert all(len(c.content) <= 120 for c in chunks)
    assert chunks[0].content[-20:] == chunks[1].content[:20]

    with pytest.raises(ValueError):
        parse_ohlp_sections("text", max_chunk_chars=0)
    with pytest.raises(ValueError):
        parse_ohlp_sections("text", max_chunk_chars=100, overlap_chars=100)
    with pytest.raises(ValueError):
        parse_ohlp_sections("text", max_chunk_chars=100, overlap_chars=-1)


# ─── RF / local OpenAI-compatible embeddings client ──────────────────────────


async def test_embed_texts_calls_configured_rf_endpoint_without_foreign_egress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PHARMA_AD_EMBED_BASE_URL", "https://embed.rf-cloud.internal/v1/")
    monkeypatch.setenv("PHARMA_AD_EMBED_API_KEY", "secret-rf-token-123")
    monkeypatch.setenv("PHARMA_AD_EMBED_MODEL", "BAAI/bge-m3")
    monkeypatch.setenv("PHARMA_AD_EMBED_TIMEOUT", "12.5")

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        body = json.loads(request.content.decode("utf-8"))
        assert body == {"model": "BAAI/bge-m3", "input": ["первый текст", "второй текст"]}
        # Return out of order to verify sorting by index.
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.0, 1.0, 0.5]},
                    {"index": 0, "embedding": [1.0, 0.0, 0.25]},
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        # Empty input must make zero HTTP calls.
        assert await embed_texts([], client=client) == []
        assert captured == []

        vectors = await embed_texts(["первый текст", "второй текст"], client=client)

    assert len(captured) == 1
    assert str(captured[0].url) == "https://embed.rf-cloud.internal/v1/embeddings"
    assert captured[0].headers["Authorization"] == "Bearer secret-rf-token-123"
    assert vectors == [[1.0, 0.0, 0.25], [0.0, 1.0, 0.5]]


def test_load_embedding_config_respects_origin_for_llm_api_key_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PHARMA_AD_EMBED_BASE_URL", raising=False)
    monkeypatch.delenv("PHARMA_AD_EMBED_API_KEY", raising=False)
    monkeypatch.delenv("PHARMA_AD_EMBED_MODEL", raising=False)
    monkeypatch.delenv("PHARMA_AD_EMBED_TIMEOUT", raising=False)
    monkeypatch.setenv("PHARMA_AD_LLM_BASE_URL", "http://10.0.0.5:8080/v1/")
    monkeypatch.setenv("PHARMA_AD_LLM_API_KEY", "shared-local-key")

    # Unset PHARMA_AD_EMBED_BASE_URL inherits LLM URL and API key.
    cfg = load_embedding_config()
    assert cfg.base_url == "http://10.0.0.5:8080/v1"
    assert cfg.api_key == "shared-local-key"
    assert cfg.model == "BAAI/bge-m3"
    assert cfg.timeout_s == 30.0

    # Same origin with explicit default port inherits PHARMA_AD_LLM_API_KEY.
    monkeypatch.setenv("PHARMA_AD_LLM_BASE_URL", "https://llm.rf.internal/v1")
    monkeypatch.setenv("PHARMA_AD_EMBED_BASE_URL", "https://llm.rf.internal:443/embed/v1")
    same_https = load_embedding_config()
    assert same_https.base_url == "https://llm.rf.internal:443/embed/v1"
    assert same_https.api_key == "shared-local-key"

    monkeypatch.setenv("PHARMA_AD_LLM_BASE_URL", "http://llm.rf.internal:80/v1")
    monkeypatch.setenv("PHARMA_AD_EMBED_BASE_URL", "http://llm.rf.internal/embed/v1")
    same_http = load_embedding_config()
    assert same_http.api_key == "shared-local-key"

    # Cross-origin host, port, or scheme must NOT inherit PHARMA_AD_LLM_API_KEY.
    for cross_url in (
        "http://embed.other.internal/v1",
        "http://llm.rf.internal:8001/v1",
        "https://llm.rf.internal/v1",
    ):
        monkeypatch.setenv("PHARMA_AD_EMBED_BASE_URL", cross_url)
        cross_cfg = load_embedding_config()
        assert cross_cfg.api_key is None

    # Explicit PHARMA_AD_EMBED_API_KEY always wins on cross-origin URLs.
    monkeypatch.setenv("PHARMA_AD_EMBED_BASE_URL", "https://embed.other.internal/v1")
    monkeypatch.setenv("PHARMA_AD_EMBED_API_KEY", "embed-only-key")
    assert load_embedding_config().api_key == "embed-only-key"

    monkeypatch.delenv("PHARMA_AD_EMBED_BASE_URL", raising=False)
    monkeypatch.delenv("PHARMA_AD_EMBED_API_KEY", raising=False)
    monkeypatch.delenv("PHARMA_AD_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("PHARMA_AD_LLM_API_KEY", raising=False)
    default_cfg = load_embedding_config()
    assert default_cfg.base_url == "http://127.0.0.1:8001/v1"
    assert default_cfg.api_key is None


async def test_embed_texts_redacts_before_truncation_and_scrubs_base_url_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "ultra-secret-embed-key"
    query_secret = "query-secret-987"
    password = "p@ssword-secret"
    monkeypatch.setenv(
        "PHARMA_AD_EMBED_BASE_URL",
        f"https://svc:{password}@embed.internal/v1?token={query_secret}",
    )
    monkeypatch.setenv("PHARMA_AD_EMBED_API_KEY", secret)

    # Echo query secret near start and API key straddling offset 300.
    prefix_pad = "a" * 295
    body_text = f"err {query_secret} pwd={password} " + prefix_pad[: 295 - len(f"err {query_secret} pwd={password} ")] + secret + " tail"
    assert body_text.index(secret) == 295

    def error_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=body_text)

    async with httpx.AsyncClient(transport=httpx.MockTransport(error_handler)) as client:
        with pytest.raises(EmbeddingError) as exc_info:
            await embed_texts(["текст"], client=client)
    msg = str(exc_info.value)
    assert secret not in msg
    assert "ultra" not in msg
    assert query_secret not in msg
    assert password not in msg
    assert "500" in msg

    # Verify HTTPError path also scrubs api_key, userinfo password with @, and query secret.
    def transport_error(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            f"failed https://svc:{password}@embed.internal/v1?token={query_secret} key={secret}"
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport_error)) as client:
        with pytest.raises(EmbeddingError) as net_exc:
            await embed_texts(["текст"], client=client)
    net_msg = str(net_exc.value)
    assert secret not in net_msg
    assert query_secret not in net_msg
    assert password not in net_msg
    assert "svc:" not in net_msg


async def test_embed_texts_validates_response_and_redacts_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "ultra-secret-embed-key"
    monkeypatch.setenv("PHARMA_AD_EMBED_BASE_URL", "https://embed.internal/v1?token=query-secret")
    monkeypatch.setenv("PHARMA_AD_EMBED_API_KEY", secret)

    def error_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=f"bad key {secret} at https://embed.internal/v1?token=query-secret")

    async with httpx.AsyncClient(transport=httpx.MockTransport(error_handler)) as client:
        with pytest.raises(EmbeddingError) as exc_info:
            await embed_texts(["текст"], client=client)
    msg = str(exc_info.value)
    assert secret not in msg
    assert "query-secret" not in msg
    assert "401" in msg

    monkeypatch.setenv("PHARMA_AD_EMBED_BASE_URL", "http://127.0.0.1:8001/v1")

    bad_payloads = [
        {"data": [{"index": 0, "embedding": [1.0, math.nan]}]},
        {"data": [{"index": 0, "embedding": [1.0, 2.0]}]},  # wrong count for 2 inputs
        {
            "data": [
                {"index": 0, "embedding": [1.0, 2.0]},
                {"index": 0, "embedding": [3.0, 4.0]},
            ]
        },  # duplicate index
        {
            "data": [
                {"index": 0, "embedding": [1.0, 2.0]},
                {"index": 1, "embedding": [1.0, 2.0, 3.0]},
            ]
        },  # mismatched dims
    ]
    for idx, payload in enumerate(bad_payloads):
        body = json.dumps(payload, allow_nan=True).encode("utf-8")

        def make_bad(data: bytes = body) -> httpx.Response:
            return httpx.Response(200, content=data, headers={"Content-Type": "application/json"})

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r, d=body: make_bad(d))
        ) as client:
            inputs = ["a"] if idx == 0 else ["a", "b"]
            with pytest.raises(EmbeddingError):
                await embed_texts(inputs, client=client)


# ─── Hybrid retriever (tenant isolation + RRF) ───────────────────────────────


def _pad_vec(*values: float) -> list[float]:
    return list(values) + [0.0] * (EMBEDDING_DIM - len(values))


async def test_hybrid_retriever_combines_vector_and_lexical_scores_within_tenant(
    db_session: AsyncSession,
) -> None:
    ids = await _seed_orgs_and_brands(db_session)
    scope_a = _scope(ids["org_a"], ids["user_a"])
    scope_a1 = _scope(
        ids["org_a"],
        ids["user_a"],
        role="author",
        allowed_brand_ids=frozenset({ids["brand_a1"]}),
    )
    scope_b = _scope(ids["org_b"], ids["user_b"])

    product_repo = ProductRepository(db_session)
    kb_repo = KnowledgeRepository(db_session)

    prod_a1 = await product_repo.create(
        scope_a, brand_id=ids["brand_a1"], name="AlphaDrug"
    )
    prod_a2 = await product_repo.create(
        scope_a, brand_id=ids["brand_a2"], name="AlphaOther"
    )
    prod_b1 = await product_repo.create(
        scope_b, brand_id=ids["brand_b1"], name="BetaDrug"
    )

    # Inactive older OHLP version for prod_a1 must NOT appear.
    await product_repo.create_ohlp_version(
        scope_a,
        prod_a1.id,
        version_label="v1-old",
        raw_text="old",
        chunks=[
            OhlpChunkData(
                section_code="4.1",
                section_title="Показания к применению",
                content="Устаревшие показания суставы артроз боль",
                embedding=_pad_vec(1.0, 0.0, 0.0),
            )
        ],
        activate=True,
    )
    # Active version for prod_a1 with vector vs lexical vs hybrid trade-off.
    await product_repo.create_ohlp_version(
        scope_a,
        prod_a1.id,
        version_label="v2-active",
        raw_text="active",
        chunks=[
            OhlpChunkData(
                section_code="4.1",
                section_title="Показания к применению",
                content="Терапия артроза коленного сустава и боли",  # vec rank 2, fts rank 2 -> RRF winner!
                embedding=_pad_vec(0.8, 0.6, 0.0),
            ),
            OhlpChunkData(
                section_code="4.3",
                section_title="Противопоказания",
                content="Непереносимость лактозы",  # vec rank 1, NO lexical hit
                embedding=_pad_vec(1.0, 0.0, 0.0),
            ),
            OhlpChunkData(
                section_code="4.8",
                section_title="Нежелательные реакции",
                content="Снижение боли в суставах артроза при длительном приёме",  # fts rank 1, NO vec match
                embedding=_pad_vec(0.0, 1.0, 0.0),
            ),
        ],
        activate=True,
    )
    # Org B OHLP chunk — identical vector & lexical match, must NEVER leak!
    await product_repo.create_ohlp_version(
        scope_b,
        prod_b1.id,
        version_label="v1-b",
        raw_text="beta",
        chunks=[
            OhlpChunkData(
                section_code="4.1",
                section_title="Секрет Беты",
                content="Секретные показания артроз боль суставы",
                embedding=_pad_vec(1.0, 0.0, 0.0),
            )
        ],
        activate=True,
    )

    # Global FAS precedent.
    db_session.add(
        KnowledgeEntry(
            scope="global",
            org_id=None,
            brand_id=None,
            source="fas",
            case_id="fas-joint-hybrid",
            party="АО Фарма",
            case_date=dt.date(2024, 5, 1),
            fine_rub=200000,
            rule_ids_json=[RuleId.ART24_P3_NO_SIDE_EFFECTS.value],
            short_quote="Лечение боли в суставах при артрозе",
            content="Гарантия восстановления хрящевой ткани при артрозе суставов",
            embedding=_pad_vec(0.85, 0.52, 0.0),
        )
    )
    db_session.add(
        KnowledgeEntry(
            scope="global",
            org_id=None,
            brand_id=None,
            source="fas",
            case_id="fas-vec-only",
            party="ООО Вектор",
            case_date=dt.date(2024, 6, 1),
            fine_rub=100000,
            rule_ids_json=[RuleId.ART24_P3_NO_SIDE_EFFECTS.value],
            short_quote="Совершенно другая формулировка",
            content="Отсутствие лексических совпадений",
            embedding=_pad_vec(1.0, 0.0, 0.0),
        )
    )
    db_session.add(
        KnowledgeEntry(
            scope="global",
            org_id=None,
            brand_id=None,
            source="fas",
            case_id="fas-other-rule",
            party="ООО Другое",
            case_date=dt.date(2025, 1, 1),
            rule_ids_json=[RuleId.ART24_P1_MINORS.value],
            short_quote="Обращение к детям",
            content="Несовершеннолетние артроз боль суставы",
            embedding=_pad_vec(1.0, 0.0, 0.0),
        )
    )
    await db_session.flush()

    # Org A approved entries: org-wide, brand A1, brand A2, and self-referencing.
    await kb_repo.add_approved(
        scope_a,
        case_id="approved-a-orgwide",
        brand_id=None,
        rule_ids=[RuleId.ART24_P3_NO_SIDE_EFFECTS.value],
        case_date=dt.date(2024, 7, 1),
        short_quote="Одобрено для всей компании Alpha",
        content="Боль в суставах и артроз",
        original_text="Другой креатив про суставы и артроз",
        embedding=_pad_vec(0.9, 0.4, 0.0),
    )
    await kb_repo.add_approved(
        scope_a,
        case_id="approved-a1",
        brand_id=ids["brand_a1"],
        rule_ids=[RuleId.ART24_P3_NO_SIDE_EFFECTS.value],
        case_date=dt.date(2024, 8, 1),
        short_quote="Одобрено для бренда A1",
        content="Терапия артроза суставов",
        original_text="Креатив бренда А1",
        embedding=_pad_vec(0.7, 0.7, 0.0),
    )
    await kb_repo.add_approved(
        scope_a,
        case_id="approved-a2",
        brand_id=ids["brand_a2"],
        rule_ids=[RuleId.ART24_P3_NO_SIDE_EFFECTS.value],
        case_date=dt.date(2024, 9, 1),
        short_quote="Одобрено только для бренда A2",
        content="Артроз боль суставы",
        original_text="Креатив бренда А2",
        embedding=_pad_vec(1.0, 0.0, 0.0),
    )
    query_text = "Средство для снижения боли в суставах при артрозе"
    await kb_repo.add_approved(
        scope_a,
        case_id="approved-self-ref",
        brand_id=ids["brand_a1"],
        rule_ids=[RuleId.ART24_P3_NO_SIDE_EFFECTS.value],
        case_date=dt.date(2025, 2, 1),
        short_quote="Самоссылка",
        content=query_text,
        original_text=f"  {query_text}  ",
        embedding=_pad_vec(1.0, 0.0, 0.0),
    )
    # Org B approved entry — MUST NEVER leak!
    await kb_repo.add_approved(
        scope_b,
        case_id="approved-beta-secret",
        brand_id=ids["brand_b1"],
        rule_ids=[RuleId.ART24_P3_NO_SIDE_EFFECTS.value],
        case_date=dt.date(2025, 3, 1),
        short_quote="Секретный пример Beta",
        content="Артроз боль суставы",
        original_text="Секретный креатив Беты",
        embedding=_pad_vec(1.0, 0.0, 0.0),
    )

    async def stub_embed(texts: list[str]) -> list[list[float]]:
        assert texts == [query_text]
        return [_pad_vec(1.0, 0.0, 0.0)]

    retriever = HybridRetriever(db_session, embed_fn=stub_embed)
    ctx = await retriever.retrieve(
        scope=scope_a,
        query_text=query_text,
        product_id=prod_a1.id,
        rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
        top_k_ohlp=2,
        top_k_cases=3,
    )
    assert isinstance(ctx, RetrievedContext)

    # Active OHLP only; hybrid 4.1 (rank 2 vec + rank 2 fts) beats single-signal chunks!
    assert len(ctx.ohlp_sections) == 2
    assert ctx.ohlp_sections[0].code == "4.1"
    assert "Терапия артроза" in ctx.ohlp_sections[0].content
    assert all("Устаревшие" not in s.content for s in ctx.ohlp_sections)
    assert all("Секретные" not in s.content for s in ctx.ohlp_sections)

    # FAS precedents filtered by rule_id; hybrid entry beats vec-only entry.
    fas_ids = [r.case_id for r in ctx.fas_precedents]
    assert "fas-other-rule" not in fas_ids
    assert fas_ids[0] == "fas-joint-hybrid"
    assert "fas-vec-only" in fas_ids

    # Approved examples exclude Org B and self-reference.
    approved_ids = [r.case_id for r in ctx.approved_examples]
    assert "approved-beta-secret" not in approved_ids
    assert "approved-self-ref" not in approved_ids
    assert "approved-a-orgwide" in approved_ids
    assert "approved-a1" in approved_ids
    assert "approved-a2" in approved_ids

    # Brand-restricted scope excludes Brand A2 entries AND Brand A2 OHLP!
    ctx_a1 = await retriever.retrieve(
        scope=scope_a1,
        query_text=query_text,
        product_id=prod_a2.id,
        rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
    )
    assert ctx_a1.ohlp_sections == []
    a1_approved_ids = [r.case_id for r in ctx_a1.approved_examples]
    assert "approved-a2" not in a1_approved_ids
    assert "approved-beta-secret" not in a1_approved_ids
    assert "approved-a-orgwide" in a1_approved_ids
    assert "approved-a1" in a1_approved_ids

    # Cross-tenant product_id returns empty OHLP.
    ctx_cross = await retriever.retrieve(
        scope=scope_a,
        query_text=query_text,
        product_id=prod_b1.id,
    )
    assert ctx_cross.ohlp_sections == []

    # Graceful fallback to lexical-only when embed_fn fails.
    async def failing_embed(_texts: list[str]) -> list[list[float]]:
        raise EmbeddingError("endpoint offline")

    fallback_retriever = HybridRetriever(db_session, embed_fn=failing_embed)
    ctx_fb = await fallback_retriever.retrieve(
        scope=scope_a,
        query_text=query_text,
        product_id=prod_a1.id,
        rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
    )
    assert ctx_fb.ohlp_sections[0].code in {"4.1", "4.8"}
    assert "approved-beta-secret" not in [r.case_id for r in ctx_fb.approved_examples]


def test_postgresql_hybrid_statements_use_pgvector_and_russian_fts() -> None:
    from pgvector.sqlalchemy import Vector

    org_id = uuid.uuid4()
    version_id = uuid.uuid4()
    brand_id = uuid.uuid4()
    scope = _scope(org_id, uuid.uuid4(), allowed_brand_ids=frozenset({brand_id}))
    vec = [0.0] * 1024
    vec[0] = 1.0
    dialect = postgresql.dialect()

    ohlp_vec_compiled = _build_pg_ohlp_vec_stmt(scope, version_id, vec, limit=10).compile(
        dialect=dialect
    )
    ohlp_vec_sql = str(ohlp_vec_compiled)
    ohlp_fts_compiled = _build_pg_ohlp_fts_stmt(
        scope, version_id, "артроз суставы", limit=10
    ).compile(dialect=dialect)
    ohlp_fts_sql = str(ohlp_fts_compiled)
    assert "<=>" in ohlp_vec_sql
    assert "ohlp_chunks.embedding <=>" in ohlp_vec_sql
    assert isinstance(ohlp_vec_compiled.binds["query_embedding"].type, Vector)
    assert "ohlp_chunks.org_id" in ohlp_vec_sql
    assert "products.brand_id" in ohlp_vec_sql
    assert "to_tsvector" in ohlp_fts_sql
    assert "plainto_tsquery" in ohlp_fts_sql
    assert "ts_rank" in ohlp_fts_sql
    assert "russian" in ohlp_fts_compiled.params.values()

    cand_ids = [uuid.uuid4()]
    kb_vec_compiled = _build_pg_knowledge_vec_stmt(scope, cand_ids, vec, limit=10).compile(
        dialect=dialect
    )
    kb_vec_sql = str(kb_vec_compiled)
    kb_fts_compiled = _build_pg_knowledge_fts_stmt(
        scope, cand_ids, "гарантия безопасности", limit=10
    ).compile(dialect=dialect)
    kb_fts_sql = str(kb_fts_compiled)
    assert "<=>" in kb_vec_sql
    assert "knowledge_entries.embedding <=>" in kb_vec_sql
    assert isinstance(kb_vec_compiled.binds["query_embedding"].type, Vector)
    assert "knowledge_entries.org_id" in kb_vec_sql
    assert "knowledge_entries.brand_id" in kb_vec_sql
    assert "to_tsvector" in kb_fts_sql
    assert "ts_rank" in kb_fts_sql
    assert "russian" in kb_fts_compiled.params.values()


# ─── FAS seed loader ─────────────────────────────────────────────────────────


async def test_seed_fas_decisions_is_idempotent_and_offline_safe(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    repo_case_law = Path(__file__).resolve().parent.parent / "case_law"
    inserted = await seed_fas_decisions(db_session, root=repo_case_law)
    assert inserted == 27  # all 27 verified decisions have non-empty rule_ids

    # Second run must be idempotent.
    assert await seed_fas_decisions(db_session, root=repo_case_law) == 0

    ids = await _seed_orgs_and_brands(db_session)
    scope_a = _scope(ids["org_a"], ids["user_a"])
    rows = await KnowledgeRepository(db_session).list_visible(scope_a, source="fas")
    assert len(rows) == 27
    assert all(r.scope == "global" and r.org_id is None and r.embedding is None for r in rows)

    # Custom root with stub embed_fn and one malformed file.
    custom_root = tmp_path / "case_law"
    fas_dir = custom_root / "fas_decisions"
    fas_dir.mkdir(parents=True)
    (fas_dir / "valid.md").write_text(
        """---
case_id: test-valid-2026
date: 2026-01-15
party: ООО Тест
rule_ids: [ART24_P3_NO_SIDE_EFFECTS]
fine_rub: 150000
url: https://fas.gov.ru/test
short_quote: "Гарантия эффекта"
---
Подробный разбор решения.
""",
        encoding="utf-8",
    )
    (fas_dir / "broken.md").write_text("---\nno closing fence", encoding="utf-8")

    async def stub_embed(texts: list[str]) -> list[list[float]]:
        return [_pad_vec(0.5, 0.5) for _ in texts]

    count = await seed_fas_decisions(db_session, root=custom_root, embed_fn=stub_embed)
    assert count == 1
    seeded = [
        r
        for r in await KnowledgeRepository(db_session).list_visible(scope_a, source="fas")
        if r.case_id == "test-valid-2026"
    ]
    assert len(seeded) == 1
    assert seeded[0].embedding == _pad_vec(0.5, 0.5)
    assert seeded[0].fine_rub == 150000

    # Failing embed_fn still inserts rows gracefully with embedding=None.
    (fas_dir / "valid2.md").write_text(
        """---
case_id: test-offline-2026
date: 2026-01-20
party: ООО Офлайн
rule_ids: [ART24_P5_MANDATORY_DISCLAIMER]
short_quote: "Нет предупреждения"
---
Текст.
""",
        encoding="utf-8",
    )

    async def failing_embed(_texts: list[str]) -> list[list[float]]:
        raise EmbeddingError("down")

    assert await seed_fas_decisions(db_session, root=custom_root, embed_fn=failing_embed) == 1
    offline_row = [
        r
        for r in await KnowledgeRepository(db_session).list_visible(scope_a, source="fas")
        if r.case_id == "test-offline-2026"
    ][0]
    assert offline_row.embedding is None


async def test_seed_fas_decisions_and_hybrid_retriever_warn_on_wrong_embedding_dim(
    db_session: AsyncSession,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    ids = await _seed_orgs_and_brands(db_session)
    scope_a = _scope(ids["org_a"], ids["user_a"])

    custom_root = tmp_path / "bad_dim_case_law"
    fas_dir = custom_root / "fas_decisions"
    fas_dir.mkdir(parents=True)
    (fas_dir / "wrong-dim.md").write_text(
        """---
case_id: test-wrong-dim-2026
date: 2026-02-01
party: ООО Размер
rule_ids: [ART24_P3_NO_SIDE_EFFECTS]
short_quote: "Артроз и боль в суставах"
---
Решение с неверной размерностью вектора.
""",
        encoding="utf-8",
    )

    async def embed_768(texts: list[str]) -> list[list[float]]:
        return [[0.1] * 768 for _ in texts]

    with caplog.at_level(logging.WARNING, logger="pharma_ad_compliance.rag.retriever"):
        inserted = await seed_fas_decisions(db_session, root=custom_root, embed_fn=embed_768)
    assert inserted == 1
    seeded = [
        r
        for r in await KnowledgeRepository(db_session).list_visible(scope_a, source="fas")
        if r.case_id == "test-wrong-dim-2026"
    ][0]
    assert seeded.embedding is None
    assert "dimension mismatch" in caplog.text.lower()

    # Wrong-dim query embedding falls back to lexical-only with warning.
    caplog.clear()
    product_repo = ProductRepository(db_session)
    prod = await product_repo.create(scope_a, brand_id=ids["brand_a1"], name="DimDrug")
    await product_repo.create_ohlp_version(
        scope_a,
        prod.id,
        version_label="v1",
        raw_text="ohlp",
        chunks=[
            OhlpChunkData(
                section_code="4.1",
                section_title="Показания",
                content="Боль в суставах",
                embedding=[0.2] * 768,
            )
        ],
        activate=True,
    )
    with caplog.at_level(logging.WARNING, logger="pharma_ad_compliance.rag.retriever"):
        retriever_bad_q = HybridRetriever(db_session, embed_fn=embed_768)
        ctx_q = await retriever_bad_q.retrieve(
            scope=scope_a,
            query_text="Боль в суставах",
            product_id=prod.id,
            rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
        )
    assert len(ctx_q.ohlp_sections) == 1
    assert "dimension mismatch" in caplog.text.lower()

    # Valid 1024-d query embedding with wrong-dim stored chunk logs warning instead of skipping silently.
    caplog.clear()

    async def embed_1024(texts: list[str]) -> list[list[float]]:
        return [_pad_vec(1.0) for _ in texts]

    with caplog.at_level(logging.WARNING, logger="pharma_ad_compliance.rag.retriever"):
        retriever_ok_q = HybridRetriever(db_session, embed_fn=embed_1024)
        ctx_s = await retriever_ok_q.retrieve(
            scope=scope_a,
            query_text="Боль в суставах",
            product_id=prod.id,
            rule_id=RuleId.ART24_P3_NO_SIDE_EFFECTS,
        )
    assert len(ctx_s.ohlp_sections) == 1
    assert "stored embedding dimension mismatch" in caplog.text.lower()


def test_rag_package_reexports() -> None:
    assert callable(get_article24_text)
    assert callable(parse_ohlp_sections)
    assert callable(embed_texts)
    assert callable(seed_fas_decisions)
    assert OhlpSection is not None
    assert RetrievedContext is not None
    assert HybridRetriever is not None
