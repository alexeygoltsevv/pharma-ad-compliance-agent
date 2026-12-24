# GEMINI.md

Guidance for Antigravity / Gemini agents working in `pharma-ad-compliance-agent`.

## Overview

Multi-agent compliance checker for Russian pharmaceutical advertising (FZ-38 art. 24), built on:
- **`google-antigravity` SDK** (Gemini Developer API via `GEMINI_API_KEY`, or Vertex AI via `PHARMA_AD_VERTEX=1`)
- **FastAPI** local server + static Web UI (`src/pharma_ad_compliance/server.py`, `src/pharma_ad_compliance/web/`)
- **Typer** CLI (`compliance check|serve|eval`)

Default models: `PHARMA_AD_MODEL=gemini-2.5-pro` (rule checkers) and `PHARMA_AD_FAST_MODEL=gemini-2.5-flash` (classifier, OCR, recheck, editor rewrite, quality scoring).

## Safety & Security Invariants

1. **No tools or subagents on untrusted ad copy (`CapabilitiesConfig(enabled_tools=[], enable_subagents=False)` invariant):**
   All LLM calls go through `src/pharma_ad_compliance/agents/_llm.py`, which builds `LocalAgentConfig` with `CapabilitiesConfig(enabled_tools=[], enable_subagents=False)`. Never enable built-in tools or subagents when processing creatives — ad text, banners, PDFs, and web pages are untrusted data.
2. **SSRF & PDF decompression guards (`src/pharma_ad_compliance/agents/parser_agent.py`):**
   - Rejects URLs resolving to private, loopback, link-local, or reserved IPs unless `PHARMA_AD_ALLOW_PRIVATE_URLS=1` (local dev/testing only; never enable in production).
   - Caps URL redirects (`_URL_MAX_REDIRECTS = 5`), download size (`PHARMA_AD_URL_MAX_BYTES`, default 5 MiB), and extracted text (`PHARMA_AD_URL_TEXT_LIMIT`, default 8000 chars).
   - Caps uploaded/local files (`MAX_FILE_BYTES`, default 20 MiB), PDF pages (`_PDF_MAX_PAGES`, default 30), OCR pages (`_PDF_MAX_OCR_PAGES`, default 15), and raster megapixels (`_PDF_MAX_PAGE_MEGAPIXELS = 50`).
3. **API auth & body caps (`src/pharma_ad_compliance/server.py`):**
   - `_ApiGuardMiddleware` validates `Authorization: Bearer <token>` in constant time on all `/api/v1/*` routes except public `/api/v1/health` whenever `PHARMA_AD_API_TOKEN` is non-empty.
   - Enforces upload body size limits before Starlette parses multipart form data.
4. **Secrets hygiene:**
   - Never commit `.env` or `.env.*` secret files (only `.env.example` is tracked; all others remain ignored in `.gitignore` and `.dockerignore`).
   - Do not expose API keys in logs, health responses, or error messages.

## Key Modules

- `src/pharma_ad_compliance/agents/_llm.py` — Antigravity SDK wrapper, auth resolution, concurrency semaphore, retries, timeouts, safety lockdown.
- `src/pharma_ad_compliance/agents/parser_agent.py` — Text/image/PDF/URL ingestion, Vision OCR, SSRF & PDF guards.
- `src/pharma_ad_compliance/agents/drug_classifier_agent.py` — Classifies Rx / OTC / dietary supplement creatives.
- `src/pharma_ad_compliance/agents/rule_checkers/` — 6 parallel FZ-38 art. 24 checkers (`_base.py` + `art24_*.py`).
- `src/pharma_ad_compliance/agents/aggregator_agent.py` — Deduplication and severity merging.
- `src/pharma_ad_compliance/agents/recheck_agent.py` — Verifies rewritten variants (`PHARMA_AD_STRICT_RECHECK=1` runs all 6 checkers).
- `src/pharma_ad_compliance/agents/editor_agent.py` — Generates `mechanism`, `jtbd`, and `benefit` compliant rewrites.
- `src/pharma_ad_compliance/agents/quality_agent.py` — 5-criterion 0–100 rewrite rubric scoring.
- `src/pharma_ad_compliance/pipeline.py` — End-to-end orchestration and progress callbacks.
- `src/pharma_ad_compliance/service.py` — Shared `ComplianceService` facade (`HealthStatus`, `CheckResult`, `DemoPreset`).
- `src/pharma_ad_compliance/server.py` — FastAPI REST + SSE streaming + exports + static Web UI.
- `src/pharma_ad_compliance/cli.py` — `compliance check`, `compliance serve`, `compliance eval`.
- `src/pharma_ad_compliance/case_law_matcher.py` & `storage.py` — FAS decision & approved report matching/persistence (`PHARMA_AD_CASE_LAW_DIR`, `PHARMA_AD_APPROVED_DIR`).
- `src/pharma_ad_compliance/schemas/` — Pydantic models (`ComplianceReport` is mutable; `Violation`, `RewriteVariant`, `PipelineEvent`, and other supporting models are frozen; `RuleId` and `Severity` are `(str, Enum)`).
- `src/pharma_ad_compliance/renderers/` — Export formatters (`txt`, `md`, `html`, `json`) and annotated diff helpers.
- `src/pharma_ad_compliance/rag/law_index.py` — Loads `prompts/fz38_article24.md`.

## Mandatory Verification Commands

Run after code changes before finishing:

```bash
make lint        # .venv/bin/python -m ruff check src/ tests/
make typecheck   # .venv/bin/python -m mypy src/
make test        # .venv/bin/python -m pytest -m "not llm"
```

Other helpful targets:
- `make serve` — run the local FastAPI server with `--reload` on `http://127.0.0.1:8501`.
- `make coverage` — run non-LLM tests with branch coverage report (`htmlcov/`).
- `make docker-up` / `make docker-down` — build and manage the read-only local container.
- `make lock` — regenerate `requirements.lock` from `.venv`.

Workspace skills live under `.agents/skills/` (`karpathy-guidelines`, `pharma-compliance-check`).
