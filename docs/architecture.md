# Architecture

Product requirements, 152-FZ sovereignty constraints, and Release 2–3 roadmap live in [`corporate-rf-design.md`](corporate-rf-design.md).

## Pipeline

```
                ┌─────────────────────────────────────────────┐
                │   Creative input                            │
                │ Text | Image | Batch (≤20) | URL | PDF |    │
                │ DOCX | PPTX                                 │
                └──────────────────────┬──────────────────────┘
                                       │
                                       ▼
                ┌─────────────────────────────────────────────┐
                │ parser_agent + ocr_engine                   │
                │  text:  passthrough                         │
                │  url:   httpx + BS4 (SSRF guard)            │
                │  image: local_ocr (RapidOCR) / vlm / hybrid │
                │  pdf:   PyMuPDF (+ OCR fallback)            │
                │  docx / pptx: python-docx / python-pptx     │
                │         (zip-bomb guard + embedded OCR)     │
                └──────────────────────┬──────────────────────┘
                                       │  ParsedCreative (text + ocr_boxes + image_size)
                                       ▼
                ┌─────────────────────────────────────────────┐
                │ drug_classifier_agent                       │  ← FAST_MODEL
                │  → DrugClass (RX|OTC|BAD|UNKNOWN)           │    (skipped when ProductContext
                └──────────────────────┬──────────────────────┘     supplies drug_class)
                                       │
                                       ▼
                ┌─────────────────────────────────────────────┐
                │ HybridRetriever (optional, tenant-scoped)   │
                │  pgvector cosine + Russian FTS (RRF)        │
                │  → ОХЛП sections + FAS + approved examples  │
                └──────────────────────┬──────────────────────┘
                                       │
        ┌──────────────────────────────┼──────────────────────────────────────────┐
        │ asyncio.gather (9 ALL_CHECKERS + optional ohlp_matcher, DEFAULT_MODEL)  │
        │                                                                         │
        │  art24_p1_minors           art24_p4_doctor_recommendation               │
        │  art24_p2_specific_cases   art24_p5_mandatory_disclaimer (skip BAD)     │
        │  art24_p3_no_side_effects  art24_other                                  │
        │  art5_comparisons          art25_supplements (BAD only)                 │
        │  art18_1_erir              ohlp_matcher (stopwords + ОХЛП)              │
        │                                                                         │
        │  + banner_geometry (deterministic, OCR bbox area % + WCAG contrast)     │
        └──────────────────────────────┬──────────────────────────────────────────┘
                                       │
                                       ▼
                ┌─────────────────────────────────────────────┐
                │ aggregator_agent                            │  pure Python
                │  dedupe + cross-rule + sort by severity     │
                └──────────────────────┬──────────────────────┘
                                       │
                                       ▼
                ┌─────────────────────────────────────────────┐
                │ case_law_matcher                            │  pure Python
                │  attach FAS / approved precedents to CRIT   │
                └──────────────────────┬──────────────────────┘
                                       │
                                       ▼
                ┌─────────────────────────────────────────────┐
                │ editor_agent                                │  ← FAST_MODEL
                │  up to 3 frames: mechanism | jtbd | benefit │
                └──────────────────────┬──────────────────────┘
                                       │
             ┌─────────────────────────┴─────────────────────────┐
             ▼                                                   ▼
┌──────────────────────────────┐                   ┌──────────────────────────────┐
│ recheck_agent (default)      │                   │ quality_agent                │
│  1 batched FAST_MODEL call   │                   │  5-criterion rubric          │
│  per variant                 │                   │  (0–100, FAST_MODEL,         │
│  (STRICT_RECHECK=1 →         │                   │   best-effort)               │
│   all 9 ALL_CHECKERS)        │                   │                              │
└──────────────┬───────────────┘                   └──────────────┬───────────────┘
               └───────────────────────┬──────────────────────────┘
                                       ▼
                      ComplianceReport / BatchComplianceReport
                                       │
                                       ▼
                            ComplianceService → CheckResult
                   (annotated_segments, variant_diffs, elapsed_s)
                                       │
                         ┌─────────────┴─────────────┐
                         ▼                           ▼
                FastAPI server.py              Typer cli.py
           RBAC + REST + SSE + Web UI     check | serve | eval |
           + «Паспорт пре-чека» PDF/HTML   init-admin | seed-fas
```

## Why this shape

- **Parallel per-rule checkers** rather than one mega-prompt: each checker owns a focused statutory subsection (ст. 24, ст. 5, ст. 25, ст. 18.1), keeping false positives low.
- **Deterministic checks run without LLM cost or hallucination:** `aggregator_agent`, `case_law_matcher`, `banner_geometry` (area % and WCAG luminance contrast from OCR bounding boxes), brand stopwords in `ohlp_matcher`, mandatory `erid`/`Реклама`/advertiser checks in `art18_1_erir`, and mandatory БАД disclaimer checks in `art25_supplements`.
- **Drug classifier runs upstream of checkers** because `art24_p5_mandatory_disclaimer` is skipped for `DrugClass.BAD` and `art25_supplements` runs only for `DrugClass.BAD`. When a `ProductContext` already specifies `drug_class != UNKNOWN`, the LLM classifier call is skipped.
- **Editor only runs when there is something to fix** (skipped when `include_rewrite=False` or `violations == []`).
- **Batched `recheck_agent`** performs 1 structured `FAST_MODEL` call per variant instead of re-running all 9 checkers (set `PHARMA_AD_STRICT_RECHECK=1` to run all 9 `ALL_CHECKERS` per variant).
- **Single shared facade (`ComplianceService`).** Both the FastAPI server and the Typer CLI call [`service.py`](../src/pharma_ad_compliance/service.py) instead of duplicating orchestration, input validation, or temp-file cleanup.

## LLM transport & Vision/OCR

### OpenAI-compatible LLM (`agents/_llm.py`)

All LLM calls go through [`agents/_llm.py`](../src/pharma_ad_compliance/agents/_llm.py) against any RF or on-prem OpenAI-compatible `POST /chat/completions` endpoint (Cloud.ru Foundation Models, Yandex Cloud AI Studio, GigaChat OpenAI-compatible proxy, local vLLM / SGLang / Ollama):

- **Zero tool definitions invariant:** `_build_payload` never sends `tools`, `tool_choice`, or `functions`. Untrusted creatives, PDFs, DOCX/PPTX files, images, and fetched URLs can never invoke actions.
- **Dynamic configuration (`load_llm_config()`):** `PHARMA_AD_LLM_BASE_URL`, `PHARMA_AD_LLM_API_KEY`, `PHARMA_AD_MODEL` (default `Qwen/Qwen2.5-72B-Instruct`), `PHARMA_AD_FAST_MODEL` (default `Qwen/Qwen2.5-14B-Instruct`), `PHARMA_AD_VISION_BASE_URL`, `PHARMA_AD_VISION_MODEL`, `PHARMA_AD_JSON_SCHEMA_MODE` (`auto` | `off`), `PHARMA_AD_LLM_TIMEOUT`, `PHARMA_AD_MAX_CONCURRENCY`.
- **Resilience:** `<think>...</think>` stripping, automatic one-shot fallback when `response_format: json_schema` is rejected (HTTP 400/422), `_extract_json` fenced/raw-decode extraction, per-event-loop `asyncio.Semaphore`, exponential backoff retries on transient HTTP 429/5xx and transport errors, and secret redaction (`_redact_secret`, `_safe_preview`).
- `auth_summary()` exposes only non-secret fields (`mode`, `configured`, `provider_host`, `has_api_key`).

### Pluggable Vision/OCR (`agents/ocr_engine.py`)

[`ocr_engine.py`](../src/pharma_ad_compliance/agents/ocr_engine.py) returns `OcrResult(text, boxes, image_width, image_height, backend)`:
- `local_ocr` (default when `PHARMA_AD_VISION_MODEL` is unset): `RapidOCR` with serialized inference lock, `onnxruntime.disable_telemetry_events()`, reading-order sorting, and configurable Cyrillic PP-OCR weight overrides (`PHARMA_AD_OCR_CONFIG_PATH`, `PHARMA_AD_OCR_DET_MODEL_PATH`, `PHARMA_AD_OCR_REC_MODEL_PATH`, `PHARMA_AD_OCR_REC_KEYS_PATH`).
- `vlm`: OpenAI-compatible Vision LLM (`boxes=()`).
- `hybrid`: retains exact `RapidOCR` pixel bounding boxes while preferring VLM text (falls back cleanly to `local_ocr` text on VLM failure).

## Persistence, RBAC & Hybrid RAG

- **Database ([`db/models.py`](../src/pharma_ad_compliance/db/models.py), [`alembic/`](../alembic/)):** PostgreSQL 16 + `pgvector` (`vector(1024)` dialect-aware `EmbeddingVector`, falling back to `JSON` on SQLite for hermetic tests). Tables: `organizations`, `brands`, `users`, `products`, `ohlp_versions`, `ohlp_chunks`, `knowledge_entries`, `memberships`, `check_runs` (with `raw_expires_at` TTL), `audit_logs`.
- **Auth & RBAC ([`auth.py`](../src/pharma_ad_compliance/auth.py)):** Argon2id password hashing (`argon2-cffi`), HS256 JWT (`PyJWT`, `PHARMA_AD_JWT_SECRET` ≥ 32 bytes), roles `author < reviewer < admin`, and `TenantScope(org_id, user_id, role, allowed_brand_ids)`.
- **Tenant-scoped repositories ([`db/repositories.py`](../src/pharma_ad_compliance/db/repositories.py)):** `BrandRepository`, `ProductRepository`, `KnowledgeRepository`, `CheckRunRepository`, and `AuditRepository` require `TenantScope` on every query.
- **Hybrid RAG ([`rag/`](../src/pharma_ad_compliance/rag/)):**
  - `ohlp_parser.py` splits ОХЛП/ИМП documents into numbered regulatory sections (4.1–5.1, etc.).
  - `embeddings.py` calls OpenAI-compatible `POST /embeddings` (default `BAAI/bge-m3`, dim 1024).
  - `retriever.py` fuses `pgvector` cosine distance (`<=>`) and PostgreSQL `russian` FTS (`ts_rank`) with RRF (`RRF_K = 60`), degrading gracefully to lexical-only offline. `seed_fas_decisions` idempotently loads `case_law/fas_decisions/*.md` as `scope="global"`.

## Service, API, Passport & Web UI

- **`ComplianceService`** ([`service.py`](../src/pharma_ad_compliance/service.py)): `check_text`, `check_url`, `check_bytes`, `check_preset`, `check_batch`, `approve`, `list_presets`, `health`.
- **FastAPI server** ([`server.py`](../src/pharma_ad_compliance/server.py)):
  - Auth mode auto-resolves to `rbac` when `DATABASE_URL` (or `PHARMA_AD_DATABASE_URL`) is set, or `local` otherwise (override with `PHARMA_AD_AUTH_MODE`).
  - `_ApiGuardMiddleware` (pure ASGI) enforces pre-parse upload size limits on single, batch, and OHLP upload endpoints and validates auth (HS256 JWT in `rbac` mode, or optional constant-time `PHARMA_AD_API_TOKEN` in `local` mode).
  - Routes cover auth (`/api/v1/auth/login`, `/api/v1/auth/me`), catalog (`/api/v1/brands`, `/api/v1/products`, stopwords, `/api/v1/products/{id}/ohlp`), checks (`/api/v1/check`, `/api/v1/check/stream`, `/api/v1/check/batch`), reporting (`/api/v1/reports/approve`, `/api/v1/reports/export`, `/api/v1/reports/passport`), and audit history (`/api/v1/history`).
- **Pre-check Passport ([`renderers/passport.py`](../src/pharma_ad_compliance/renderers/passport.py)):** renders XSS-escaped HTML and multipage Cyrillic-safe PDF via pure-Python `pymupdf.Story` + `DejaVuSans.ttf` (`fonts-dejavu-core` in Docker, overridable with `PHARMA_AD_PDF_FONT_PATH`). Includes SHA-256 stamp, ОХЛП version, waiver note, banner geometry metrics, and mandatory legal disclaimer.
- **Web UI (`src/pharma_ad_compliance/web/`):** air-gapped vanilla HTML/CSS/ES-module JS with zero CDN links and zero unsafe HTML sinks (`innerHTML`, etc.). Supports RBAC login, brand/product/ОХЛП selector, single and batch banner modes, SSE stepper, Legal/Brand persona switcher, word diff, exports, Pre-check Passport download, approval workflow, and history view.

## Data shapes

- **`ComplianceReport`** ([`schemas/violation.py`](../src/pharma_ad_compliance/schemas/violation.py)): provenance (`creative_id`, `source_kind`, `drug_class`, `extracted_text`), `violations`, `rewrite_variants`, legacy `rewritten_text`, `banner_geometry`, `metadata`, and `diagnostics` (e.g. `failed_checkers`, `banner_contrast_unavailable`).
- **`BatchComplianceReport`**: `batch_id`, `items: tuple[BatchItemReport, ...]`, aggregate `total_critical`, `failed_items`, `is_compliant`.
- **`ProductContext`** ([`schemas/creative.py`](../src/pharma_ad_compliance/schemas/creative.py)): `product_id`, `name`, `drug_class`, `ohlp_version`, `ohlp_sections`, `stopwords`.
- **`CheckResult`** ([`service.py`](../src/pharma_ad_compliance/service.py)): wraps `report`, `elapsed_s`, `annotated_segments`, `variant_diffs`.
- **`PipelineEvent`** ([`schemas/events.py`](../src/pharma_ad_compliance/schemas/events.py)): immutable SSE progress events across `parser`, `classifier`, `checkers`, `aggregator`, `precedents`, `editor`, `verify_and_score`, `done`.

## Failure modes (and mitigations)

| Failure | Mitigation |
|---|---|
| Reasoning tags / prose around JSON | `_strip_think_tags` + `_extract_json` (fenced block, then `JSONDecoder.raw_decode`) |
| Endpoint rejects `response_format: json_schema` | One-shot automatic retry omitting `response_format` with schema appended as system hint |
| Invalid JSON / schema mismatch | `LLMOutputError` (HTTP `502` in `server.py`, exit code `1` in CLI) |
| Model invents wrong `rule_id` | `_base.check_rule` enforces checker's `rule_id`; `recheck_agent` coerces unknown IDs to `ART24_OTHER` |
| Single checker raises | `asyncio.gather(return_exceptions=True)` preserves partial results; slug recorded in `diagnostics["failed_checkers"]` |
| Banner contrast unreadable | Logged and flagged via `diagnostics["banner_contrast_unavailable"]` |
| Embedding endpoint unreachable | `HybridRetriever` and `seed_fas_decisions` degrade cleanly to lexical-only without failing |
| Unsafe URL / oversized upload / zip bomb | `ParserInputError` before any LLM call (SSRF guard, redirect re-checks, zip/PDF/batch limits) |
| Transient HTTP 429/5xx or network error | Exponential backoff retries (`_MAX_RETRIES = 2`); auth/4xx errors fail fast with redacted preview |
