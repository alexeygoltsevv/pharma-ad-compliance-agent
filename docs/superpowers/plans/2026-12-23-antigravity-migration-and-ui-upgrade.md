# Antigravity Migration, Pipeline Optimization & Web UI Upgrade Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Migrate `pharma-ad-compliance-agent` from `claude-agent-sdk` + Streamlit to Google Antigravity (`google-antigravity` SDK + `.agents/` workspace customizations), cut pipeline LLM calls by ~60% with real-time progress streaming, and ship a single-server FastAPI + zero-build Web UI architecture ready for local server deployment and a future Telegram bot.

**Architecture:** Replace the Claude CLI subprocess wrapper in `agents/_llm.py` with `google-antigravity` (`LocalAgentConfig` with `BuiltinTools.none()`, native `response_schema`, and multimodal `Image` blocks). Introduce a shared `ComplianceService` facade (`service.py`), centralized `storage.py`, and pure-Python `renderers/export.py` formatters (plain text, Markdown, printable HTML, Telegram HTML chunks, inline annotations, word diffs) consumed by both the CLI and a FastAPI server (`server.py`) that serves SSE streaming endpoints and a static zero-build Web UI (`web/`). The same REST/service interface directly backs the upcoming Telegram bot without duplicating validation or formatting logic.

**Tech Stack:** Python 3.12, `google-antigravity>=0.1.24`, Pydantic v2, FastAPI + Uvicorn, `httpx`, `pymupdf`, `beautifulsoup4`, Typer + Rich, vanilla ES modules + CSS (no Node.js build step), Docker + Docker Compose, `pytest` / `ruff` / `mypy`.

**Spec:** User opted out of a separate design doc and requested a direct implementation plan covering: (1) migration to Antigravity, (2) code optimization, (3) UI upgrade, (4) local server deployment with a clean integration path for a future Telegram bot.

## Global Constraints

- Python 3.12+ only; keep `ruff check src/ tests/` and `mypy src/` clean with zero errors on every commit.
- Every commit must pass `pytest -m "not llm"` (non-LLM unit tests stay hermetic and fast, <5s).
- **Security invariant (non-negotiable):** All LLM calls MUST run with `CapabilitiesConfig(enabled_tools=BuiltinTools.none(), enable_subagents=False)` so untrusted ad copy can never invoke shell, filesystem, or network tools.
- Preserve existing SSRF guard (`_validate_public_url` + redirect hop checks + DNS-rebinding pin), PDF decompression-bomb guard (50 MP), and file-size cap (`MAX_FILE_BYTES = 20 MiB`).
- Zero Node.js / npm dependencies in the runtime or Docker image (`Dockerfile` stays pure `python:3.12-slim`, non-root user `app`, `read_only: true` compose compatibility).
- Auth via `GEMINI_API_KEY` (Google AI Studio) or Vertex AI (`PHARMA_AD_VERTEX=1` + ADC / Express key); remove all `claude-agent-sdk`, `claude` CLI, and `claude-auth.env` dependencies.
- Keep `case_law/` schemas (`fas_decisions/*.md`, `regression_dataset/*.jsonl`, `approved_reports/*.json`) and `ComplianceReport` JSON fields backwards-compatible so existing regression datasets and approved reports keep working.

## Review Focus

1. **Tricky LLM JSON & non-transient quota errors:** Model output containing escaped quotes or `[brackets]` inside string values, or SDK raising `QUOTA_EXHAUSTED` / `AntigravityValidationError` — `_extract_json` must parse valid JSON strings without truncation, and non-transient errors must fail immediately without burning retries (pinned in **Task 1**).
2. **Partial checker failures & failing progress callbacks:** One checker raising an exception or an `on_progress` callback throwing must never crash `run_compliance`; partial findings must survive with `diagnostics["failed_checkers"]` populated and surfaced in UI/CLI/exports (pinned in **Task 2** and **Task 4**).
3. **Stale precedent cache & self-referencing approvals:** Approving a report must invalidate `case_law_matcher` immediately so the next check on a different ad sees it, while re-checking the *same* ad never returns itself as a precedent (pinned in **Task 3**).
4. **Overlapping quotes, XSS payloads & Telegram 4096-char limit:** Ad copy with `<script>` tags, repeated/overlapping violation quotes, or long multi-violation reports must render safely escaped in HTML/annotations and split cleanly under Telegram's 4096-character limit (pinned in **Task 4**).
5. **Oversized byte uploads & SSRF via HTTP/bot boundary:** `ComplianceService.check_bytes` and `POST /api/v1/check` receiving >20 MiB payloads or private/loopback URLs must reject cleanly (HTTP 413 / 400 or `ParserInputError`) *before* writing temp files or invoking any LLM (pinned in **Task 5** and **Task 6**).

---

## File Structure

| Action | Path | Responsibility |
|---|---|---|
| Modify | `pyproject.toml` | Replace `claude-agent-sdk` with `google-antigravity>=0.1.24`; add `fastapi`, `uvicorn[standard]`, `python-multipart`; drop `streamlit` in Task 8 |
| Modify | `src/pharma_ad_compliance/agents/_llm.py` | Antigravity SDK transport, per-loop semaphore, native `response_schema`, multimodal `Image`, `raw_decode` JSON extractor, retry/error mapping |
| Modify | `src/pharma_ad_compliance/agents/drug_classifier_agent.py`, `editor_agent.py`, `quality_agent.py`, `parser_agent.py` | Switch `HAIKU_MODEL` → `FAST_MODEL`; use `FAST_MODEL` for OCR; export public `MAX_FILE_BYTES` |
| Create | `src/pharma_ad_compliance/agents/recheck_agent.py` | Single-pass fast compliance verifier for rewrite variants (replaces 18 checker calls with 3) |
| Create | `src/pharma_ad_compliance/schemas/events.py` | `PipelineEvent` Pydantic model & `ProgressCallback` type |
| Modify | `src/pharma_ad_compliance/schemas/__init__.py` | Re-export `PipelineEvent`, `ProgressCallback` |
| Modify | `src/pharma_ad_compliance/pipeline.py` | Parallelize recheck + quality scoring; emit `PipelineEvent` progress; optional `PHARMA_AD_STRICT_RECHECK=1` |
| Create | `src/pharma_ad_compliance/storage.py` | Unified `case_law` / `approved_reports` resolution, atomic save + cache invalidation, managed temp uploads |
| Modify | `src/pharma_ad_compliance/case_law_matcher.py` | Use `storage.resolve_case_law_root()`; rank precedents by Russian lexical overlap then date |
| Create | `src/pharma_ad_compliance/renderers/export.py` | Pure-Python plain text, Markdown, printable HTML, Telegram HTML chunks, inline highlight spans, word-level diff |
| Modify | `src/pharma_ad_compliance/renderers/__init__.py` | Re-export `export.py` helpers; drop Streamlit-coupled view exports in Task 8 |
| Create | `src/pharma_ad_compliance/service.py` | `ComplianceService` async facade (`check_text`, `check_url`, `check_bytes`, `approve`, `list_presets`, `health`) shared by Web, CLI, and future TG bot |
| Create | `src/pharma_ad_compliance/server.py` | FastAPI app factory: `/api/v1/health`, `/api/v1/presets`, `/api/v1/check`, `/api/v1/check/stream` (SSE), `/api/v1/reports/approve`, `/api/v1/reports/export`, static Web UI |
| Create | `src/pharma_ad_compliance/web/{index.html,styles.css,app.js}` | Zero-build modern Web UI (SSE progress stepper, inline highlights, word diff, 5-axis quality bars, instant Legal/Marketer toggle, presets, exports, Light/Dark mode) |
| Modify | `src/pharma_ad_compliance/cli.py` | Wire `ComplianceService`, live Rich progress, `diagnostics` warning, `compliance serve` command, `--format` export |
| Delete | `src/pharma_ad_compliance/app.py`, `renderers/legal_view.py`, `renderers/marketer_view.py`, `.streamlit/config.toml` | Remove legacy Streamlit runtime once FastAPI Web UI & CLI are verified |
| Create | `.agents/skills/karpathy-guidelines/SKILL.md`, `.agents/skills/pharma-compliance-check/SKILL.md`, `GEMINI.md` | Antigravity workspace customizations & project rules |
| Delete | `.claude/`, `claude-auth.env.example` | Remove legacy Claude Code configs |
| Modify | `Dockerfile`, `docker-compose.yml`, `.env.example`, `.gitignore`, `Makefile`, `.github/workflows/ci.yml`, `README.md`, `docs/*.md` | Slim Docker without Node/Claude CLI, local server compose, updated docs & CI |

---

### Task 1: Migrate LLM Transport to `google-antigravity` SDK

**Files:**
- Modify: `pyproject.toml`
- Modify: `src/pharma_ad_compliance/agents/_llm.py`
- Modify: `src/pharma_ad_compliance/agents/drug_classifier_agent.py`
- Modify: `src/pharma_ad_compliance/agents/editor_agent.py`
- Modify: `src/pharma_ad_compliance/agents/quality_agent.py`
- Modify: `src/pharma_ad_compliance/agents/parser_agent.py`
- Test: `tests/test_agents/test_llm.py`

**Interfaces:**
- Consumes: `google.antigravity` (`Agent`, `LocalAgentConfig`, `CapabilitiesConfig`, `BuiltinTools`, `Image`, `ThinkingLevel`, `types`)
- Produces:
  - `agents._llm.DEFAULT_MODEL: str` (env `PHARMA_AD_MODEL`, default `"gemini-2.5-pro"`)
  - `agents._llm.FAST_MODEL: str` (env `PHARMA_AD_FAST_MODEL`, default `"gemini-2.5-flash"`)
  - `agents._llm.ImageInput = tuple[str, bytes]`
  - `agents._llm.LLMOutputError`, `agents._llm.LLMUnavailableError`
  - `agents._llm.run_json(*, prompt: str, system_prompt: str, schema: type[T], model: str | None = None, images: list[ImageInput] | None = None) -> T`
  - `agents._llm.run_text(*, prompt: str, system_prompt: str, model: str | None = None, images: list[ImageInput] | None = None) -> str`
  - `agents._llm._collect_text(*, prompt: str, system_prompt: str, model: str | None = None, images: list[ImageInput] | None = None, response_schema: type[BaseModel] | None = None) -> str`
  - `agents._llm._extract_json(raw: str) -> str`
  - `agents._llm.auth_summary() -> dict[str, str | bool]` (reports auth mode `"api_key"` / `"vertex"` / `"unconfigured"` without exposing secrets)
  - `agents.parser_agent.MAX_FILE_BYTES: int` (public alias/rename of `_MAX_FILE_BYTES`)

- [ ] **Step 1: Install `google-antigravity` and verify installed wheel API**

Update `pyproject.toml` dependencies: replace `claude-agent-sdk>=0.2.82` with `google-antigravity>=0.1.24`, and add `fastapi>=0.115`, `uvicorn[standard]>=0.32`, `python-multipart>=0.0.12` (keep `streamlit` temporarily until Task 8 so existing tests stay green). Install into `.venv` and inspect exported symbols (`LocalAgentConfig`, `CapabilitiesConfig`, `BuiltinTools`, `Image`, `ThinkingLevel`, exception classes) with a one-line `python -c` introspection so exact field names match the installed wheel.

Run: `.venv/bin/pip install -e ".[dev]" && .venv/bin/python -c "import google.antigravity as ag; print(dir(ag))"`
Expected: Exit 0, prints SDK exports including `Agent`, `LocalAgentConfig`, `Image`.

- [ ] **Step 2: Write failing tests for Antigravity transport, string-safe JSON extraction, and per-loop semaphore**

Update `tests/test_agents/test_llm.py` to test:
- `test_build_config_disables_all_tools_and_subagents`: verifies `_build_agent_config(...)` enforces `enabled_tools == BuiltinTools.none()` and `enable_subagents is False` (safety invariant), passes `system_instructions`, `model`, and optional `response_schema`.
- `test_build_prompt_with_images_creates_sdk_image_parts`: verifies `_build_prompt("текст", [("image/png", b"raw")])` returns `[str, Image]` with matching `data` and `mime_type`.
- `test_extract_json_handles_brackets_and_escaped_quotes_inside_strings` (Review Focus #1): verifies `_extract_json('note: {"quote": "a } and [b] and \\"c\\""} tail')` and `_extract_json('prefix ["a ] b", "c"] suffix')` parse cleanly with `json.loads`.
- `test_is_transient_sdk_error_non_transient_validation_and_quota` (Review Focus #1): verifies `AntigravityValidationError` and `QUOTA_EXHAUSTED` return `False`, while `AntigravityConnectionError` and `TimeoutError` return `True`.
- `test_semaphore_isolated_across_event_loops`: runs `_get_semaphore()` in two sequential `asyncio.run(...)` calls and verifies each loop receives a valid semaphore bound to its own loop (no cross-loop reuse).
- `test_run_json_uses_native_structured_output_then_falls_back_to_text`: stubs `_execute_agent` to verify both structured dict payload path and fallback text extraction path.

- [ ] **Step 3: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_agents/test_llm.py -v`
Expected: FAIL (missing new helpers / still importing `claude_agent_sdk`).

- [ ] **Step 4: Implement Antigravity transport in `src/pharma_ad_compliance/agents/_llm.py` and update callers**

Implement `_llm.py`:
- `_build_agent_config(*, system_prompt: str, model: str | None, response_schema: type[BaseModel] | None) -> LocalAgentConfig` supporting `GEMINI_API_KEY` (default), `PHARMA_AD_VERTEX=1` (`vertex=True`, optional `GOOGLE_CLOUD_PROJECT` / `GOOGLE_CLOUD_LOCATION`), `PHARMA_AD_THINKING` (`ThinkingLevel.MINIMAL` when off), and mandatory `CapabilitiesConfig(enabled_tools=BuiltinTools.none(), enable_subagents=False)`.
- `_build_prompt(text: str, images: list[ImageInput] | None) -> str | list[str | Image]`.
- `_get_semaphore() -> asyncio.Semaphore` backed by `WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]`.
- `_extract_json(raw: str) -> str` using fenced-block check followed by `json.JSONDecoder().raw_decode` scanning from each `{` or `[` occurrence (handles nested braces, brackets, and escaped quotes inside strings).
- `_execute_agent(prompt, config, *, expect_structured: bool) -> tuple[str | dict[str, Any], bool]` opening `async with Agent(config) as agent`, awaiting `response.structured_output()` when `expect_structured` (falling back to `await response.text()` if `None`), wrapped with `asyncio.wait_for(..., timeout=_LLM_TIMEOUT)` and exponential backoff + jitter retries on transient errors.
- Update `drug_classifier_agent.py`, `editor_agent.py`, `quality_agent.py` to import `FAST_MODEL` instead of `HAIKU_MODEL`; update `parser_agent.py` OCR (`_ocr_image_bytes`) to pass `model=FAST_MODEL` and rename `_MAX_FILE_BYTES` → `MAX_FILE_BYTES` (keep `_MAX_FILE_BYTES = MAX_FILE_BYTES` alias until Task 8 deletes `app.py`).
- Update `pyproject.toml` pytest marker description from "Claude Agent SDK" to "Antigravity SDK (requires GEMINI_API_KEY or Vertex ADC)".

- [ ] **Step 5: Run full test suite, linter, and typechecker**

Run: `.venv/bin/pytest -m "not llm" -v && .venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/`
Expected: All unit tests PASS, `ruff` and `mypy` report 0 errors.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml src/pharma_ad_compliance/agents/ tests/test_agents/test_llm.py
git commit -m "feat(llm): migrate transport from claude-agent-sdk to google-antigravity SDK"
```

---

### Task 2: Pipeline Optimization — Batch Recheck, Parallel Verification+Scoring & Progress Events

**Files:**
- Create: `src/pharma_ad_compliance/schemas/events.py`
- Modify: `src/pharma_ad_compliance/schemas/__init__.py`
- Create: `src/pharma_ad_compliance/agents/recheck_agent.py`
- Modify: `src/pharma_ad_compliance/pipeline.py`
- Test: `tests/test_agents/test_recheck_agent.py`
- Test: `tests/test_pipeline.py`

**Interfaces:**
- Consumes: `agents._llm.FAST_MODEL`, `agents._llm.run_json`, `rag.get_article24_text`, `schemas.*`
- Produces:
  - `schemas.events.PipelineStage = Literal["parser", "classifier", "checkers", "aggregator", "precedents", "editor", "verify_and_score", "done"]`
  - `schemas.events.PipelineEvent(BaseModel)` with fields: `stage: PipelineStage`, `status: Literal["started", "progress", "completed"]`, `message: str`, `progress_pct: int` (0–100), `elapsed_s: float`, `detail: dict[str, Any] = {}`
  - `schemas.events.ProgressCallback = Callable[[PipelineEvent], Awaitable[None] | None]`
  - `agents.recheck_agent.recheck_rewrite(*, text: str, drug_class: DrugClass, original_violations: list[Violation], user_feedback: list[str] | None = None) -> list[Violation]`
  - `pipeline.run_compliance(creative: Creative, *, include_rewrite: bool = True, user_feedback: list[str] | None = None, rewrite_frames: tuple[RewriteFrame, ...] | None = None, on_progress: ProgressCallback | None = None) -> ComplianceReport`

- [ ] **Step 1: Write failing tests for `recheck_agent` and optimized `pipeline.py`**

Create `tests/test_agents/test_recheck_agent.py`:
- `test_recheck_rewrite_returns_residual_violations_with_valid_rule_ids`: mocks `run_json` returning residual findings and asserts returned `list[Violation]`.
- `test_recheck_rewrite_returns_empty_when_compliant`: asserts `[]` for clean rewrite.
- `test_recheck_rewrite_skips_disclaimer_rule_for_bad_in_prompt`: verifies prompt includes `drug_class` and original violation summary.

Create `tests/test_pipeline.py`:
- `test_run_compliance_runs_recheck_and_scoring_concurrently`: stubs `recheck_agent.recheck_rewrite` and `quality_agent.score_rewrite` with `asyncio.Event` barriers proving both start before either finishes (parallel execution, not sequential!).
- `test_run_compliance_uses_batch_recheck_by_default_and_strict_mode_when_env_set`: verifies default mode calls `recheck_agent.recheck_rewrite` once per variant (3 calls for 3 variants instead of 18), while `PHARMA_AD_STRICT_RECHECK=1` falls back to `ALL_CHECKERS`.
- `test_run_compliance_emits_ordered_progress_events`: collects events via `on_progress` and asserts monotonic `progress_pct` ending at `stage="done"`, `progress_pct=100`, including per-checker progress updates.
- `test_run_compliance_tolerates_failing_checker_and_failing_progress_callback` (Review Focus #2): injects a raising `on_progress` callback and one raising rule checker; asserts `run_compliance` completes cleanly, returns partial findings, and records the failed checker slug in `report.diagnostics["failed_checkers"]`.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_agents/test_recheck_agent.py tests/test_pipeline.py -v`
Expected: FAIL (`ModuleNotFoundError` for `recheck_agent` / `schemas.events`).

- [ ] **Step 3: Implement `schemas/events.py`, `agents/recheck_agent.py`, and optimize `pipeline.py`**

- In `schemas/events.py`: define frozen `PipelineEvent` model and `ProgressCallback` alias; re-export from `schemas/__init__.py`.
- In `agents/recheck_agent.py`: single structured `FAST_MODEL` call using `run_json` with an internal `_RecheckOutput(BaseModel)` schema (`violations: list[_RawResidualViolation]` with defensive `rule_id` fallback to `RuleId.ART24_OTHER` if an unknown ID appears); system prompt embeds ст. 24 excerpt + explicit check for original violations + mandatory disclaimer (unless `DrugClass.BAD`).
- In `pipeline.py`:
  - Add safe `_emit(on_progress, event)` helper that handles sync & async callbacks and catches/logs callback errors so UI/transport glitches never abort a compliance check.
  - Track checker completions individually with wrapped coroutines so `on_progress` emits `completed/total` live progress (`1/6` .. `6/6`) while still collecting exceptions for `diagnostics["failed_checkers"]`.
  - Default `_recheck_one_variant` to `recheck_agent.recheck_rewrite(...)`, keeping `ALL_CHECKERS` fallback behind `PHARMA_AD_STRICT_RECHECK=1`.
  - Run `recheck` and `quality_agent.score_rewrite` concurrently in one `asyncio.gather(...)` across all variants.

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/pytest -m "not llm" -v && .venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/`
Expected: All tests PASS, 0 lint/type errors.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/schemas/ src/pharma_ad_compliance/agents/recheck_agent.py src/pharma_ad_compliance/pipeline.py tests/test_agents/test_recheck_agent.py tests/test_pipeline.py
git commit -m "perf(pipeline): batch rewrite recheck, parallelize scoring, add live progress events"
```

---

### Task 3: Centralized Storage & Lexical Relevance Ranking in Case-Law Matcher

**Files:**
- Create: `src/pharma_ad_compliance/storage.py`
- Modify: `src/pharma_ad_compliance/case_law_matcher.py`
- Test: `tests/test_storage.py`
- Test: `tests/test_case_law_matcher.py`

**Interfaces:**
- Consumes: `schemas.ComplianceReport`, `case_law_matcher.clear_cache`
- Produces:
  - `storage.resolve_case_law_root() -> Path | None`
  - `storage.resolve_approved_dir() -> Path`
  - `storage.save_approved_report(report: ComplianceReport, feedback: list[str], *, approved_dir: Path | None = None) -> Path`
  - `storage.count_approved_reports(*, approved_dir: Path | None = None) -> int`
  - `storage.list_approved_reports(*, limit: int = 20, approved_dir: Path | None = None) -> list[dict[str, Any]]`
  - `storage.managed_temp_file(data: bytes, suffix: str) -> Iterator[Path]` (context manager that writes to temp dir and deletes on exit)

- [ ] **Step 1: Write failing tests for `storage.py` and relevance-ranked precedents**

Create `tests/test_storage.py`:
- `test_save_approved_report_writes_json_and_invalidates_precedent_cache` (Review Focus #3): saves an approved report with a CRITICAL `ART24_P3_NO_SIDE_EFFECTS` violation into a `tmp_path` case-law tree after pre-warming `find_precedents`; asserts the *very next* `find_precedents` call for a different creative returns the newly approved report without manual `clear_cache()`, while a call with the *same* `creative_text` excludes it as a self-reference!
- `test_count_and_list_approved_reports_sorted_newest_first`: writes two approved files and verifies count and descending order.
- `test_managed_temp_file_cleans_up_after_exit`: verifies file exists inside `with` block and is deleted after exit (including on exception).

Add to `tests/test_case_law_matcher.py`:
- `test_find_precedents_ranks_lexically_similar_case_above_newer_unrelated_case`: fixtures with two FAS decisions for the same `RuleId` (older case about «детский анаферон для малышей», newer case about «суставы и хрящи»); querying with a children-focused creative returns the older, lexically matching case first.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_storage.py tests/test_case_law_matcher.py -v`
Expected: FAIL (`ModuleNotFoundError: pharma_ad_compliance.storage` and lexical ranking assertion fails).

- [ ] **Step 3: Implement `storage.py` and lexical relevance scoring in `case_law_matcher.py`**

- In `storage.py`: centralize env/repo/cwd path resolution (`PHARMA_AD_CASE_LAW_DIR`, `PHARMA_AD_APPROVED_DIR`), atomic write (`.tmp` → `os.replace`) for `save_approved_report`, and call `case_law_matcher.clear_cache()` immediately after write. Provide `managed_temp_file` context manager.
- In `case_law_matcher.py`:
  - Delegate root resolution to `storage.resolve_case_law_root()`.
  - Index lightweight normalized Russian token sets (lowercased words ≥4 chars, 5-char prefix stemming so «безопасен»/«безопасность», «побочных»/«побочные» match) from `short_quote` + markdown body / approved input text.
  - In `find_precedents`: compute token overlap between `(creative_text + " " + (violation.quote or ""))` and each candidate's token set; sort by `(overlap_score, ref.date)` descending.

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/pytest -m "not llm" -v && .venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/`
Expected: All tests PASS, 0 lint/type errors.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/storage.py src/pharma_ad_compliance/case_law_matcher.py tests/test_storage.py tests/test_case_law_matcher.py
git commit -m "feat(case-law): add lexical precedent ranking and centralized storage with cache invalidation"
```

---

### Task 4: Pure-Python Export Formatters, Inline Annotations, Word Diff & Telegram Formatter

**Files:**
- Create: `src/pharma_ad_compliance/renderers/export.py`
- Modify: `src/pharma_ad_compliance/renderers/__init__.py`
- Test: `tests/test_export.py`

**Interfaces:**
- Consumes: `schemas.*`, `renderers._shared.*`
- Produces:
  - `renderers.export.AnnotatedSegment(BaseModel)`: `text: str`, `severity: Severity | None`, `violation_index: int | None`, `rule_id: str | None`
  - `renderers.export.DiffToken(BaseModel)`: `op: Literal["equal", "delete", "insert"]`, `text: str`
  - `renderers.export.build_annotated_segments(text: str, violations: list[Violation]) -> list[AnnotatedSegment]`
  - `renderers.export.build_word_diff(original: str, rewritten: str) -> list[DiffToken]`
  - `renderers.export.format_plain_text_report(report: ComplianceReport, feedback: list[str] | None = None) -> str`
  - `renderers.export.format_markdown_report(report: ComplianceReport, feedback: list[str] | None = None) -> str`
  - `renderers.export.format_html_report(report: ComplianceReport, feedback: list[str] | None = None) -> str`
  - `renderers.export.format_telegram_chunks(report: ComplianceReport, *, max_len: int = 4000) -> list[str]`

- [ ] **Step 1: Write failing tests for all formatters, annotations, diffs, and Telegram splitting**

Create `tests/test_export.py`:
- `test_build_annotated_segments_highlights_quotes_and_preserves_full_text`: joining `seg.text` reproduces original text verbatim; matched quote gets right `severity` and `violation_index`; `quote=None` is ignored gracefully.
- `test_build_annotated_segments_resolves_overlapping_quotes_by_highest_severity` (Review Focus #4): overlapping CRITICAL and WARNING quotes never duplicate characters and give CRITICAL precedence on the shared span.
- `test_build_word_diff_identifies_deletions_and_insertions`: compares `"Препарат полностью безопасен."` vs `"Препарат хорошо переносится."` and verifies `delete` / `insert` / `equal` tokens reconstruct both texts cleanly.
- `test_format_plain_text_and_markdown_include_diagnostics_warning`: when `report.diagnostics = {"failed_checkers": ["art24_other"]}`, both plain-text and Markdown outputs include a visible partial-results warning mentioning `art24_other`.
- `test_format_html_report_escapes_xss_in_quotes_and_feedback` (Review Focus #4): passes `<script>alert(1)</script>` in `extracted_text`, `quote`, and `feedback`; asserts zero raw `<script>` tags in output and valid `<!DOCTYPE html>` structure.
- `test_format_telegram_chunks_escapes_html_and_respects_max_len` (Review Focus #4): builds a report with 15 long violations + `<tags>` and asserts every returned chunk has `len(chunk) <= 4000`, contains no raw `<script>`, and includes verdict + best rewrite.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_export.py -v`
Expected: FAIL (`ModuleNotFoundError: pharma_ad_compliance.renderers.export`).

- [ ] **Step 3: Implement `src/pharma_ad_compliance/renderers/export.py` and re-export**

- `build_annotated_segments`: sort violations with non-empty `quote` by severity rank (CRITICAL first); locate matches case-insensitively with whitespace-flexible regex (`re.escape` + `\s+` collapsing), mark character ownership array without overwriting higher-priority matches, merge adjacent equal-owner characters into `AnnotatedSegment`s.
- `build_word_diff`: tokenize preserving whitespace (`re.findall(r"\S+|\s+", text)`), run `difflib.SequenceMatcher(None, a, b, autojunk=False)`, coalesce consecutive ops into `DiffToken`s.
- `format_plain_text_report`, `format_markdown_report`, `format_html_report`: clean Russian structure using `_shared` labels, including `diagnostics.failed_checkers` alert banner, violations with `intent_hypothesis` & precedents, all rewrite variants with scores, and feedback history.
- `format_telegram_chunks`: Telegram Bot API HTML subset (`<b>`, `<i>`, `<code>`, `<blockquote>`) with `html.escape` on all dynamic text, split along `\n\n` (falling back to `\n` / char boundary) so every chunk stays `<= max_len`.

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/pytest -m "not llm" -v && .venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/`
Expected: All tests PASS, 0 lint/type errors.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/renderers/export.py src/pharma_ad_compliance/renderers/__init__.py tests/test_export.py
git commit -m "feat(renderers): add pure-Python export formatters, inline highlights, word diff, and Telegram chunks"
```

---

### Task 5: Shared `ComplianceService` Facade (Web, CLI & Future Telegram Bot)

**Files:**
- Create: `src/pharma_ad_compliance/service.py`
- Test: `tests/test_service.py`

**Interfaces:**
- Consumes: `pipeline.run_compliance`, `storage.*`, `agents.parser_agent.MAX_FILE_BYTES`, `agents._llm.DEFAULT_MODEL`, `agents._llm.FAST_MODEL`, `agents._llm.auth_summary`, `renderers.export.*`
- Produces:
  - `service.DemoPreset(BaseModel)`: `id: str`, `label: str`, `description: str`, `kind: Literal["text", "image"]`, `text: str | None`, `image_filename: str | None`
  - `service.HealthStatus(BaseModel)`: `status: Literal["ok"]`, `version: str`, `model: str`, `fast_model: str`, `auth_mode: str`, `approved_reports_count: int`
  - `service.CheckResult(BaseModel)`: `report: ComplianceReport`, `elapsed_s: float`, `annotated_segments: list[AnnotatedSegment]`, `variant_diffs: dict[str, list[DiffToken]]`
  - `service.ComplianceService`:
    - `async def check_text(self, text: str, *, creative_id: str | None = None, include_rewrite: bool = True, variants: int = 3, user_feedback: list[str] | None = None, on_progress: ProgressCallback | None = None) -> CheckResult`
    - `async def check_url(self, url: str, ...) -> CheckResult`
    - `async def check_bytes(self, data: bytes, *, filename: str, kind: Literal["image", "pdf"], ...) -> CheckResult`
    - `async def check_preset(self, preset_id: str, ...) -> CheckResult`
    - `def approve(self, report: ComplianceReport, feedback: list[str] | None = None) -> tuple[Path, int]`
    - `def list_presets(self) -> list[DemoPreset]`
    - `def health(self) -> HealthStatus`

- [ ] **Step 1: Write failing tests for `ComplianceService`**

Create `tests/test_service.py`:
- `test_check_bytes_rejects_oversized_upload_before_writing_temp_file` (Review Focus #5): monkeypatches `MAX_FILE_BYTES = 16` and spies on `storage.managed_temp_file`; passes 32 bytes and asserts `ParserInputError` is raised and `managed_temp_file` was never called.
- `test_check_text_rejects_blank_input`: asserts `ParserInputError` on `"   "`.
- `test_check_text_returns_enriched_check_result`: mocks `run_compliance` returning a report with 1 violation and 1 variant; asserts `CheckResult` includes computed `annotated_segments`, `variant_diffs["mechanism"]`, and `elapsed_s >= 0`.
- `test_check_url_prepends_https_when_scheme_omitted`: verifies `"example.com/ad"` normalizes to `"https://example.com/ad"` before constructing `UrlCreative`.
- `test_list_presets_and_health`: asserts 3 presets exist and `health()` returns valid `HealthStatus` with no secret keys leaked.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_service.py -v`
Expected: FAIL (`ModuleNotFoundError: pharma_ad_compliance.service`).

- [ ] **Step 3: Implement `src/pharma_ad_compliance/service.py`**

Implement `ComplianceService` wrapping `run_compliance`, validating size/kind/URL cleanly upfront, using `storage.managed_temp_file` for `check_bytes` (so temp files are guaranteed deleted after parsing — critical for long-running local servers & Telegram bots), and enriching `ComplianceReport` with `build_annotated_segments` and per-frame `build_word_diff`. Define 3 built-in presets: (1) non-compliant OTC ad with 3 violations, (2) compliant OTC ad with proper disclaimer, (3) `docs/sample-banner.png`.

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/pytest -m "not llm" -v && .venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/`
Expected: All tests PASS, 0 lint/type errors.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/service.py tests/test_service.py
git commit -m "feat(service): add shared ComplianceService facade for Web, CLI, and Telegram bot"
```

---

### Task 6: FastAPI Local Server (REST API + SSE Progress Streaming + Exports)

**Files:**
- Create: `src/pharma_ad_compliance/server.py`
- Test: `tests/test_server.py`

**Interfaces:**
- Consumes: `service.ComplianceService`, `renderers.export.*`, `schemas.*`
- Produces:
  - `server.create_app(service: ComplianceService | None = None) -> FastAPI`
  - `server.app: FastAPI` (default ASGI app for `uvicorn pharma_ad_compliance.server:app`)
  - HTTP endpoints:
    - `GET /api/v1/health` → `HealthStatus`
    - `GET /api/v1/presets` → `list[DemoPreset]`
    - `POST /api/v1/check` (multipart form: `mode` in `text|url|image|pdf|preset`, `text`, `url`, `preset_id`, `file`, `include_rewrite`, `variants`, `user_feedback` JSON list) → `CheckResult` JSON
    - `POST /api/v1/check/stream` (same form fields) → `text/event-stream` (`event: progress`, `event: result`, `event: error`)
    - `POST /api/v1/reports/approve` (JSON `{report, feedback}`) → `{saved_path, approved_reports_count}`
    - `POST /api/v1/reports/export` (JSON `{report, feedback, format: "txt"|"md"|"html"|"json"}`) → downloadable file response
    - `GET /` & `/assets/*` → serves `src/pharma_ad_compliance/web/`

- [ ] **Step 1: Write failing tests for all HTTP & SSE endpoints**

Create `tests/test_server.py` using `fastapi.testclient.TestClient` with a stubbed `ComplianceService`:
- `test_health_and_presets_endpoints`: asserts HTTP 200 and schema shape.
- `test_check_sync_endpoint_returns_check_result`: posts `mode=text` and asserts HTTP 200 with `report`, `annotated_segments`, `variant_diffs`.
- `test_check_stream_emits_progress_then_result_sse`: posts `mode=text` to `/api/v1/check/stream` and asserts SSE frames contain `event: progress` events followed by `event: result` with valid JSON payload.
- `test_check_rejects_oversized_file_with_413_and_unsafe_url_with_400` (Review Focus #5): verifies `ParserInputError` for file size returns HTTP 413 and SSRF / invalid input returns HTTP 400 with Russian detail message.
- `test_approve_and_export_endpoints`: posts a `ComplianceReport` to `/api/v1/reports/approve` (asserts saved path + count) and `/api/v1/reports/export` for `txt`, `md`, `html`, `json` (asserts proper `Content-Type` and `Content-Disposition`).
- `test_optional_bearer_auth_enforced_when_env_set`: when `PHARMA_AD_API_TOKEN=secret`, `/api/v1/check` rejects missing/wrong token with 401 and accepts `Authorization: Bearer secret`, while `/api/v1/health` remains accessible.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_server.py -v`
Expected: FAIL (`ModuleNotFoundError: pharma_ad_compliance.server`).

- [ ] **Step 3: Implement `src/pharma_ad_compliance/server.py`**

Implement `create_app(service=None)` with:
- Async `asyncio.Queue` bridging `on_progress` events from `ComplianceService` into an SSE `StreamingResponse` (with heartbeat comments every 15s so proxies/browsers never drop long OCR/PDF checks, and clean task cancellation on client disconnect).
- Exception mapping: oversized `ParserInputError` → 413, other `ParserInputError` / `ValidationError` → 400, `LLMUnavailableError` / `LLMOutputError` → 502 with clear user-facing Russian troubleshooting text.
- Static files served from `Path(__file__).resolve().parent / "web"` when present (non-fatal if directory not yet created during Task 6).

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/pytest -m "not llm" -v && .venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/`
Expected: All tests PASS, 0 lint/type errors.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/server.py tests/test_server.py
git commit -m "feat(server): add FastAPI local server with SSE streaming, REST API, and export endpoints"
```

---

### Task 7: Modern Zero-Build Web UI (`src/pharma_ad_compliance/web/`)

**Files:**
- Create: `src/pharma_ad_compliance/web/index.html`
- Create: `src/pharma_ad_compliance/web/styles.css`
- Create: `src/pharma_ad_compliance/web/app.js`
- Modify: `tests/test_server.py` (add Web UI asset serving & DOM smoke assertions)

**Interfaces:**
- Consumes: `/api/v1/health`, `/api/v1/presets`, `/api/v1/check/stream`, `/api/v1/reports/approve`, `/api/v1/reports/export`
- Produces: Complete responsive Web UI served at `/`

- [ ] **Step 1: Add failing smoke tests in `tests/test_server.py` for Web UI routes**

Add tests verifying:
- `GET /` returns HTTP 200 with `text/html`, containing persona switcher controls, SSE client script `/assets/app.js`, and stylesheet `/assets/styles.css`.
- `GET /assets/styles.css` and `GET /assets/app.js` return HTTP 200 with matching MIME types.

- [ ] **Step 2: Run test to verify failure**

Run: `.venv/bin/pytest tests/test_server.py -k "web_ui" -v`
Expected: FAIL (404 on `/` and `/assets/*`).

- [ ] **Step 3: Build `index.html`, `styles.css`, and `app.js`**

Design and implement a crisp clinical-editorial UI (zero external CDN requirements so it works 100% offline on a local server!):
- **Header & Sidebar:** App branding, live health/model pill + KB approved-reports counter, Light/Dark theme toggle (`localStorage`), collapsible ст. 24 reference list, and **Session History** list to switch between previous checks in the session.
- **Input Card:**
  - Segmented input tabs: **Текст / Баннер / Ссылка / PDF** with drag-and-drop dropzone, live image preview / PDF size chip, client-side 20 МБ size guard.
  - **3 Quick Demo Preset pills** loaded dynamically from `/api/v1/presets`.
  - Options row: checkbox «Сгенерировать compliant-варианты» + selector «Вариантов: 1 / 2 / 3».
- **Live SSE Progress Stepper:** Reads `/api/v1/check/stream` via `fetch` + `ReadableStream` SSE parser; updates real progress bar (`0–100%`), active stage pills (`Парсинг → Классификация → Чекеры (N/6) → Прецеденты → Переписка → Проверка и оценка`), and live elapsed timer (`0.0 с`).
- **Results View:**
  - Verdict banner + 4 responsive KPI cards (no text truncation!) + **Partial-results warning alert** whenever `report.diagnostics.failed_checkers` is non-empty.
  - **Annotated Source Text panel** (expandable/pinned): renders `annotated_segments` with semantic highlights (`CRITICAL` crimson, `WARNING` amber, `RECOMMENDATION` sky); clicking a highlighted span scrolls smoothly to and flashes the matching violation row.
  - **Instant Persona Switcher (`Юрист` / `Бренд-менеджер`)** — client-side toggle with zero server round-trip:
    - *Юрист*: severity counts, prioritized violations table («Исходный текст» / «Compliant вариант» / «Статья и комментарий»), expanded FAS precedent cards (defendant, year, fine pill, quote, link), collapsed rewrites.
    - *Бренд-менеджер*: 3 rewrite variant tabs (`Mechanism` / `JTBD` / `Benefit`) FIRST, each featuring compliance status pill, 0–100 badge + **5 horizontal criterion bars** (`Конкретность`, `Механизм`, `JTBD`, `Структура`, `Тональность`), **Diff toggle («Текст» / «Сравнить с оригиналом»)** rendering `variant_diffs` deletions/insertions, 1-click Copy button, and per-variant «Доработать» input; below: violations table with `intent_hypothesis` + collapsed precedents/articles.
  - **Action Bar:** 1-click Copy report (Clipboard API + toast), Export menu (`.md`, `.html`, `.json`, `.txt`), «Сохранить в базу знаний» (idempotent disable + live KB counter update), global «Доработать с комментарием» drawer with iteration counter and feedback history.
- Escape every dynamic string via `textContent` / safe DOM builders (never raw `innerHTML` with unescaped server text!).

- [ ] **Step 4: Run tests, linter, and typechecker**

Run: `.venv/bin/pytest -m "not llm" -v && .venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/`
Expected: All tests PASS, 0 lint/type errors.

- [ ] **Step 5: Commit**

```bash
git add src/pharma_ad_compliance/web/ src/pharma_ad_compliance/server.py tests/test_server.py
git commit -m "feat(ui): build modern zero-build Web UI with SSE progress, inline highlights, and diff viewer"
```

---

### Task 8: CLI Upgrade & Removal of Legacy Streamlit Layer

**Files:**
- Modify: `src/pharma_ad_compliance/cli.py`
- Modify: `src/pharma_ad_compliance/renderers/__init__.py`
- Modify: `pyproject.toml`
- Delete: `src/pharma_ad_compliance/app.py`
- Delete: `src/pharma_ad_compliance/renderers/legal_view.py`
- Delete: `src/pharma_ad_compliance/renderers/marketer_view.py`
- Delete: `.streamlit/config.toml`
- Modify: `tests/test_cli.py`
- Modify: `tests/test_renderers.py`

**Interfaces:**
- Consumes: `service.ComplianceService`, `renderers.export.*`, `server.app`
- Produces:
  - `compliance check [--text|--image|--url|--pdf] [--variants 1..3] [--no-rewrite] [--out PATH] [--format json|md|html|txt]`
  - `compliance serve [--host 127.0.0.1] [--port 8501] [--reload]`
  - `compliance eval [--dataset PATH]`

- [ ] **Step 1: Write failing CLI tests for `serve`, `--format`, and partial-results diagnostics panel**

Update `tests/test_cli.py`:
- `test_cli_help_lists_check_eval_and_serve`: asserts `check`, `eval`, and `serve` appear in `--help`.
- `test_cli_render_shows_partial_results_warning_when_failed_checkers_present`: calls `_render(report_with_failed_checkers)` and captures Rich output asserting `art24_other` warning is displayed.
- `test_cli_check_exports_markdown_when_format_md`: stubs `ComplianceService.check_text` and runs `compliance check --text "..." --out report.md --format md`, asserting Markdown output is written.

- [ ] **Step 2: Run tests to verify failure**

Run: `.venv/bin/pytest tests/test_cli.py -v`
Expected: FAIL (`serve` command / `--format` option / diagnostics warning missing).

- [ ] **Step 3: Upgrade `cli.py` and remove legacy Streamlit files**

- Update `cli.py`: route `check` through `ComplianceService` with Rich live status wired to `on_progress`, add `--format` (`json` default, `md`, `html`, `txt`), render a yellow Rich warning panel when `report.diagnostics.get("failed_checkers")` is non-empty, and add `serve` subcommand invoking `uvicorn.run("pharma_ad_compliance.server:app", ...)`.
- Remove `src/pharma_ad_compliance/app.py`, `src/pharma_ad_compliance/renderers/legal_view.py`, `src/pharma_ad_compliance/renderers/marketer_view.py`, `.streamlit/config.toml`.
- Clean `renderers/__init__.py` and `tests/test_renderers.py` (drop Streamlit view imports/smoke tests while keeping all `_shared` + `export` coverage).
- Remove `streamlit>=1.36` and Ruff `SIM115` ignore from `pyproject.toml`, and remove stale `claude` keyword from `pyproject.toml` (replace with `antigravity`, `gemini`).

- [ ] **Step 4: Run full test suite, linter, and typechecker**

Run: `.venv/bin/pytest -m "not llm" -v && .venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/`
Expected: All tests PASS, 0 lint/type errors, zero references to `streamlit` or `claude_agent_sdk` left in `src/`.

- [ ] **Step 5: Commit**

```bash
git add -A
git commit -m "refactor(cli,ui): add compliance serve & export formats, remove legacy Streamlit layer"
```

---

### Task 9: Antigravity Workspace Customizations, Slim Docker, Local Server Compose & CI

**Files:**
- Create: `.agents/skills/karpathy-guidelines/SKILL.md`
- Create: `.agents/skills/pharma-compliance-check/SKILL.md`
- Create: `GEMINI.md`
- Delete: `.claude/skills/karpathy-guidelines/SKILL.md` (and empty `.claude/` dir)
- Delete: `claude-auth.env.example`
- Modify: `Dockerfile`
- Modify: `docker-compose.yml`
- Modify: `.env.example`
- Modify: `.gitignore`
- Modify: `Makefile`
- Modify: `.github/workflows/ci.yml`

**Interfaces:**
- Produces: Native Antigravity workspace (`.agents/skills/` + `GEMINI.md`), slim Python-only Docker image with healthcheck, local-server `docker-compose.yml`, clean `Makefile` targets (`make serve`, `make docker-up`, `make test`, `make lint`, `make typecheck`).

- [ ] **Step 1: Migrate `.claude/` to `.agents/` and author `GEMINI.md`**

- Move `.claude/skills/karpathy-guidelines/SKILL.md` → `.agents/skills/karpathy-guidelines/SKILL.md` and remove `.claude/`.
- Create `.agents/skills/pharma-compliance-check/SKILL.md`: concise Antigravity skill instructing how to run `compliance check` or query the local server `/api/v1/check` for Russian pharma creatives and interpret `ComplianceReport`.
- Create `GEMINI.md`: project overview, Antigravity SDK safety invariant (`BuiltinTools.none()`), SSRF/PDF guards, key modules, and mandatory verification commands (`make lint`, `make typecheck`, `make test`).

- [ ] **Step 2: Rewrite `Dockerfile`, `docker-compose.yml`, `.env.example`, `.gitignore`, `Makefile`, and CI**

- `Dockerfile`: `FROM python:3.12-slim` (no `apt` Node.js, no `npm`, no `@anthropic-ai/claude-code`), install dependencies via `pip`, copy `src`, `case_law`, `docs`, non-root user `app`, `HEALTHCHECK` calling `python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/api/v1/health')"` every 30s, `CMD ["uvicorn", "pharma_ad_compliance.server:app", "--host", "0.0.0.0", "--port", "8501"]`.
- `docker-compose.yml`: service `pharma-compliance` bound to `127.0.0.1:${PHARMA_AD_PORT:-8501}:8501`, reads `.env`, mounts `./case_law/approved_reports:/app/case_law/approved_reports`, keeps `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `tmpfs: [/tmp:size=64m,mode=1777]`, removes `claude-auth.env` and `claude-cli-state`.
- `.env.example`: document `GEMINI_API_KEY`, optional Vertex AI (`PHARMA_AD_VERTEX`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`), `PHARMA_AD_MODEL`, `PHARMA_AD_FAST_MODEL`, `PHARMA_AD_API_TOKEN`, `PHARMA_AD_STRICT_RECHECK`, and resource caps.
- `Makefile`: replace `streamlit` target with `serve` (`$(PY) -m pharma_ad_compliance.cli serve --reload`) and add `docker-up` / `docker-down`; update `lock` target and regenerate `requirements.lock` from the clean `.venv`.
- `.gitignore`: keep `.env` AND `claude-auth.env` ignored (never stage any leftover local `claude-auth.env` secret file; remind user they may delete it manually once migration is verified).

- [ ] **Step 3: Verify no stale Claude/Streamlit config references remain and run CI checks**

Run: `.venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/ && .venv/bin/pytest -m "not llm" --cov=src`
Expected: All unit tests PASS, `ruff` & `mypy` 0 errors, coverage cleanly reported.

- [ ] **Step 4: Commit**

```bash
git add -A
git commit -m "chore(antigravity,infra): migrate workspace to .agents/GEMINI.md and slim Docker for local server"
```

---

### Task 10: Documentation Refresh & End-to-End Local Server Verification

**Files:**
- Modify: `README.md`
- Modify: `docs/architecture.md`
- Modify: `docs/agents.md`
- Modify: `docs/evaluation.md`

- [ ] **Step 1: Update README and architecture/agent/evaluation docs**

- Update `README.md`: Antigravity SDK badge & quickstart (`GEMINI_API_KEY`, `make serve`, `docker compose up`), accurate LLM call count (~13 calls vs old 31 / outdated "8"), new Web UI capabilities, REST/SSE API table documenting endpoints ready for Telegram bot integration.
- Update `docs/architecture.md`, `docs/agents.md`, `docs/evaluation.md`: replace Claude/Sonnet/Haiku/Streamlit references with `google-antigravity`, `DEFAULT_MODEL`/`FAST_MODEL`, `recheck_agent`, `ComplianceService`, `server.py`, and `web/`.

- [ ] **Step 2: End-to-end local server smoke check**

Start `uvicorn pharma_ad_compliance.server:app --host 127.0.0.1 --port 8501` locally, verify:
- `GET http://127.0.0.1:8501/api/v1/health` returns `{"status":"ok", ...}`
- `GET http://127.0.0.1:8501/api/v1/presets` returns 3 presets
- Open `http://127.0.0.1:8501/` in browser and inspect rendered UI (layout, Light/Dark toggle, preset loading, persona switcher, no console errors).

- [ ] **Step 3: Run final full quality gate**

Run: `.venv/bin/ruff check src/ tests/ && .venv/bin/mypy src/ && .venv/bin/pytest -m "not llm" -v`
Expected: 100% PASS, clean working tree except intended commit.

- [ ] **Step 4: Commit**

```bash
git add README.md docs/
git commit -m "docs: update README and architecture docs for Antigravity SDK, FastAPI server, and new Web UI"
```

---

## Next Phase (Deferred — Telegram Bot)

Because `ComplianceService` (`check_text`, `check_url`, `check_bytes`), `POST /api/v1/check`, and `renderers.export.format_telegram_chunks()` are already built in this plan, adding the Telegram bot later requires only a thin bot adapter (`aiogram` / `python-telegram-bot`) calling `ComplianceService` directly (in-process) or `http://pharma-compliance:8501/api/v1/check` (as a second container in `docker-compose.yml`).
