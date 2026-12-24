# GEMINI.md

Guidance for coding agents working in `pharma-ad-compliance-agent`.

## Overview

Corporate Russian-perimeter multi-agent compliance checker for Russian pharmaceutical advertising (FZ-38 art. 24, art. 5, art. 25, art. 18.1, plus ОХЛП/ИМП and banner disclaimer geometry), built on:
- **RF / on-prem OpenAI-compatible LLM endpoints** (`POST /chat/completions`: local vLLM / SGLang / Ollama, Cloud.ru Foundation Models, Yandex Cloud AI Studio, GigaChat OpenAI-compatible proxy) — zero foreign LLM SDKs or egress
- **Pluggable Vision/OCR** (`local_ocr` RapidOCR with pixel bounding boxes / `vlm` / `hybrid`)
- **PostgreSQL 16 + `pgvector`** (`vector(1024)` + Russian FTS hybrid RAG with RRF), SQLAlchemy 2.0 async ORM, Alembic migrations, Argon2id + HS256 JWT RBAC (`author` / `reviewer` / `admin`)
- **FastAPI** server + air-gapped static Web UI (`src/pharma_ad_compliance/server.py`, `src/pharma_ad_compliance/web/`)
- **Typer** CLI (`compliance check|serve|eval|init-admin|seed-fas`)

Default models: `PHARMA_AD_MODEL=Qwen/Qwen2.5-72B-Instruct` (rule checkers) and `PHARMA_AD_FAST_MODEL=Qwen/Qwen2.5-14B-Instruct` (classifier, recheck, editor rewrite, quality scoring, VLM OCR fallback).

Product architecture & 152-FZ design spec: [`docs/corporate-rf-design.md`](docs/corporate-rf-design.md).

## Safety & Security Invariants

1. **Zero tool definitions on untrusted ad copy (`_build_payload` invariant):**
   All LLM calls go through `src/pharma_ad_compliance/agents/_llm.py`, which builds `/chat/completions` payloads without `tools`, `tool_choice`, or `functions`. Never enable tool calling when processing creatives — ad text, banners, PDFs, DOCX, PPTX, and web pages are untrusted data.
2. **SSRF, archive-bomb & PDF decompression guards (`src/pharma_ad_compliance/agents/parser_agent.py`):**
   - Rejects URLs resolving to private, loopback, link-local, or reserved IPs unless `PHARMA_AD_ALLOW_PRIVATE_URLS=1` (local dev/testing only; never enable in production).
   - Caps URL redirects (`_URL_MAX_REDIRECTS = 5`), download size (`PHARMA_AD_URL_MAX_BYTES`, default 5 MiB), and extracted text (`PHARMA_AD_URL_TEXT_LIMIT`, default 8000 chars).
   - Caps uploaded/local files (`MAX_FILE_BYTES`, default 20 MiB), batch banner counts/bytes (`MAX_BATCH_FILES=20`, `MAX_BATCH_TOTAL_BYTES=100 MiB`), DOCX/PPTX zip expansion (`MAX_ARCHIVE_UNCOMPRESSED_BYTES=50 MiB`, max 2000 entries, 100:1 ratio), PDF pages (`_PDF_MAX_PAGES`, default 30), OCR pages (`_PDF_MAX_OCR_PAGES`, default 15), and raster megapixels (`_PDF_MAX_PAGE_MEGAPIXELS = 50`).
3. **API auth, tenant isolation & body caps (`src/pharma_ad_compliance/server.py`, `db/repositories.py`):**
   - Default `PHARMA_AD_AUTH_MODE=rbac` when `DATABASE_URL` (or `PHARMA_AD_DATABASE_URL`) is configured: HS256 JWT (`PHARMA_AD_JWT_SECRET`, ≥ 32 bytes) + Argon2id passwords + mandatory `TenantScope` filtering across `Organization → Brand → Product`.
   - In `local` mode, `_ApiGuardMiddleware` validates `Authorization: Bearer <token>` in constant time on all `/api/v1/*` routes except public `/api/v1/health` whenever `PHARMA_AD_API_TOKEN` is non-empty.
   - Enforces single-upload, batch-upload, and OHLP body size limits before Starlette parses multipart form data.
4. **Secrets hygiene:**
   - Never commit `.env` or `.env.*` secret files (only `.env.example` is tracked; all others remain ignored in `.gitignore` and `.dockerignore`).
   - Do not expose API keys, JWT secrets, or plaintext passwords in logs, CLI output, health responses, or error messages.
   - Keep `onnxruntime.disable_telemetry_events()` enabled inside `ocr_engine.py`.

## Key Modules

- `src/pharma_ad_compliance/agents/_llm.py` — OpenAI-compatible HTTP client, dynamic config, `<think>` stripping, JSON-schema fallback, concurrency semaphore, retries, secret redaction.
- `src/pharma_ad_compliance/agents/ocr_engine.py` — Pluggable `local_ocr` (RapidOCR + Cyrillic PP-OCR weight overrides), `vlm`, and `hybrid` OCR returning pixel bounding boxes.
- `src/pharma_ad_compliance/agents/parser_agent.py` — Text/image/batch-banner/PDF/DOCX/PPTX/URL ingestion, OCR dispatch, SSRF & zip/PDF guards.
- `src/pharma_ad_compliance/agents/drug_classifier_agent.py` — Classifies Rx / OTC / dietary supplement creatives (skipped when `ProductContext.drug_class` is known).
- `src/pharma_ad_compliance/agents/rule_checkers/` — 9 parallel `ALL_CHECKERS` (`art24_*`, `art5_comparisons`, `art25_supplements`, `art18_1_erir`) plus `ohlp_matcher` and deterministic `banner_geometry`.
- `src/pharma_ad_compliance/agents/aggregator_agent.py` — Deduplication and severity merging.
- `src/pharma_ad_compliance/agents/recheck_agent.py` — Verifies rewritten variants (`PHARMA_AD_STRICT_RECHECK=1` runs all 9 `ALL_CHECKERS`).
- `src/pharma_ad_compliance/agents/editor_agent.py` — Generates `mechanism`, `jtbd`, and `benefit` compliant rewrites.
- `src/pharma_ad_compliance/agents/quality_agent.py` — 5-criterion 0–100 rewrite rubric scoring.
- `src/pharma_ad_compliance/auth.py` — Argon2id hashing, HS256 JWT tokens, `TenantScope`, RBAC helpers.
- `src/pharma_ad_compliance/db/` — SQLAlchemy 2.0 ORM models (`models.py`), async session helpers (`session.py`), tenant-scoped repositories (`repositories.py`).
- `src/pharma_ad_compliance/rag/` — `law_index.py`, `ohlp_parser.py`, OpenAI-compatible `embeddings.py` (`BAAI/bge-m3`, dim 1024), `HybridRetriever` + `seed_fas_decisions` (`retriever.py`).
- `src/pharma_ad_compliance/pipeline.py` — End-to-end single and batch orchestration and progress callbacks.
- `src/pharma_ad_compliance/service.py` — Shared `ComplianceService` facade (`HealthStatus`, `CheckResult`, `DemoPreset`).
- `src/pharma_ad_compliance/server.py` — FastAPI REST + RBAC + SSE streaming + batch check + Pre-check Passport + static Web UI.
- `src/pharma_ad_compliance/cli.py` — `compliance check`, `serve`, `eval`, `init-admin`, `seed-fas`.
- `src/pharma_ad_compliance/case_law_matcher.py` & `storage.py` — Lexical FAS decision & approved report matching/persistence (`PHARMA_AD_CASE_LAW_DIR`, `PHARMA_AD_APPROVED_DIR`).
- `src/pharma_ad_compliance/schemas/` — Pydantic models (`ComplianceReport`, `BatchComplianceReport`, `ProductContext`, `OcrBox`, `BannerGeometryMetrics`, `Violation`, `RewriteVariant`, `PipelineEvent`, `RuleId`, `Severity`).
- `src/pharma_ad_compliance/renderers/` — Export formatters (`txt`, `md`, `html`, `json`), annotated diffs, and Cyrillic-safe «Паспорт пре-чека» (`passport.py`, HTML & PDF via `pymupdf.Story` + `fonts-dejavu-core`).
- `alembic/` — Async migrations (`0001_initial_corporate_schema.py`).

## Mandatory Verification Commands

Run after code changes before finishing:

```bash
make lint        # .venv/bin/python -m ruff check src/ tests/ alembic/
make typecheck   # .venv/bin/python -m mypy src/
make test        # .venv/bin/python -m pytest -m "not llm"
```

Other helpful targets:
- `make serve` — run the local FastAPI server with `--reload` on `http://127.0.0.1:8501`.
- `make migrate` — run `alembic upgrade head`.
- `make coverage` — run non-LLM tests with branch coverage report (`htmlcov/`).
- `make docker-up` / `make docker-down` — build and manage `postgres` (`pgvector/pgvector:pg16`) + read-only `pharma-compliance`.
- `make lock` — regenerate `requirements.lock` from `.venv`.

Workspace skills live under `.agents/skills/` (`karpathy-guidelines`, `pharma-compliance-check`).
