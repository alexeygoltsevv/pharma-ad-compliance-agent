# Architecture

## Pipeline

```
                ┌──────────────────────────┐
                │   Creative input         │
                │ Text | Image | URL | PDF │
                └─────────────┬────────────┘
                              │
                              ▼
                ┌──────────────────────────┐
                │ parser_agent             │
                │  text:  passthrough      │
                │  url:   httpx + BS4      │
                │  image: Vision OCR       │  ← FAST_MODEL
                │  pdf:   PyMuPDF (+ OCR)  │
                └─────────────┬────────────┘
                              │  ParsedCreative
                              ▼
                ┌──────────────────────────┐
                │ drug_classifier_agent    │  ← FAST_MODEL
                │  → DrugClass             │
                │    (RX|OTC|BAD|UNKNOWN)  │
                └─────────────┬────────────┘
                              │
        ┌─────────────────────┼─────────────────────────────────────┐
        │ asyncio.gather (6 rule_checkers in parallel, DEFAULT_MODEL)
        │                                                           │
        │  art24_p1_minors          art24_p4_doctor_recommendation  │
        │  art24_p2_specific_cases  art24_p5_mandatory_disclaimer   │
        │  art24_p3_no_side_effects art24_other                     │
        │                                                           │
        │  each returns: list[Violation]                            │
        └─────────────────────┬─────────────────────────────────────┘
                              │
                              ▼
                ┌──────────────────────────┐
                │ aggregator_agent         │  pure Python
                │  dedupe + cross-rule +   │
                │  sort by severity        │
                └─────────────┬────────────┘
                              │
                              ▼
                ┌──────────────────────────┐
                │ case_law_matcher         │  pure Python
                │  attach FAS / approved   │
                │  precedents to CRITICAL  │
                └─────────────┬────────────┘
                              │
                              ▼
                ┌──────────────────────────┐
                │ editor_agent             │  ← FAST_MODEL
                │  up to 3 frames:         │
                │  mechanism|jtbd|benefit  │
                └─────────────┬────────────┘
                              │
             ┌────────────────┴────────────────┐
             ▼                                 ▼
┌───────────────────────────┐   ┌───────────────────────────┐
│ recheck_agent (default)   │   │ quality_agent             │
│  1 batched FAST_MODEL     │   │  5-criterion rubric       │
│  call per variant         │   │  (0–100, FAST_MODEL,      │
│  (STRICT_RECHECK=1 →      │   │   best-effort)            │
│   all 6 DEFAULT checkers) │   │                           │
└─────────────┬─────────────┘   └─────────────┬─────────────┘
              └───────────────┬───────────────┘
                              ▼
                      ComplianceReport
                              │
                              ▼
           ComplianceService → CheckResult
     (annotated_segments, variant_diffs, elapsed_s)
                              │
        ┌─────────────────────┼─────────────────────┐
        ▼                     ▼                     ▼
  FastAPI server.py        Typer cli.py       Telegram adapter
  REST + SSE + web/     check | serve | eval  (format_telegram_chunks)
```

## Why this shape

- **Parallel per-rule checkers** rather than one mega-prompt: each checker has a tight system prompt focused on a single subsection of art. 24, keeping false positives low.
- **Aggregator and precedent matching are pure Python**, not LLMs. Deduplication, severity sorting, and lexical stem-overlap ranking against `case_law/` are deterministic and free.
- **Drug classifier runs upstream of checkers** because `art24_p5_mandatory_disclaimer` is intentionally skipped for `DrugClass.BAD` (supplements are governed by ст. 25 ФЗ-38).
- **Editor only runs when there is something to fix.** Skipped automatically when `include_rewrite=False` or `violations == []`.
- **Batched `recheck_agent` cuts LLM calls nearly in half.** Checking 3 rewrite variants with all 6 checkers cost 18 extra `DEFAULT_MODEL` calls (**31 total**). Running one structured `FAST_MODEL` call per variant reduces the default 3-variant run to **16 calls** (`1 classifier + 6 checkers + 3 editor + 3 recheck + 3 quality`; **7** without rewrite, **10** for 1 variant, **13** for 2 variants). Set `PHARMA_AD_STRICT_RECHECK=1` to opt back into the 6-checker-per-variant recheck (31 calls).
- **Single shared facade (`ComplianceService`).** Web UI, CLI, and a future Telegram bot all call [`service.py`](../src/pharma_ad_compliance/service.py) instead of duplicating orchestration, input normalization, temp-file lifecycle, or export logic.

## LLM transport (`google-antigravity` SDK)

All LLM calls go through [`agents/_llm.py`](../src/pharma_ad_compliance/agents/_llm.py) using the **`google-antigravity` SDK**. Each call builds a locked-down `LocalAgentConfig`:

- `CapabilitiesConfig(enabled_tools=[], enable_subagents=False)` — pure text/image-in, text/JSON-out. Untrusted ad copy, images, PDFs, and fetched URLs can never trigger tools, shell commands, file reads, network requests, or subagents.
- Per-event-loop `asyncio.Semaphore` (`PHARMA_AD_MAX_CONCURRENCY`, default `6`) so all 6 rule checkers run in one wave.
- Per-call timeout (`PHARMA_AD_LLM_TIMEOUT`, default `120` s) and retries (`_MAX_RETRIES = 2`, exponential backoff from `1.5` s with jitter) on transient SDK/network errors only (validation, cancellation, quota exhaustion, and auth errors fail immediately).
- Structured output calls use native `response_schema` with fallback extraction via `_extract_json` (fenced block first, then `json.JSONDecoder.raw_decode`).
- Extended thinking is disabled by default (`PHARMA_AD_THINKING=0` → `ThinkingLevel.MINIMAL`).

Default models:
- `DEFAULT_MODEL` (`PHARMA_AD_MODEL`, default `gemini-2.5-pro`) — rule checkers.
- `FAST_MODEL` (`PHARMA_AD_FAST_MODEL`, default `gemini-2.5-flash`) — drug classifier, Vision OCR, editor rewrites, `recheck_agent`, and `quality_agent`.

Supported authentication modes (no secrets are ever returned by `auth_summary()` or `/api/v1/health`):
1. **Gemini Developer API** (default): `GEMINI_API_KEY`.
2. **Vertex AI Standard Mode (ADC)**: `PHARMA_AD_VERTEX=1` (or `GOOGLE_GENAI_USE_VERTEXAI=1` / `GOOGLE_GENAI_USE_ENTERPRISE=1`) with `GOOGLE_CLOUD_PROJECT` and `GOOGLE_CLOUD_LOCATION`.
3. **Vertex AI Express Mode**: `PHARMA_AD_VERTEX=1` with `GOOGLE_API_KEY` or `GEMINI_API_KEY` (and project/location unset).

## Service, API, and Web UI layers

- **`ComplianceService`** ([`service.py`](../src/pharma_ad_compliance/service.py)):
  - `check_text`, `check_url`, `check_bytes`, `check_preset` → `CheckResult`
  - `approve(report, feedback)` → persists via [`storage.py`](../src/pharma_ad_compliance/storage.py) atomically and clears the `case_law_matcher` cache
  - `list_presets()` → 3 built-in `DemoPreset` items (`otc-noncompliant`, `otc-compliant`, `sample-banner`)
  - `health()` → non-secret `HealthStatus`
- **FastAPI server** ([`server.py`](../src/pharma_ad_compliance/server.py)):
  - `GET /` — serves the zero-build, offline static Web UI (`src/pharma_ad_compliance/web/index.html`, assets mounted at `/assets`).
  - `GET /api/v1/health` — public `HealthStatus`.
  - `GET /api/v1/presets` — built-in presets.
  - `POST /api/v1/check` — multipart/form-data (`mode`, `text`, `url`, `preset_id`, `file`, `include_rewrite`, `variants`, `user_feedback`) → `CheckResult`.
  - `POST /api/v1/check/stream` — same inputs, returns SSE (`progress`, `result`, `error`, plus `: heartbeat` every 15 s).
  - `POST /api/v1/reports/approve` — JSON `{report, feedback}` → `{saved_path, approved_reports_count}`.
  - `POST /api/v1/reports/export` — JSON `{report, feedback?, format}` (`txt|md|html|json`) → downloadable attachment (`X-Content-Type-Options: nosniff`).
  - `_ApiGuardMiddleware` (pure ASGI): validates `Authorization: Bearer <token>` via `secrets.compare_digest` on all `/api/v1/*` routes except `/api/v1/health` when `PHARMA_AD_API_TOKEN` is set, and rejects oversized upload bodies (`MAX_FILE_BYTES + 256 KiB` multipart overhead) *before* Starlette parses form data.
- **Web UI** (`src/pharma_ad_compliance/web/`): vanilla HTML/CSS/ES-module JS with no CDN dependencies and no `innerHTML` on dynamic data. Features live SSE progress stepper, clickable inline highlights, Legal / Brand-manager persona switcher, word-diff toggle, exports, iterative refine drawer, knowledge-base approval, session history, Light/Dark toggle, and optional Bearer token dialog (`sessionStorage`).
- **Telegram readiness**: [`renderers/export.py`](../src/pharma_ad_compliance/renderers/export.py) provides `format_telegram_chunks(report, max_len=4000)` emitting escaped Telegram HTML (`<b>`, `<i>`, `<code>`, `<blockquote>`) without splitting tags or entities. A future bot adapter (`aiogram` / `python-telegram-bot`) can call `ComplianceService` in-process or `POST /api/v1/check` over HTTP.

## Data shapes

- **`ComplianceReport`** ([`schemas/violation.py`](../src/pharma_ad_compliance/schemas/violation.py)):
  - `creative_id`, `source_kind`, `drug_class`, `extracted_text` — provenance.
  - `violations: list[Violation]` — deduped + sorted by severity; `CRITICAL` findings carry `precedents: tuple[CaseRef, ...]`.
  - `rewrite_variants: tuple[RewriteVariant, ...]` — frame-tagged rewrites (`mechanism`, `jtbd`, `benefit`) with `compliance_passed`, `recheck_violations`, and optional `quality_score: RewriteScore`.
  - `rewritten_text: str | None` — legacy alias auto-populated from the best variant (passed recheck first, highest score, earliest frame).
  - `metadata: dict[str, str]` — parser-side `str → str` metadata (`page_count`, `ocr_pages`, `truncated`, …).
  - `diagnostics: dict[str, Any]` — pipeline-level structured metadata separate from `metadata` (currently `failed_checkers: list[str]`).
- **`CheckResult`** ([`service.py`](../src/pharma_ad_compliance/service.py)): wraps `report`, `elapsed_s`, `annotated_segments`, and `variant_diffs`.
- **`PipelineEvent`** ([`schemas/events.py`](../src/pharma_ad_compliance/schemas/events.py)): immutable progress events across stages `parser`, `classifier`, `checkers`, `aggregator`, `precedents`, `editor`, `verify_and_score`, `done`.

## Failure modes (and mitigations)

| Failure | Mitigation |
|---|---|
| Model returns prose around JSON | `_extract_json` tries fenced blocks first, then `json.JSONDecoder.raw_decode` |
| Model returns invalid JSON / schema mismatch | `LLMOutputError` (HTTP `502` in `server.py`, exit code `1` in CLI) |
| Model invents wrong `rule_id` | `_base.check_rule` forces the checker's own `rule_id`; `recheck_agent` coerces unknown IDs to `ART24_OTHER` |
| A single checker raises | `asyncio.gather(return_exceptions=True)` preserves partial results; slug recorded in `diagnostics["failed_checkers"]` |
| Two checkers flag the same span | `aggregator_agent` dedupes by `(rule_id, normalized_quote)`, merges the richer `suggested_fix`, and drops redundant `ART24_OTHER` findings |
| Recheck raises for one variant | Logged as warning; variant defaults to `compliance_passed=False` (empty `recheck_violations`) without aborting the report |
| Quality scorer raises or gets sum wrong | Normalizer clamps subscores to `0..20`, fills missing keys with `0`, recomputes `total`; total failure leaves `quality_score=None` |
| Unsafe URL or oversized upload/PDF | `ParserInputError` before any LLM call (SSRF guard, redirect re-checks, file/page/OCR/megapixel caps); HTTP `400`/`413` in `server.py` |
| Auth / transient SDK failure | Retries transient errors up to `_MAX_RETRIES = 2`; fails fast on auth/quota/validation errors and raises `LLMUnavailableError` (HTTP `502`) |
