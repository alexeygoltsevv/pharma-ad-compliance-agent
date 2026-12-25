"""Tenant-isolated hybrid RAG retriever (pgvector cosine + Russian FTS with RRF)."""
from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable, Sequence
from datetime import date
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pgvector.sqlalchemy import Vector
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, bindparam, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import case_law_matcher, storage
from ..db.models import (
    EMBEDDING_DIM,
    KnowledgeEntry,
    OhlpChunk,
    OhlpVersion,
    Product,
)
from ..db.repositories import KnowledgeRepository, ProductRepository, TenantScope
from ..schemas import CaseRef, RuleId
from .embeddings import embed_texts
from .ohlp_parser import OhlpSection

logger = logging.getLogger(__name__)

RRF_K = 60
EmbedFn = Callable[[list[str]], Awaitable[list[list[float]]]]


class RetrievedContext(BaseModel):
    """Retrieved tenant-scoped ОХЛП sections, FAS precedents, and approved examples."""

    model_config = ConfigDict(frozen=True)

    ohlp_sections: list[OhlpSection] = Field(default_factory=list)
    fas_precedents: list[CaseRef] = Field(default_factory=list)
    approved_examples: list[CaseRef] = Field(default_factory=list)


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b, strict=True):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


def _lexical_score(query_tokens: frozenset[str], doc_text: str) -> int:
    if not query_tokens or not doc_text:
        return 0
    return len(query_tokens & case_law_matcher._tokenize(doc_text))


def _rrf_fuse(
    vec_ranks: dict[int, int],
    fts_ranks: dict[int, int],
    *,
    k: int = RRF_K,
) -> dict[int, float]:
    """Compute Reciprocal Rank Fusion scores from 1-indexed vector and FTS ranks."""
    scores: dict[int, float] = {}
    for idx in set(vec_ranks) | set(fts_ranks):
        score = 0.0
        if idx in vec_ranks:
            score += 1.0 / (k + vec_ranks[idx])
        if idx in fts_ranks:
            score += 1.0 / (k + fts_ranks[idx])
        scores[idx] = score
    return scores


def _entry_to_case_ref(entry: KnowledgeEntry) -> CaseRef:
    source: Literal["fas", "approved"] = "fas" if entry.source == "fas" else "approved"
    return CaseRef(
        case_id=entry.case_id,
        date=entry.case_date.isoformat() if entry.case_date else "1970-01-01",
        party=entry.party or "Неизвестно",
        fine_rub=entry.fine_rub,
        source=source,
        url=entry.url or None,
        short_quote=entry.short_quote or None,
    )


def _knowledge_visibility_clause(scope: TenantScope) -> Any:
    org_conditions: list[Any] = [
        KnowledgeEntry.scope == "org",
        KnowledgeEntry.org_id == scope.org_id,
    ]
    if scope.allowed_brand_ids is not None:
        org_conditions.append(
            or_(
                KnowledgeEntry.brand_id.is_(None),
                KnowledgeEntry.brand_id.in_(scope.allowed_brand_ids),
            )
        )
    return or_(KnowledgeEntry.scope == "global", and_(*org_conditions))


def _ohlp_scope_conditions(scope: TenantScope, ohlp_version_id: UUID) -> list[Any]:
    conditions: list[Any] = [
        OhlpChunk.org_id == scope.org_id,
        OhlpChunk.ohlp_version_id == ohlp_version_id,
        OhlpVersion.org_id == scope.org_id,
        Product.org_id == scope.org_id,
    ]
    if scope.allowed_brand_ids is not None:
        conditions.append(Product.brand_id.in_(scope.allowed_brand_ids))
    return conditions


def _pg_cosine_distance(column: Any, query_embedding: Sequence[float]) -> Any:
    """Build PostgreSQL pgvector `<=>` cosine distance without casting the indexed column."""
    query_param = bindparam("query_embedding", value=list(query_embedding), type_=Vector(EMBEDDING_DIM))
    return column.op("<=>")(query_param)


def _build_pg_ohlp_vec_stmt(
    scope: TenantScope,
    ohlp_version_id: UUID,
    query_embedding: Sequence[float],
    *,
    limit: int,
) -> Any:
    distance = _pg_cosine_distance(OhlpChunk.embedding, query_embedding)
    return (
        select(OhlpChunk.id)
        .join(OhlpVersion, OhlpChunk.ohlp_version_id == OhlpVersion.id)
        .join(Product, OhlpVersion.product_id == Product.id)
        .where(*_ohlp_scope_conditions(scope, ohlp_version_id), OhlpChunk.embedding.is_not(None))
        .order_by(distance.asc())
        .limit(limit)
    )


def _build_pg_ohlp_fts_stmt(
    scope: TenantScope,
    ohlp_version_id: UUID,
    query_text: str,
    *,
    limit: int,
) -> Any:
    ts_vector = func.to_tsvector(
        "russian",
        func.concat_ws(" ", OhlpChunk.section_title, OhlpChunk.content),
    )
    ts_query = func.plainto_tsquery("russian", query_text)
    rank = func.ts_rank(ts_vector, ts_query)
    return (
        select(OhlpChunk.id)
        .join(OhlpVersion, OhlpChunk.ohlp_version_id == OhlpVersion.id)
        .join(Product, OhlpVersion.product_id == Product.id)
        .where(*_ohlp_scope_conditions(scope, ohlp_version_id), ts_vector.op("@@")(ts_query))
        .order_by(rank.desc())
        .limit(limit)
    )


def _build_pg_knowledge_vec_stmt(
    scope: TenantScope,
    candidate_ids: Sequence[UUID],
    query_embedding: Sequence[float],
    *,
    limit: int,
) -> Any:
    distance = _pg_cosine_distance(KnowledgeEntry.embedding, query_embedding)
    return (
        select(KnowledgeEntry.id)
        .where(
            _knowledge_visibility_clause(scope),
            KnowledgeEntry.id.in_(candidate_ids),
            KnowledgeEntry.embedding.is_not(None),
        )
        .order_by(distance.asc())
        .limit(limit)
    )


def _build_pg_knowledge_fts_stmt(
    scope: TenantScope,
    candidate_ids: Sequence[UUID],
    query_text: str,
    *,
    limit: int,
) -> Any:
    ts_vector = func.to_tsvector(
        "russian",
        func.concat_ws(
            " ",
            KnowledgeEntry.short_quote,
            KnowledgeEntry.content,
            KnowledgeEntry.original_text,
        ),
    )
    ts_query = func.plainto_tsquery("russian", query_text)
    rank = func.ts_rank(ts_vector, ts_query)
    return (
        select(KnowledgeEntry.id)
        .where(
            _knowledge_visibility_clause(scope),
            KnowledgeEntry.id.in_(candidate_ids),
            ts_vector.op("@@")(ts_query),
        )
        .order_by(rank.desc())
        .limit(limit)
    )


def _rank_items_python(
    items: Sequence[tuple[Sequence[float] | None, str, Any]],
    *,
    query_embedding: Sequence[float] | None,
    query_tokens: frozenset[str],
    limit: int,
) -> list[int]:
    """Return top `limit` item indices ordered by pure-Python RRF (cosine + lexical overlap)."""
    if not items or limit <= 0:
        return []

    vec_scores: dict[int, float] = {}
    if query_embedding is not None:
        q_dim = len(query_embedding)
        if q_dim != EMBEDDING_DIM:
            logger.warning(
                "RAG query embedding dimension mismatch (%d != %d) — skipping vector scores",
                q_dim,
                EMBEDDING_DIM,
            )
        else:
            for idx, (emb, _, _) in enumerate(items):
                if emb is None:
                    continue
                if len(emb) != EMBEDDING_DIM:
                    logger.warning(
                        "RAG stored embedding dimension mismatch at index %d (%d != %d) — skipping vector score",
                        idx,
                        len(emb),
                        EMBEDDING_DIM,
                    )
                    continue
                vec_scores[idx] = _cosine_similarity(query_embedding, emb)

    fts_scores: dict[int, int] = {}
    if query_tokens:
        for idx, (_, text, _) in enumerate(items):
            score = _lexical_score(query_tokens, text)
            if score > 0:
                fts_scores[idx] = score

    vec_order = sorted(
        (i for i, sim in vec_scores.items() if sim > 0.0),
        key=lambda i: (vec_scores[i], items[i][2]),
        reverse=True,
    )
    fts_order = sorted(
        fts_scores,
        key=lambda i: (fts_scores[i], items[i][2]),
        reverse=True,
    )

    vec_ranks = {idx: rank for rank, idx in enumerate(vec_order, start=1)}
    fts_ranks = {idx: rank for rank, idx in enumerate(fts_order, start=1)}
    fused = _rrf_fuse(vec_ranks, fts_ranks)

    ordered = sorted(
        range(len(items)),
        key=lambda i: (
            fused.get(i, 0.0),
            vec_scores.get(i, float("-inf")),
            fts_scores.get(i, 0),
            items[i][2],
        ),
        reverse=True,
    )
    return ordered[:limit]


class HybridRetriever:
    """Retrieves tenant-isolated ОХЛП chunks, FAS precedents, and approved examples."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        embed_fn: EmbedFn | None = None,
    ) -> None:
        self._session = session
        self._embed_fn: EmbedFn = embed_texts if embed_fn is None else embed_fn

    def _dialect_name(self) -> str:
        bind = self._session.get_bind()
        return bind.dialect.name if bind is not None else ""

    async def _compute_query_embedding(self, query_text: str) -> list[float] | None:
        if not query_text.strip():
            return None
        try:
            vectors = await self._embed_fn([query_text])
        except Exception as exc:  # noqa: BLE001 — degrade gracefully to lexical-only
            logger.warning("RAG embedding failed (%s) — falling back to lexical-only", exc)
            return None
        if len(vectors) != 1 or not vectors[0]:
            logger.warning("RAG embedding returned unexpected shape — falling back to lexical-only")
            return None
        if len(vectors[0]) != EMBEDDING_DIM:
            logger.warning(
                "RAG query embedding dimension mismatch (%d != %d) — falling back to lexical-only",
                len(vectors[0]),
                EMBEDDING_DIM,
            )
            return None
        return vectors[0]

    async def _rank_ohlp_pg(
        self,
        scope: TenantScope,
        ohlp_version_id: UUID,
        chunks: Sequence[OhlpChunk],
        query_text: str,
        query_embedding: Sequence[float] | None,
        limit: int,
    ) -> list[OhlpChunk]:
        candidate_limit = max(limit * 5, 25)
        vec_ranks: dict[int, int] = {}
        fts_ranks: dict[int, int] = {}
        id_to_idx = {chunk.id: idx for idx, chunk in enumerate(chunks)}

        if query_embedding is not None:
            if len(query_embedding) != EMBEDDING_DIM:
                logger.warning(
                    "RAG query embedding dimension mismatch (%d != %d) — skipping vector ranking for OHLP",
                    len(query_embedding),
                    EMBEDDING_DIM,
                )
            else:
                vec_rows = (
                    await self._session.execute(
                        _build_pg_ohlp_vec_stmt(
                            scope, ohlp_version_id, query_embedding, limit=candidate_limit
                        )
                    )
                ).scalars().all()
                for rank, cid in enumerate(vec_rows, start=1):
                    if cid in id_to_idx:
                        vec_ranks[id_to_idx[cid]] = rank

        if query_text.strip():
            fts_rows = (
                await self._session.execute(
                    _build_pg_ohlp_fts_stmt(
                        scope, ohlp_version_id, query_text, limit=candidate_limit
                    )
                )
            ).scalars().all()
            for rank, cid in enumerate(fts_rows, start=1):
                if cid in id_to_idx:
                    fts_ranks[id_to_idx[cid]] = rank

        fused = _rrf_fuse(vec_ranks, fts_ranks)
        ordered = sorted(
            range(len(chunks)),
            key=lambda i: (fused.get(i, 0.0), -i),
            reverse=True,
        )
        return [chunks[i] for i in ordered[:limit]]

    async def _rank_knowledge_pg(
        self,
        scope: TenantScope,
        entries: Sequence[KnowledgeEntry],
        query_text: str,
        query_embedding: Sequence[float] | None,
        limit: int,
    ) -> list[KnowledgeEntry]:
        candidate_limit = max(limit * 5, 25)
        candidate_ids = [entry.id for entry in entries]
        id_to_idx = {entry.id: idx for idx, entry in enumerate(entries)}
        vec_ranks: dict[int, int] = {}
        fts_ranks: dict[int, int] = {}

        if query_embedding is not None:
            if len(query_embedding) != EMBEDDING_DIM:
                logger.warning(
                    "RAG query embedding dimension mismatch (%d != %d) — skipping vector ranking for knowledge entries",
                    len(query_embedding),
                    EMBEDDING_DIM,
                )
            else:
                vec_rows = (
                    await self._session.execute(
                        _build_pg_knowledge_vec_stmt(
                            scope, candidate_ids, query_embedding, limit=candidate_limit
                        )
                    )
                ).scalars().all()
                for rank, eid in enumerate(vec_rows, start=1):
                    if eid in id_to_idx:
                        vec_ranks[id_to_idx[eid]] = rank

        if query_text.strip():
            fts_rows = (
                await self._session.execute(
                    _build_pg_knowledge_fts_stmt(
                        scope, candidate_ids, query_text, limit=candidate_limit
                    )
                )
            ).scalars().all()
            for rank, eid in enumerate(fts_rows, start=1):
                if eid in id_to_idx:
                    fts_ranks[id_to_idx[eid]] = rank

        fused = _rrf_fuse(vec_ranks, fts_ranks)
        def _sort_key(idx: int) -> tuple[float, int, int]:
            case_date = entries[idx].case_date
            return (
                fused.get(idx, 0.0),
                case_date.toordinal() if case_date is not None else 0,
                -idx,
            )

        ordered = sorted(range(len(entries)), key=_sort_key, reverse=True)
        return [entries[i] for i in ordered[:limit]]

    async def retrieve(
        self,
        *,
        scope: TenantScope,
        query_text: str,
        product_id: UUID | None,
        rule_id: RuleId | None = None,
        top_k_ohlp: int = 4,
        top_k_cases: int = 3,
    ) -> RetrievedContext:
        """Retrieve relevant ОХЛП sections, FAS precedents, and approved org examples."""
        product_repo = ProductRepository(self._session)
        kb_repo = KnowledgeRepository(self._session)
        normalized_query = query_text.strip()
        rule_value = rule_id.value if rule_id is not None else None

        active_version_id: UUID | None = None
        chunks: list[OhlpChunk] = []
        if product_id is not None and top_k_ohlp > 0:
            product = await product_repo.get(scope, product_id)
            if product is not None and product.active_ohlp_version_id is not None:
                active_version_id = product.active_ohlp_version_id
                chunks = await product_repo.get_ohlp_chunks(scope, active_version_id)

        fas_entries: list[KnowledgeEntry] = []
        approved_entries: list[KnowledgeEntry] = []
        if top_k_cases > 0:
            fas_entries = await kb_repo.list_visible(
                scope, source="fas", rule_id=rule_value
            )
            raw_approved = await kb_repo.list_visible(
                scope, source="approved", rule_id=rule_value
            )
            approved_entries = [
                entry
                for entry in raw_approved
                if not (
                    normalized_query
                    and (entry.original_text or "").strip() == normalized_query
                )
            ]

        has_candidates = bool(chunks or fas_entries or approved_entries)
        query_embedding = (
            await self._compute_query_embedding(query_text)
            if has_candidates and normalized_query
            else None
        )
        query_tokens = case_law_matcher._tokenize(normalized_query) if normalized_query else frozenset()
        is_pg = self._dialect_name() == "postgresql"

        selected_ohlp: list[OhlpSection] = []
        if chunks and top_k_ohlp > 0:
            if is_pg and active_version_id is not None:
                ranked_chunks = await self._rank_ohlp_pg(
                    scope, active_version_id, chunks, normalized_query, query_embedding, top_k_ohlp
                )
            else:
                chunk_items = [
                    (chunk.embedding, f"{chunk.section_title} {chunk.content}", -idx)
                    for idx, chunk in enumerate(chunks)
                ]
                indices = _rank_items_python(
                    chunk_items,
                    query_embedding=query_embedding,
                    query_tokens=query_tokens,
                    limit=top_k_ohlp,
                )
                ranked_chunks = [chunks[i] for i in indices]
            selected_ohlp = [
                OhlpSection(
                    code=chunk.section_code,
                    title=chunk.section_title,
                    content=chunk.content,
                )
                for chunk in ranked_chunks
            ]

        async def _select_cases(entries: list[KnowledgeEntry]) -> list[CaseRef]:
            if not entries or top_k_cases <= 0:
                return []
            if is_pg:
                ranked_entries = await self._rank_knowledge_pg(
                    scope, entries, normalized_query, query_embedding, top_k_cases
                )
            else:
                entry_items = [
                    (
                        entry.embedding,
                        f"{entry.short_quote} {entry.content} {entry.original_text}",
                        entry.case_date.toordinal() if entry.case_date else 0,
                    )
                    for entry in entries
                ]
                indices = _rank_items_python(
                    entry_items,
                    query_embedding=query_embedding,
                    query_tokens=query_tokens,
                    limit=top_k_cases,
                )
                ranked_entries = [entries[i] for i in indices]
            return [_entry_to_case_ref(entry) for entry in ranked_entries]

        return RetrievedContext(
            ohlp_sections=selected_ohlp,
            fas_precedents=await _select_cases(fas_entries),
            approved_examples=await _select_cases(approved_entries),
        )


def _parse_fas_markdown(path: Path) -> tuple[KnowledgeEntry, str] | None:
    """Parse one `fas_decisions/*.md` file into an unsaved global `KnowledgeEntry`."""
    text = path.read_text(encoding="utf-8")
    meta, body = case_law_matcher._split_frontmatter(text)
    if meta is None:
        raise ValueError("missing YAML frontmatter")

    case_id = str(meta.get("case_id") or path.stem).strip()
    raw_date = meta.get("date")
    if not raw_date:
        raise ValueError("`date` is required in frontmatter")
    case_date = date.fromisoformat(str(raw_date).strip())

    rule_ids_raw = meta.get("rule_ids") or []
    if not isinstance(rule_ids_raw, list):
        raise ValueError(f"`rule_ids` must be a list, got {type(rule_ids_raw).__name__}")
    valid_rules: list[str] = []
    for rid_str in rule_ids_raw:
        try:
            valid_rules.append(RuleId(str(rid_str)).value)
        except ValueError:
            logger.warning(
                "FAS seed %s: unknown rule_id %r — skipping rule entry", path.name, rid_str
            )
    if not valid_rules:
        return None

    fine_rub_raw = meta.get("fine_rub")
    fine_rub = int(fine_rub_raw) if isinstance(fine_rub_raw, int) and not isinstance(fine_rub_raw, bool) else None
    short_quote = str(meta.get("short_quote") or "").strip()
    content = body.strip()
    entry = KnowledgeEntry(
        scope="global",
        org_id=None,
        brand_id=None,
        source="fas",
        case_id=case_id,
        party=str(meta.get("party") or "Неизвестно").strip(),
        case_date=case_date,
        fine_rub=fine_rub,
        url=str(meta.get("url") or "").strip(),
        rule_ids_json=valid_rules,
        short_quote=short_quote,
        content=content,
        original_text="",
        embedding=None,
    )
    embed_text = f"{short_quote}\n{content}".strip()
    return entry, embed_text


async def seed_fas_decisions(
    session: AsyncSession,
    *,
    root: Path | None = None,
    embed_fn: EmbedFn | None = None,
) -> int:
    """Idempotently import `case_law/fas_decisions/*.md` as global `KnowledgeEntry` rows.

    When `embed_fn` is provided, embeddings are computed in a single batch; if
    embedding fails offline, entries are still stored with `embedding=None`.
    When `embed_fn` is omitted (`None`), no network call is made.
    """
    case_root = root if root is not None else storage.resolve_case_law_root()
    if case_root is None:
        return 0
    fas_dir = case_root / "fas_decisions"
    if not fas_dir.exists():
        return 0

    existing_stmt = select(KnowledgeEntry.case_id).where(
        KnowledgeEntry.scope == "global",
        KnowledgeEntry.source == "fas",
    )
    existing_ids = set((await session.execute(existing_stmt)).scalars().all())

    pending: list[tuple[KnowledgeEntry, str]] = []
    for md_path in sorted(fas_dir.glob("*.md")):
        try:
            parsed = _parse_fas_markdown(md_path)
        except Exception as exc:  # noqa: BLE001 — skip malformed file gracefully
            logger.warning("FAS seed %s: skipped (%s)", md_path.name, exc)
            continue
        if parsed is None:
            continue
        entry, embed_text = parsed
        if entry.case_id in existing_ids:
            continue
        existing_ids.add(entry.case_id)
        pending.append((entry, embed_text))

    if not pending:
        return 0

    if embed_fn is not None:
        texts = [text for _, text in pending]
        try:
            vectors = await embed_fn(texts)
            if len(vectors) != len(pending):
                logger.warning(
                    "FAS seed embedding count mismatch (%d != %d) — storing without embeddings",
                    len(vectors),
                    len(pending),
                )
            elif (
                mismatch_idx := next(
                    (i for i, vec in enumerate(vectors) if len(vec) != EMBEDDING_DIM),
                    None,
                )
            ) is not None:
                logger.warning(
                    "FAS seed embedding dimension mismatch at index %d (%d != %d) — storing without embeddings",
                    mismatch_idx,
                    len(vectors[mismatch_idx]),
                    EMBEDDING_DIM,
                )
            else:
                for (entry, _), vec in zip(pending, vectors, strict=True):
                    entry.embedding = list(vec)
        except Exception as exc:  # noqa: BLE001 — offline seed must still succeed
            logger.warning("FAS seed embedding failed (%s) — storing without embeddings", exc)

    for entry, _ in pending:
        session.add(entry)
    await session.flush()
    return len(pending)
