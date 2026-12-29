# Corporate RF Release 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Transform `pharma-ad-compliance-agent` into a Russia-compliant corporate pre-check platform (Release 1): 100% RF/on-prem OpenAI-compatible LLM + Vision/OCR transport, PostgreSQL + `pgvector` multi-tenant storage with RBAC and versioned ОХЛП/ИМП RAG, full MLR checkers (ст. 24, ОХЛП, ст. 5, ст. 25, ст. 18.1 ЕРИР, deterministic 5%/10% banner disclaimer geometry), DOCX/PPTX/batch-banner ingestion, PDF/HTML «Паспорт пре-чека», and complete removal of Telegram artifacts.

**Architecture:** Replace the cloud-tied LLM transport in `agents/_llm.py` with a pure `httpx`-based OpenAI-compatible provider supporting Russian 152-FZ clouds (Cloud.ru / Yandex Cloud AI Studio / GigaChat gateway) and local on-prem vLLM/Ollama, paired with a pluggable Vision/OCR layer (`local_ocr` returning pixel bounding boxes + optional VLM). Add PostgreSQL 16 + `pgvector` + Alembic migrations for `organizations`, `brands`, `products`, `ohlp_versions`/`ohlp_chunks`, `knowledge_entries`, `users`/`memberships`, `check_runs`, and `audit_logs`. Extend the pipeline with product context (`ProductContext`), hybrid RAG injection, 5 new MLR checkers (including pure-Python banner disclaimer area % calculator), DOCX/PPTX/batch-image parsers, and a PDF/HTML Pre-check Passport renderer surfaced through the RBAC-protected FastAPI server and Web UI.

**Tech Stack:** Python 3.12, FastAPI + Uvicorn, Pydantic v2, `httpx`, SQLAlchemy 2.0 (async `asyncpg`) + Alembic + `pgvector`, PostgreSQL 16, `python-docx`, `python-pptx`, `pymupdf`, `pillow`, `rapidocr-onnxruntime` (CPU-friendly local RU OCR with bboxes), `weasyprint` or `pymupdf` HTML→PDF renderer (for PDF Passport), `bcrypt`/`argon2-cffi` + signed JWT/cookie sessions (`PyJWT`), Docker Compose (`app` + `postgres` pgvector).

**Spec:** [`docs/corporate-rf-design.md`](corporate-rf-design.md)

## Global Constraints

- **Zero foreign cloud egress:** No calls to `generativelanguage.googleapis.com`, Vertex AI, or any foreign API; all LLM, Vision, and Embedding endpoints are configured via `PHARMA_AD_LLM_BASE_URL`, `PHARMA_AD_VISION_BASE_URL`, `PHARMA_AD_EMBED_BASE_URL` (pointing to RF 152-FZ cloud or local on-prem vLLM/TEI).
- **Zero Telegram artifacts:** Delete `format_telegram_chunks` and all Telegram code, tests, and documentation mentions across the repository.
- **No LLM tool calling on untrusted ad copy:** Never pass `tools` or `function_call` definitions to LLM completions; all ad text, banners, DOCX, PPTX, PDF, and URLs remain untrusted data.
- **Preserve all existing parser security guards:** SSRF public-IP + redirect + DNS-rebinding pin, 50 MP PDF raster cap, 20 MiB single-file cap (`MAX_FILE_BYTES`), plus new ZIP-bomb uncompressed-size cap (`MAX_ARCHIVE_UNCOMPRESSED_BYTES = 50 MiB`) for DOCX/PPTX and batch cap (`MAX_BATCH_FILES = 20`, total ≤ 100 MiB).
- **Strict tenant & RBAC isolation:** `author` can only access assigned `brand_id`s and cannot mutate ОХЛП, stop-words, or approve knowledge entries; `reviewer` can manage ОХЛП/stop-words/approvals for assigned brands; `admin` manages orgs, brands, users, and retention. Every cross-tenant access attempt MUST return HTTP 403/404 without leaking existence.
- **Deterministic banner geometry:** Disclaimer area % (`disclaimer_area_px / total_area_px * 100`) and contrast ratio MUST be computed deterministically in Python from OCR bounding boxes + Pillow pixels — never estimated by an LLM.
- **Quality gate on every commit:** `ruff check src/ tests/` = 0 errors, `mypy src/` = 0 errors, `pytest -m "not llm"` = 100% passing (hermetic unit/DB tests without external network calls).

## Review Focus

1. **Cross-tenant data leak via IDOR (`brand_id` / `product_id` / `check_run_id`):** An `author` from Agency Client A submitting or fetching a `product_id`, `check_run_id`, or `ohlp_version_id` belonging to Client B must be denied (HTTP 403/404) and RAG retrieval must strictly filter `knowledge_entries` by `(scope = 'global' OR org_id = current_org_id)` (pinned in **Task 3** & **Task 8**).
2. **ZIP-bomb / malformed DOCX & PPTX and oversized batch uploads:** A crafted 50 KB `.docx`/`.pptx` expanding to 500 MB XML or a batch of 25 images / >100 MiB must be rejected before decompression/disk write with `ParserInputError` / HTTP 413 (pinned in **Task 5** & **Task 8**).
3. **Banner disclaimer geometry false positives/negatives:** A banner with disclaimer split across 2–3 narrow lines at the bottom (or rotated/low-contrast gray-on-light-gray) must accurately sum non-overlapping disclaimer line bounding boxes and flag `< 5.0%` (RX/OTC) or `< 10.0%` (BAD) as `CRITICAL` (pinned in **Task 6**).
4. **OpenAI-compatible RF/on-prem LLM quirks:** Local vLLM / Yandex / GigaChat endpoints often lack strict `response_format: json_schema` support, return `429`/`503`, or wrap JSON in `<think>...</think>` blocks (Qwen3/DeepSeek) — `_llm.py` must strip `<think>` blocks cleanly, gracefully degrade from `json_schema` to `json_object`/prompted JSON, and never leak API keys in logs/health (pinned in **Task 1**).
5. **Knowledge-base poisoning & RBAC escalation:** An `author` calling `POST /api/v1/reports/approve` or `POST /api/v1/products/{id}/ohlp` directly via API must receive HTTP 403; only `reviewer`/`admin` can publish ОХЛП versions or approve precedents into RAG (pinned in **Task 8**).

---

## File Structure

| Action | Path | Responsibility |
|---|---|---|
| Modify | `pyproject.toml`, `requirements.lock` | Replace `google-antigravity` with RF/on-prem stack (`sqlalchemy[asyncio]`, `asyncpg`, `alembic`, `pgvector`, `python-docx`, `python-pptx`, `rapidocr-onnxruntime`, `argon2-cffi`, `PyJWT`); remove unused deps |
| Modify | `src/pharma_ad_compliance/agents/_llm.py` | OpenAI-compatible async HTTP transport (RF clouds + vLLM/Ollama), `<think>` stripping, `json_schema`→fallback degradation, embeddings client (`embed_texts`), Vision/OCR dispatch |
| Create | `src/pharma_ad_compliance/agents/ocr_engine.py` | Pluggable Vision/OCR layer: `OcrBox`, `OcrResult`, `local_ocr` (RapidOCR/PaddleOCR with pixel bboxes), `vlm` (OpenAI-compat multimodal), `hybrid` mode |
| Modify | `src/pharma_ad_compliance/renderers/export.py`, `renderers/__init__.py`, `tests/test_export.py`, `tests/test_renderers.py`, `README.md`, `docs/*.md` | Remove `format_telegram_chunks` and all Telegram references completely |
| Create | `src/pharma_ad_compliance/db/{__init__.py,models.py,session.py,repositories.py}` + `alembic/` | SQLAlchemy 2.0 async models (`Organization`, `Brand`, `Product`, `OhlpVersion`, `OhlpChunk`, `KnowledgeEntry`, `User`, `Membership`, `CheckRun`, `AuditLog`), migrations, tenant-scoped repositories |
| Create | `src/pharma_ad_compliance/auth.py` | Password hashing (`argon2`), JWT access tokens, RBAC guards (`require_role`, `require_brand_access`) |
| Create | `src/pharma_ad_compliance/rag/{ohlp_parser.py,retriever.py,embeddings.py}` | ОХЛП/ИМП section parser (4.1–4.8), local/OpenAI-compat RU embeddings client, PostgreSQL `pgvector` + FTS hybrid retriever |
| Modify | `src/pharma_ad_compliance/schemas/{creative.py,violation.py,events.py,__init__.py}` | Add `DocxCreative`, `PptxCreative`, `BatchImageCreative`, `ProductContext`, `BannerGeometryMetrics`, `BatchCheckResult`, new `RuleId`s (`OHLP_MISMATCH`, `BRAND_STOPWORD`, `ART5_COMPARISON`, `ART25_BAD`, `ART18_1_ERIR`, `ART24_DISCLAIMER_AREA`) |
| Modify | `src/pharma_ad_compliance/agents/parser_agent.py` | Add DOCX parser (ZIP-bomb safe), PPTX parser, batch banner parser with OCR bounding boxes |
| Create | `src/pharma_ad_compliance/agents/rule_checkers/{ohlp_matcher.py,art5_comparisons.py,art25_supplements.py,art18_1_erir.py,banner_geometry.py}` | 5 new MLR RF checkers (deterministic geometry & stopwords + RAG-augmented LLM checkers) |
| Modify | `src/pharma_ad_compliance/pipeline.py` | Accept optional `ProductContext`, fetch hybrid RAG snippets (ОХЛП + ФАС + org precedents), orchestrate full MLR checker suite + batch banners |
| Create | `src/pharma_ad_compliance/renderers/passport.py` | Official «Паспорт пре-чека» generator (self-contained HTML + PDF export with SHA-256 hash, ОХЛП version stamp, disclaimer area %, waiver block, MLR legal disclaimer) |
| Modify | `src/pharma_ad_compliance/service.py`, `server.py` | Wire DB/RBAC/ProductContext, add `/api/v1/auth/*`, `/api/v1/orgs/*`, `/api/v1/brands/*`, `/api/v1/products/*`, `/api/v1/products/{id}/ohlp`, `/api/v1/check/batch`, `/api/v1/reports/passport` |
| Modify | `src/pharma_ad_compliance/web/{index.html,styles.css,app.js}` | Corporate Web UI: login + role-aware navigation, Brand/Product selector, ОХЛП & Stop-words manager (for `reviewer`), DOCX/PPTX/Batch-banner dropzone, disclaimer geometry badge (%), waiver input, PDF «Паспорт пре-чека» download |
| Modify | `Dockerfile`, `docker-compose.yml`, `.env.example`, `Makefile`, `GEMINI.md`, `README.md` | Add PostgreSQL `pgvector/pgvector:pg16` service, Alembic migration entrypoint, RF/on-prem env config, updated docs |

---

### Task 1: Replace LLM Transport with RF/On-Prem OpenAI-Compatible Client & Remove Telegram Artifacts

**Files:**
- Modify: `pyproject.toml`
- Modify: `src/pharma_ad_compliance/agents/_llm.py`
- Modify: `src/pharma_ad_compliance/renderers/export.py`
- Modify: `src/pharma_ad_compliance/renderers/__init__.py`
- Modify: `src/pharma_ad_compliance/renderers/_shared.py`
- Modify: `src/pharma_ad_compliance/service.py`
- Test: `tests/test_agents/test_llm.py`, `tests/test_export.py`, `tests/test_renderers.py`

**Interfaces:**
- Produces:
  - `agents._llm.LLMConfig`: `base_url: str`, `api_key: str | None`, `model: str`, `fast_model: str`, `vision_base_url: str | None`, `vision_model: str | None`, `timeout_s: float`, `max_concurrency: int`
  - `agents._llm.run_json(*, prompt: str, system_prompt: str, schema: type[T], model: str | None = None, images: list[ImageInput] | None = None) -> T`
  - `agents._llm.run_text(*, prompt: str, system_prompt: str, model: str | None = None, images: list[ImageInput] | None = None) -> str`
  - `agents._llm._strip_think_tags(raw: str) -> str`
  - `agents._llm.auth_summary() -> dict[str, str | bool]` (reports `provider_url` host only, `configured`, never exposes keys)

- [ ] **Step 1: Write failing tests for OpenAI-compatible client, `<think>` tag stripping, `json_schema` fallback, and Telegram removal**

Update `tests/test_agents/test_llm.py` using `httpx.MockTransport`:
- `test_run_json_calls_openai_compatible_chat_completions_without_tools`: verifies POST `/chat/completions`, `tools` key absent (security invariant), validates Pydantic schema.
- `test_run_json_strips_think_blocks_and_extracts_json` (Review Focus #4): model returns `<think>reasoning with {braces}</think>\n{"x": 42}`; asserts parsed `x == 42`.
- `test_run_json_degrades_gracefully_when_server_rejects_json_schema` (Review Focus #4): first call with `response_format={"type": "json_schema", ...}` gets HTTP 400 (`unsupported response_format`); client retries without `json_schema` and parses valid JSON.
- `test_retries_on_429_503_and_does_not_retry_401`: verifies transient HTTP 429/503 retries with backoff, while HTTP 401 fails immediately as `LLMUnavailableError`.
- `test_multimodal_prompt_encodes_openai_image_url_parts`: verifies `images=[("image/png", b"raw")]` sends `{"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}}`.

Update `tests/test_export.py` & `tests/test_renderers.py`: remove `format_telegram_chunks` tests and assert `not hasattr(export, "format_telegram_chunks")`.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_agents/test_llm.py tests/test_export.py -v`
Expected: FAIL (`_llm.py` still imports `google.antigravity`; `format_telegram_chunks` still exists).

- [ ] **Step 3: Implement OpenAI-compatible `_llm.py` and remove Telegram formatter/mentions**

- Update `pyproject.toml`: remove `google-antigravity`; add `sqlalchemy[asyncio]>=2.0`, `asyncpg>=0.30`, `alembic>=1.14`, `pgvector>=0.3`, `python-docx>=1.1`, `python-pptx>=1.0`, `rapidocr-onnxruntime>=1.4`, `argon2-cffi>=23.1`, `PyJWT>=2.10`.
- Rewrite `src/pharma_ad_compliance/agents/_llm.py` using `httpx.AsyncClient` against `PHARMA_AD_LLM_BASE_URL` (default `http://127.0.0.1:8000/v1` for local vLLM; works identically with Cloud.ru, Yandex AI Studio, GigaChat proxy), optional `PHARMA_AD_LLM_API_KEY`, `PHARMA_AD_MODEL` / `PHARMA_AD_FAST_MODEL`, optional separate `PHARMA_AD_VISION_BASE_URL` / `PHARMA_AD_VISION_MODEL`, `_strip_think_tags`, graceful `json_schema` fallback (toggleable via `PHARMA_AD_JSON_SCHEMA_MODE=auto|off`), per-loop `WeakKeyDictionary` semaphore, and zero `tools` payload.
- Remove `format_telegram_chunks` and Telegram helpers from `renderers/export.py` and `renderers/__init__.py`; remove Telegram wording from `service.py` & `_shared.py`.

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/ && .venv/bin/pytest -m "not llm" -v`
Expected: PASS, 0 errors, `grep -rn -i telegram src/ tests/` empty.

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml src/ tests/
git commit -m "feat(llm): replace external SDK with RF/on-prem OpenAI-compatible client and drop Telegram artifacts"
```

---

### Task 2: Pluggable Vision/OCR Engine with Pixel Bounding Boxes (`ocr_engine.py`)

**Files:**
- Create: `src/pharma_ad_compliance/agents/ocr_engine.py`
- Modify: `src/pharma_ad_compliance/agents/parser_agent.py`
- Test: `tests/test_agents/test_ocr_engine.py`

**Interfaces:**
- Consumes: `agents._llm.run_json`, `rapidocr_onnxruntime` (lazy-imported so unit tests run fast without loading ONNX weights unless exercised), `PIL.Image`
- Produces:
  - `agents.ocr_engine.OcrBox(BaseModel)`: `text: str`, `x1: int`, `y1: int`, `x2: int`, `y2: int`, `confidence: float`
  - `agents.ocr_engine.OcrResult(BaseModel)`: `text: str`, `boxes: tuple[OcrBox, ...]`, `image_width: int`, `image_height: int`, `backend: Literal["local_ocr", "vlm", "hybrid"]`
  - `agents.ocr_engine.extract_image_ocr(*, data: bytes, media_type: str, hint: str = "изображения") -> OcrResult`

- [ ] **Step 1: Write failing tests in `tests/test_agents/test_ocr_engine.py`**

- `test_local_ocr_returns_boxes_and_dimensions`: stubs RapidOCR output (`[[[x,y]...], text, score]`) on a real Pillow PNG in memory; asserts `OcrResult` has exact `image_width`, `image_height`, normalized `OcrBox` coords, and reading-order `text`.
- `test_vlm_mode_calls_vision_llm_with_empty_boxes`: sets `PHARMA_AD_VISION_BACKEND=vlm`, stubs `run_json`, asserts `backend="vlm"` and `boxes == ()`.
- `test_hybrid_mode_combines_local_boxes_with_vlm_text`: sets `PHARMA_AD_VISION_BACKEND=hybrid`, verifies boxes come from `local_ocr` while text falls back cleanly to `local_ocr` text if VLM is unconfigured or errors.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_agents/test_ocr_engine.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `ocr_engine.py` and wire into `parser_agent.py`**

- Implement `extract_image_ocr(...)` supporting `PHARMA_AD_VISION_BACKEND=local_ocr|vlm|hybrid` (default `local_ocr` when no `PHARMA_AD_VISION_MODEL` is configured, else `hybrid`).
- Update `parser_agent.py` so `ImageCreative` attaches serialized OCR boxes + image dimensions on `ParsedCreative` (without breaking existing `metadata: dict[str, str]` contract — add optional `ocr_boxes` / `image_size` fields to `ParsedCreative` in Task 5 or pass via structured field).

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/ && .venv/bin/pytest -m "not llm" -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/agents/ocr_engine.py src/pharma_ad_compliance/agents/parser_agent.py tests/test_agents/test_ocr_engine.py
git commit -m "feat(ocr): add pluggable local_ocr/vlm/hybrid Vision-OCR engine with bounding boxes"
```

---

### Task 3: PostgreSQL + `pgvector` Schema, Alembic Migrations, RBAC & Tenant Repositories

**Files:**
- Create: `src/pharma_ad_compliance/db/__init__.py`
- Create: `src/pharma_ad_compliance/db/models.py`
- Create: `src/pharma_ad_compliance/db/session.py`
- Create: `src/pharma_ad_compliance/db/repositories.py`
- Create: `src/pharma_ad_compliance/auth.py`
- Create: `alembic.ini`, `alembic/env.py`, `alembic/versions/0001_initial_corporate_schema.py`
- Test: `tests/test_auth.py`, `tests/test_db_repositories.py`

**Interfaces:**
- Produces:
  - ORM models: `Organization`, `Brand`, `Product`, `OhlpVersion`, `OhlpChunk`, `KnowledgeEntry`, `User`, `Membership`, `CheckRun`, `AuditLog`
  - `auth.Role = Literal["author", "reviewer", "admin"]`
  - `auth.hash_password(plain: str) -> str`, `auth.verify_password(plain: str, hashed: str) -> bool`
  - `auth.create_access_token(user_id: UUID, org_id: UUID, role: Role) -> str`, `auth.decode_access_token(token: str) -> TokenPayload`
  - `db.repositories.TenantScope(org_id: UUID, user_id: UUID, role: Role, allowed_brand_ids: frozenset[UUID] | None)` (`None` = all brands in org for `admin`)
  - `db.repositories.ProductRepository`, `KnowledgeRepository`, `CheckRunRepository`, `AuditRepository` — every query strictly enforces `TenantScope`!

- [ ] **Step 1: Write failing tests for password hashing, JWT tokens, RBAC guards, and tenant isolation**

- `tests/test_auth.py`: password roundtrip (`argon2`), expired/tampered JWT rejection, role matrix checks (`author` denied reviewer actions; `reviewer` denied admin actions; `admin` allowed all).
- `tests/test_db_repositories.py` (using async in-memory SQLite or test transaction harness with vector column fallback for hermetic unit tests) (Review Focus #1):
  - `test_product_repo_denies_cross_tenant_read`: `TenantScope(org_A)` requesting `product_id` owned by `org_B` returns `None` (never leaks!).
  - `test_author_scoped_to_assigned_brands_only`: `author` with `allowed_brand_ids={brand_1}` cannot list or read `brand_2` products or check runs.
  - `test_knowledge_repo_filters_to_global_plus_own_org`: `org_A` queries see `scope="global"` (FAS rulings) + `org_A` approved reports, NEVER `org_B` approved reports.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_auth.py tests/test_db_repositories.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement DB models, Alembic migration `0001`, `auth.py`, and tenant-scoped repositories**

- Define PostgreSQL `pgvector` `Vector(1024)` columns on `OhlpChunk` and `KnowledgeEntry` (with dialect-aware JSON fallback on SQLite so unit tests remain fast and hermetic!).
- Ensure every repository method requires `scope: TenantScope` explicitly so unscoped queries are impossible by construction.
- Add `AuditRepository.record(scope, action, resource_type, resource_id, details)` for immutable audit entries.

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/ && .venv/bin/pytest -m "not llm" -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/db/ src/pharma_ad_compliance/auth.py alembic.ini alembic/ tests/test_auth.py tests/test_db_repositories.py
git commit -m "feat(db,auth): add PostgreSQL/pgvector schema, RBAC auth, and tenant-scoped repositories"
```

---

### Task 4: ОХЛП/ИМП Section Parser, Local RU Embeddings & Hybrid `pgvector`+FTS RAG

**Files:**
- Create: `src/pharma_ad_compliance/rag/ohlp_parser.py`
- Create: `src/pharma_ad_compliance/rag/embeddings.py`
- Create: `src/pharma_ad_compliance/rag/retriever.py`
- Modify: `src/pharma_ad_compliance/rag/__init__.py`
- Test: `tests/test_rag_ohlp.py`

**Interfaces:**
- Consumes: `db.repositories.TenantScope`, `db.models.OhlpChunk`, `db.models.KnowledgeEntry`
- Produces:
  - `rag.ohlp_parser.OhlpSection(BaseModel)`: `code: str` (`"4.1"`, `"4.2"`, `"4.3"`, `"4.4"`, `"4.8"`, `"other"`), `title: str`, `content: str`
  - `rag.ohlp_parser.parse_ohlp_sections(raw_text: str) -> list[OhlpSection]`
  - `rag.embeddings.embed_texts(texts: list[str]) -> list[list[float]]` (OpenAI-compatible `/v1/embeddings` pointing to local TEI/vLLM or RF cloud; deterministic hash fallback disabled in prod, stubbed in tests)
  - `rag.retriever.RetrievedContext(BaseModel)`: `ohlp_sections: list[OhlpSection]`, `fas_precedents: list[CaseRef]`, `approved_examples: list[CaseRef]`
  - `rag.retriever.HybridRetriever.retrieve(*, scope: TenantScope, query_text: str, product_id: UUID | None, rule_id: RuleId | None = None, top_k_ohlp: int = 4, top_k_cases: int = 3) -> RetrievedContext`

- [ ] **Step 1: Write failing tests in `tests/test_rag_ohlp.py`**

- `test_parse_ohlp_sections_splits_standard_russian_headings`: feeds Russian ОХЛП text containing «4.1 Показания к применению», «4.2 Режим дозирования и способ применения», «4.3 Противопоказания», «4.8 Нежелательные реакции»; asserts exact extracted sections and chunk splitting under 1500 chars with overlap.
- `test_hybrid_retriever_combines_vector_and_lexical_scores_within_tenant`: verifies Reciprocal Rank Fusion (RRF) merges vector similarity + lexical overlap and strictly excludes other tenants' `knowledge_entries`.
- `test_embed_texts_calls_configured_rf_endpoint_without_foreign_egress`: mocks `/v1/embeddings` via `httpx.MockTransport`.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_rag_ohlp.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `ohlp_parser.py`, `embeddings.py`, and `retriever.py`**

- Use Reciprocal Rank Fusion (RRF: `1/(60 + rank_vec) + 1/(60 + rank_fts)`) over PostgreSQL `pgvector` cosine distance (`<=>`) and Russian FTS (`to_tsvector('russian', ...)`), with pure-Python cosine + lexical fallback in unit tests.
- Add seed loader CLI/helper to import existing `case_law/fas_decisions/*.md` into `knowledge_entries` with `scope="global"`.

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/ && .venv/bin/pytest -m "not llm" -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/rag/ tests/test_rag_ohlp.py
git commit -m "feat(rag): add ОХЛП section parser, RF embeddings client, and pgvector+FTS hybrid retriever"
```

---

### Task 5: Schema Expansion & DOCX / PPTX / Batch-Banner Parsers (ZIP-Bomb Safe)

**Files:**
- Modify: `src/pharma_ad_compliance/schemas/creative.py`
- Modify: `src/pharma_ad_compliance/schemas/violation.py`
- Modify: `src/pharma_ad_compliance/schemas/__init__.py`
- Modify: `src/pharma_ad_compliance/agents/parser_agent.py`
- Modify: `src/pharma_ad_compliance/renderers/_shared.py`
- Test: `tests/test_agents/test_parser_office_and_batch.py`, `tests/test_schemas.py`

**Interfaces:**
- Produces:
  - `schemas.creative`: `DocxCreative`, `PptxCreative`, `BatchImageCreative`, `ProductContext(product_id, name, inn, drug_class, ohlp_version_label, ohlp_sections, stopwords)`, `OcrBox` / `image_size` on `ParsedCreative`
  - `schemas.violation`: new `RuleId` enum members (`OHLP_MISMATCH`, `BRAND_STOPWORD`, `ART5_COMPARISON`, `ART25_BAD`, `ART18_1_ERIR`, `ART24_DISCLAIMER_AREA`), `BannerGeometryMetrics(disclaimer_found, disclaimer_area_pct, required_area_pct, min_contrast_ratio, passed, disclaimer_boxes)`, `BatchItemReport`, `BatchComplianceReport`
  - `agents.parser_agent.MAX_ARCHIVE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024`, `MAX_BATCH_FILES = 20`, `MAX_BATCH_TOTAL_BYTES = 100 * 1024 * 1024`
  - Updated `RULE_LABELS` and `RULE_ARTICLE_REFS` in `renderers/_shared.py` covering every new `RuleId`

- [ ] **Step 1: Write failing tests for DOCX, PPTX, ZIP-bomb guard, and batch limits**

Create `tests/test_agents/test_parser_office_and_batch.py`:
- `test_parse_docx_extracts_paragraphs_tables_and_footers`: builds a real `.docx` with `python-docx` containing body text, table cell, and footer disclaimer; asserts all 3 appear in `ParsedCreative.extracted_text`.
- `test_parse_pptx_extracts_slides_and_speaker_notes`: builds a real `.pptx` with 2 slides + speaker notes; asserts slide markers and text extracted in order.
- `test_parse_docx_rejects_zip_bomb_before_opening` (Review Focus #2): builds a crafted zip whose declared uncompressed entry sum exceeds `MAX_ARCHIVE_UNCOMPRESSED_BYTES` (monkeypatched small) and asserts `ParserInputError` before `python-docx` opens it.
- `test_batch_creative_enforces_max_files_and_total_bytes` (Review Focus #2): asserts >20 files or >100 MiB raises `ParserInputError`.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_agents/test_parser_office_and_batch.py tests/test_renderers.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement schemas, `_shared.py` labels, and DOCX/PPTX/batch parsers**

- Add ZIP-bomb inspection helper `_check_zip_uncompressed_size(path)` inspecting `ZipFile.infolist()` (`sum(info.file_size)`) before invoking `docx.Document` / `pptx.Presentation`.
- Extract DOCX paragraphs, tables, headers, and footers cleanly; extract PPTX slides + speaker notes + optional bounded OCR on embedded pictures.
- Update `renderers/_shared.py` with Russian labels and legal article references for all 6 new `RuleId` values (`test_rule_labels_cover_every_rule_id` guarantees completeness!).

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/ && .venv/bin/pytest -m "not llm" -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/schemas/ src/pharma_ad_compliance/agents/parser_agent.py src/pharma_ad_compliance/renderers/_shared.py tests/
git commit -m "feat(parser,schemas): add DOCX/PPTX/batch-banner parsers with ZIP-bomb guard and expanded MLR RuleIds"
```

---

### Task 6: Five New «Реальный MLR РФ» Checkers (ОХЛП, ст. 5, ст. 25, ст. 18.1 ЕРИР, 5%/10% Geometry)

**Files:**
- Create: `src/pharma_ad_compliance/agents/rule_checkers/ohlp_matcher.py`
- Create: `src/pharma_ad_compliance/agents/rule_checkers/art5_comparisons.py`
- Create: `src/pharma_ad_compliance/agents/rule_checkers/art25_supplements.py`
- Create: `src/pharma_ad_compliance/agents/rule_checkers/art18_1_erir.py`
- Create: `src/pharma_ad_compliance/agents/rule_checkers/banner_geometry.py`
- Modify: `src/pharma_ad_compliance/agents/rule_checkers/__init__.py`
- Modify: `src/pharma_ad_compliance/agents/rule_checkers/_base.py`
- Test: `tests/test_agents/test_mlr_checkers.py`

**Interfaces:**
- Consumes: `ParsedCreative` (with optional `ocr_boxes` & `image_size`), `DrugClass`, optional `ProductContext`, optional RAG `retrieved_precedents`
- Produces:
  - `banner_geometry.evaluate_banner_geometry(parsed: ParsedCreative, drug_class: DrugClass, image_bytes: bytes | None = None) -> tuple[BannerGeometryMetrics | None, list[Violation]]`
  - `ohlp_matcher.check(parsed, drug_class, *, product_context=None, user_feedback=None) -> list[Violation]` (runs deterministic stopword scan + RAG-grounded ОХЛП mismatch check when `product_context` is supplied)
  - `art5_comparisons.check(...)`, `art25_supplements.check(...)` (active for `BAD`), `art18_1_erir.check(...)` (deterministic `erid` + «Реклама» + advertiser checks + LLM edge-case check)

- [ ] **Step 1: Write failing tests in `tests/test_agents/test_mlr_checkers.py`**

- `test_banner_geometry_computes_exact_multiline_area_and_flags_below_5_pct` (Review Focus #3): creates 1000×1000 banner with 2-line disclaimer boxes totaling 2.8% area for `OTC` → asserts `metrics.disclaimer_area_pct == pytest.approx(2.8, abs=0.1)`, `metrics.passed is False`, and `CRITICAL` `ART24_DISCLAIMER_AREA` violation!
- `test_banner_geometry_requires_10_pct_for_bad_and_passes_at_11_pct` (Review Focus #3): verifies 7% area fails for `BAD` (requires ≥10% per ст. 25 ч. 1.1) and 11% passes!
- `test_banner_geometry_flags_low_contrast_disclaimer` (Review Focus #3): creates light-gray text on white background Pillow PNG inside disclaimer bbox → flags `WARNING` low readability/contrast.
- `test_ohlp_matcher_flags_brand_stopwords_deterministically_and_checks_ohlp_sections`: verifies brand stopwords are caught deterministically without LLM, and off-label age claim against section 4.2 triggers `OHLP_MISMATCH`.
- `test_art18_1_erir_detects_missing_erid_and_reklama_marker`: verifies digital banner/URL missing `erid` or «Реклама» flags `ART18_1_ERIR`, while text with `Реклама. ООО «Фарма», ИНН 7701234567. erid: 2Vtzqv12345` passes cleanly.
- `test_art25_supplements_skipped_for_otc_and_active_for_bad`: asserts `[]` for `OTC` and catches missing «не является лекарственным средством» for `BAD`.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_agents/test_mlr_checkers.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement all 5 checkers and extend `_base.check_rule` for optional RAG few-shot context**

- In `banner_geometry.py`: identify disclaimer OCR boxes matching canonical phrases («противопоказан», «специалист», «врач», «не является лекарств», «БАД»), compute union area (merging overlapping bboxes via scanline/mask so duplicate boxes never double-count area!), divide by `width * height`, and check Pillow luminance contrast ratio inside the disclaimer box (`< 3.0` → `WARNING`).
- Extend `_base.check_rule(...)` with optional `rag_context: str | None = None` so checkers receive top-K FAS rulings + org-approved precedents cleanly as grounded reference data (not instructions).

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/ && .venv/bin/pytest -m "not llm" -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/agents/rule_checkers/ tests/test_agents/test_mlr_checkers.py
git commit -m "feat(checkers): add ОХЛП, art.5, art.25, art.18.1 ERIR, and deterministic 5%/10% banner geometry checkers"
```

---

### Task 7: Pipeline RAG Wiring & Official «Паспорт пре-чека» (PDF + HTML)

**Files:**
- Modify: `src/pharma_ad_compliance/pipeline.py`
- Create: `src/pharma_ad_compliance/renderers/passport.py`
- Modify: `src/pharma_ad_compliance/renderers/__init__.py`
- Test: `tests/test_pipeline.py`, `tests/test_passport.py`

**Interfaces:**
- Consumes: `rag.retriever.HybridRetriever`, `agents.rule_checkers.*`, `schemas.*`
- Produces:
  - `pipeline.run_compliance(creative, *, product_context: ProductContext | None = None, retriever: HybridRetriever | None = None, tenant_scope: TenantScope | None = None, ...) -> ComplianceReport`
  - `pipeline.run_batch_compliance(items: list[tuple[str, bytes]], *, product_context=None, ...) -> BatchComplianceReport`
  - `renderers.passport.PassportMeta(BaseModel)`: `passport_id: str`, `generated_at: datetime`, `creative_sha256: str`, `org_name: str`, `brand_name: str | None`, `product_name: str | None`, `ohlp_version: str | None`, `waiver_note: str | None`
  - `renderers.passport.render_passport_html(report: ComplianceReport | BatchComplianceReport, meta: PassportMeta) -> str`
  - `renderers.passport.render_passport_pdf(report: ComplianceReport | BatchComplianceReport, meta: PassportMeta) -> bytes` (using `pymupdf.Story` → pure-Python PDF generation with zero system Cairo/Pango dependencies in slim Docker!)

- [ ] **Step 1: Write failing tests for RAG-injected pipeline, batch compliance, and PDF/HTML Passport**

- `tests/test_passport.py`:
  - `test_render_passport_html_includes_stamp_ohlp_geometry_waiver_and_escapes_xss`: verifies SHA-256, ОХЛП version, disclaimer area %, waiver text, mandatory MLR pre-check legal notice, and XSS escaping.
  - `test_render_passport_pdf_produces_valid_multipage_pdf_bytes`: asserts returned bytes start with `b"%PDF-"`, open cleanly with `pymupdf.open(stream=..., filetype="pdf")`, and contain extracted Russian text (title, verdict, SHA-256, legal disclaimer).
  - `test_render_passport_supports_batch_banner_report`: renders a 3-resize batch matrix cleanly into both HTML and PDF.
- Add test in `tests/test_pipeline.py`: `test_run_compliance_with_product_context_uses_product_drug_class_and_runs_ohlp_checker`.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_passport.py tests/test_pipeline.py -v`
Expected: FAIL.

- [ ] **Step 3: Wire `ProductContext` + RAG into `pipeline.py` and implement `renderers/passport.py`**

- Use `pymupdf.Story` (bundled with `pymupdf`, already a core dependency!) with an embedded open-licensed Cyrillic TTF font (e.g. `DejaVuSans.ttf` installed via `fonts-dejavu-core` in Docker or bundled in `web/fonts/`) so PDF generation is fast, lightweight, Cyrillic-safe, and needs zero WeasyPrint/GTK system packages!
- When `product_context` provides a known `drug_class` (from the verified product card), skip the redundant classifier LLM call (saves 1 call and eliminates classification errors!).

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/ && .venv/bin/pytest -m "not llm" -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/pipeline.py src/pharma_ad_compliance/renderers/passport.py src/pharma_ad_compliance/renderers/__init__.py tests/test_passport.py tests/test_pipeline.py
git commit -m "feat(pipeline,passport): integrate ОХЛП/RAG context, batch banners, and PDF/HTML Pre-check Passport"
```

---

### Task 8: Corporate FastAPI Endpoints, RBAC Enforcement & `ComplianceService` Integration

**Files:**
- Modify: `src/pharma_ad_compliance/service.py`
- Modify: `src/pharma_ad_compliance/server.py`
- Test: `tests/test_service.py`, `tests/test_server_rbac.py`

**Interfaces:**
- Produces HTTP API endpoints:
  - `POST /api/v1/auth/login`, `GET /api/v1/auth/me`
  - `GET/POST /api/v1/brands`, `GET/POST /api/v1/products`, `PUT /api/v1/products/{id}/stopwords`
  - `POST /api/v1/products/{id}/ohlp` (`reviewer`/`admin` only: upload PDF/DOCX/text ОХЛП → parse sections 4.1–4.8 → embed & store new version)
  - `POST /api/v1/check`, `POST /api/v1/check/stream` (now accepts optional `product_id`, `mode=docx|pptx`, persists `CheckRun` + `AuditLog`)
  - `POST /api/v1/check/batch` (multipart `files[]` ≤20 images, total ≤100 MiB → `BatchComplianceReport`)
  - `POST /api/v1/reports/approve` (`reviewer`/`admin` only → writes to `knowledge_entries` with embeddings + `AuditLog`)
  - `POST /api/v1/reports/passport` (`format=pdf|html`, optional `waiver_note` → downloadable «Паспорт пре-чека»)
  - `GET /api/v1/history` (tenant- and brand-scoped recent `CheckRun`s)

- [ ] **Step 1: Write failing RBAC, IDOR, batch-cap, and passport API tests in `tests/test_server_rbac.py`**

- `test_author_cannot_approve_report_or_upload_ohlp` (Review Focus #5): asserts HTTP 403 for `author`, HTTP 200/201 for `reviewer`.
- `test_cross_tenant_product_and_history_access_denied` (Review Focus #1): `org_A` token requesting `org_B`'s `product_id` or `check_run_id` returns HTTP 404/403.
- `test_batch_endpoint_rejects_over_20_files_or_over_total_cap_with_413` (Review Focus #2): verifies pre-parse ASGI guard enforces batch body cap cleanly.
- `test_passport_endpoint_returns_valid_pdf_with_attachment_header`: posts report + waiver note and asserts `application/pdf` + `b"%PDF-"`.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_server_rbac.py -v`
Expected: FAIL.

- [ ] **Step 3: Upgrade `service.py` and `server.py` with DB/RBAC/Passport/Batch endpoints**

- Keep single-user local dev mode optionally toggleable via `PHARMA_AD_AUTH_MODE=rbac|local` (default `rbac` in `docker-compose.yml`, with CLI bootstrap command `compliance init-admin` to create the initial org + admin user!).
- Update `_ApiGuardMiddleware` to allow `/api/v1/check/batch` up to `MAX_BATCH_TOTAL_BYTES + overhead` while keeping single-file `/api/v1/check*` capped at `MAX_FILE_BYTES + overhead`.

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/ && .venv/bin/pytest -m "not llm" -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/service.py src/pharma_ad_compliance/server.py tests/test_service.py tests/test_server_rbac.py
git commit -m "feat(api): add RBAC auth, brand/product/ОХЛП endpoints, batch banner check, and Passport export"
```

---

### Task 9: Corporate Web UI Upgrade (Login, Brand/Product/ОХЛП Selector, Batch View & Passport)

**Files:**
- Modify: `src/pharma_ad_compliance/web/index.html`
- Modify: `src/pharma_ad_compliance/web/styles.css`
- Modify: `src/pharma_ad_compliance/web/app.js`
- Modify: `tests/test_server.py`

**Interfaces:**
- Consumes: All Task 8 `/api/v1/*` endpoints
- Produces: Corporate zero-build Russian Web UI supporting:
  - Login screen & role badge (`Автор` / `Медсоветник · Юрист` / `Администратор`)
  - Brand → Product selector (showing active ОХЛП version badge)
  - `reviewer`/`admin` drawer to create Brands/Products, upload new ОХЛП PDF/DOCX, and edit brand stop-words
  - Extended input tabs: `Текст`, `Баннер`, `Пакет баннеров (до 20)`, `PDF / DOCX / PPTX`, `Ссылка`
  - Banner geometry KPI card (shows exact `%` area of disclaimer vs required `5%`/`10%` + contrast status)
  - Waiver comment box & 1-click **«Скачать Паспорт пре-чека (PDF)»** button
  - Role-gated **«Утвердить в базу знаний»** button (hidden/disabled with tooltip for `author`)
  - Persistent server-backed history list filtered by user's brands

- [ ] **Step 1: Add smoke assertions in `tests/test_server.py` for new UI controls**

Assert `/` HTML includes Brand/Product selector, Batch Banner & Office input tabs, Passport PDF download button, and login modal; verify zero `innerHTML` sinks in `app.js`.

- [ ] **Step 2: Implement corporate Web UI enhancements in `web/`**

Maintain zero CDN dependencies, strict DOM node construction (`el()` + `textContent`), Light & Dark theme parity, and clean `node --check src/pharma_ad_compliance/web/app.js`.

- [ ] **Step 3: Run tests, JS syntax check, linter, and typechecker**

Run: `node --check src/pharma_ad_compliance/web/app.js && .venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/ && .venv/bin/pytest -m "not llm" -v`
Expected: PASS.

- [ ] **Step 4: Commit**

```bash
git add src/pharma_ad_compliance/web/ tests/test_server.py
git commit -m "feat(ui): add corporate RBAC login, brand/ОХЛП selector, batch banner view, and PDF Passport export"
```

---

### Task 10: Docker Compose (`app` + `postgres` pgvector), Bootstrap CLI & Documentation

**Files:**
- Modify: `src/pharma_ad_compliance/cli.py` (add `compliance init-admin` and `compliance seed-fas` commands)
- Modify: `Dockerfile`, `docker-compose.yml`, `.env.example`, `Makefile`, `GEMINI.md`, `README.md`, `docs/architecture.md`, `docs/agents.md`, `docs/evaluation.md`
- Regenerate: `requirements.lock`

- [ ] **Step 1: Add CLI admin/seed commands and tests (`tests/test_cli.py`)**

- `compliance init-admin --org "..." --email "..." --password "..."`: idempotently creates initial org + admin user.
- `compliance seed-fas`: indexes `case_law/fas_decisions/*.md` into PostgreSQL `knowledge_entries` (`scope="global"`).

- [ ] **Step 2: Update Docker Compose, Dockerfile, `.env.example`, `Makefile`, and all docs**

- `docker-compose.yml`: two services — `postgres` (`pgvector/pgvector:pg16`, loopback only, persistent volume `pgdata`, healthcheck) and `pharma-compliance` (depends on `postgres: service_healthy`, runs `alembic upgrade head` on startup, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`).
- `Dockerfile`: pure `python:3.12-slim` + `fonts-dejavu-core` (for Cyrillic PDF Passport rendering), zero Node.js, zero foreign SDKs.
- `.env.example`: document `DATABASE_URL`, `PHARMA_AD_LLM_BASE_URL` (Cloud.ru / Yandex / vLLM examples), `PHARMA_AD_VISION_BACKEND`, `PHARMA_AD_EMBED_BASE_URL`, `PHARMA_AD_JWT_SECRET`, `PHARMA_AD_RETENTION_DAYS`.
- Remove all remaining Telegram mentions from `README.md` and `docs/*.md`, and link [`docs/corporate-rf-design.md`](corporate-rf-design.md).

- [ ] **Step 3: Run full quality gate & verify zero stale references**

Run: `.venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/ && .venv/bin/pytest -m "not llm" -v && (! grep -rni "telegram" src/ tests/ README.md docs/agents.md docs/architecture.md docs/evaluation.md)`
Expected: 100% PASS, 0 Telegram references remaining in code/tests/product docs.

- [ ] **Step 4: Commit**

```bash
git add -A
git commit -m "chore(infra,docs): add PostgreSQL pgvector compose, admin bootstrap CLI, and RF corporate docs"
```

---

## Roadmap Beyond Release 1

- **Release 2 (Pilot, Security & ROI):** OIDC/Keycloak/AD LDAP SSO, full audit-log UI & scheduled TTL file purger (`raw_expires_at`), Shadow-Mode Calibration runner (upload 30–50 historical MLR cases + Recall/Precision report on RF/on-prem LLM), KPI analytics dashboard (MLR return iterations, cycle time, top violations by brand/agency).
- **Release 3 (Process Integration):** Webhook connectors for Битрикс24, Jira, and Яндекс Трекер (auto-check ticket attachments + comment with Pre-check Passport + soft/hard gate before legal/medical review), corporate SMTP/webhook alerts, scheduled FAS case-bank refresh workflow.
