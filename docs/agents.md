# Agents

| Agent / Module | Model | Input | Output | Role |
|---|---|---|---|---|
| `parser_agent` | `FAST_MODEL` (OCR only; free for text/URL) | `Creative` (text / image / url / pdf) | `ParsedCreative` | Normalize input to Russian text. Vision OCR for images, `httpx` + BS4 for URLs (with SSRF guard), PyMuPDF + Vision OCR fallback (< 80 chars/page) for PDFs. |
| `drug_classifier_agent` | `FAST_MODEL` | `ParsedCreative` | `DrugClass` | Classify `RX` / `OTC` / `BAD` / `UNKNOWN` — determines which rules apply (e.g., disclaimer skipped for `BAD`). |
| `rule_checkers/art24_p1_minors` | `DEFAULT_MODEL` | `ParsedCreative`, `DrugClass` | `list[Violation]` | Detects appeals to minors (ст. 24 ч. 1 п. 1). |
| `rule_checkers/art24_p2_specific_cases` | `DEFAULT_MODEL` | same | same | Detects testimonials referencing specific cure cases (ст. 24 ч. 1 п. 2). |
| `rule_checkers/art24_p3_no_side_effects` | `DEFAULT_MODEL` | same | same | Detects guarantees of safety / efficacy / absence of side effects (ст. 24 ч. 1 п. 8). |
| `rule_checkers/art24_p4_doctor_recommendation` | `DEFAULT_MODEL` | same | same | Detects pseudo-doctor or pseudo-pharmacist endorsements (junction of ст. 24 ч. 1 п. 4 & ст. 5; literal registration-studies rule lives in `art24_other`). |
| `rule_checkers/art24_p5_mandatory_disclaimer` | `DEFAULT_MODEL` | same | same | Detects missing or distorted disclaimer (ст. 24 ч. 7). Skipped for `BAD`. |
| `rule_checkers/art24_other` | `DEFAULT_MODEL` | same | same | Catch-all for ст. 24 ч. 1 п. 3, 4, 5, 6, 7, 9, 10 — including registration-studies-as-benefit (п. 4), БАД ↔ ЛС (п. 9), and natural-origin safety (п. 10). |
| `aggregator_agent` | pure Python | `list[Violation]` | `list[Violation]` | Dedupe by `(rule_id, normalized_quote)`, keep higher severity + richer `suggested_fix`, drop redundant `ART24_OTHER` hits, sort by severity. |
| `editor_agent` | `FAST_MODEL` | `ParsedCreative`, `DrugClass`, `list[Violation]` | `list[tuple[str, RewriteFrame]]` | Generate up to 3 frame-tagged compliant rewrites (`mechanism`, `jtbd`, `benefit`) in parallel. Skipped when `include_rewrite=False` or `violations == []`. |
| `recheck_agent` | `FAST_MODEL` | rewrite text, `DrugClass`, original `violations` | `list[Violation]` | Single batched compliance recheck per rewrite variant across all ст. 24 rules (skipped disclaimer for `BAD`). Replaced by all 6 `DEFAULT_MODEL` checkers when `PHARMA_AD_STRICT_RECHECK=1`. |
| `quality_agent` | `FAST_MODEL` | original text, rewrite text, `frame` | `RewriteScore` (best-effort) | Grades one rewrite 0–100 on 5 criteria (`concreteness`, `mechanism`, `jtbd`, `voice_and_structure`, `register`, 0–20 each) using `prompts/rewrite_quality_rubric.md`. |

Defaults: `DEFAULT_MODEL` = `gemini-2.5-pro` (`PHARMA_AD_MODEL`), `FAST_MODEL` = `gemini-2.5-flash` (`PHARMA_AD_FAST_MODEL`). All LLM calls execute via [`agents/_llm.py`](../src/pharma_ad_compliance/agents/_llm.py) with `CapabilitiesConfig(enabled_tools=[], enable_subagents=False)`.

Non-LLM supporting modules invoked alongside agents:
- [`case_law_matcher.py`](../src/pharma_ad_compliance/case_law_matcher.py) — attaches up to 3 `CaseRef` precedents from `case_law/fas_decisions/` and `case_law/approved_reports/` to `CRITICAL` findings using lexical prefix-stem overlap (excludes self-references).
- [`storage.py`](../src/pharma_ad_compliance/storage.py) — atomic persistence of approved reports (`approved-*.json`) and `managed_temp_file` upload cleanup.
- [`renderers/export.py`](../src/pharma_ad_compliance/renderers/export.py) — `build_annotated_segments`, `build_word_diff`, `txt`/`md`/`html` exporters, and `format_telegram_chunks`.

## LLM call counts (text input)

For image/PDF input, add 1 `FAST_MODEL` Vision call per image or OCR'd PDF page (up to `PHARMA_AD_PDF_MAX_OCR_PAGES`, default `15`).

| Mode | Classifier | Checkers | Editor | Recheck | Quality | Total |
|---|---|---|---|---|---|---|
| `--no-rewrite` (or 0 violations) | 1 | 6 | 0 | 0 | 0 | **7** |
| `--variants 1` (`mechanism`) | 1 | 6 | 1 | 1 (6 strict*) | 1 | **10** (15 strict*) |
| `--variants 2` (`mechanism`, `jtbd`) | 1 | 6 | 2 | 2 (12 strict*) | 2 | **13** (23 strict*) |
| `--variants 3` (default) | 1 | 6 | 3 | 3 (18 strict*) | 3 | **16** (31 strict*) |

<sub>*With `PHARMA_AD_STRICT_RECHECK=1`, `_recheck_one_variant` runs all 6 `DEFAULT_MODEL` checkers per variant instead of 1 `FAST_MODEL` `recheck_agent` call.</sub>

## Checker signature

Every rule checker exports:

```python
async def check(
    parsed: ParsedCreative,
    drug_class: DrugClass,
    *,
    user_feedback: list[str] | None = None,
) -> list[Violation]: ...
```

The `user_feedback` keyword threads reviewer comments from earlier iterations into the checkers, `editor_agent`, and `recheck_agent` (each bounded to 5 items × 500 chars and framed as untrusted data, not directives). The pipeline always passes it (`None` when absent) — never add a checker that omits the parameter.

## Adding a new checker

1. **New module** in `src/pharma_ad_compliance/agents/rule_checkers/<rule_name>.py` with `RULE_ID`, `FOCUS`, and `async def check(parsed, drug_class, *, user_feedback=None)`.
2. **Append to `ALL_CHECKERS`** in `src/pharma_ad_compliance/agents/rule_checkers/__init__.py`.
3. **Add the enum value to `RuleId`** in [`src/pharma_ad_compliance/schemas/violation.py`](../src/pharma_ad_compliance/schemas/violation.py) — `_base.check_rule` forces every emitted `Violation.rule_id` to the checker's registered enum value.
4. **Update Russian label/article maps** in [`src/pharma_ad_compliance/renderers/_shared.py`](../src/pharma_ad_compliance/renderers/_shared.py) (`RULE_LABELS`, `RULE_ARTICLE_REFS`) and mirror them in `src/pharma_ad_compliance/web/app.js`.
5. **Add regression cases** in `case_law/regression_dataset/` (at least one positive example and a clean control).

## Partial-results behavior

[`pipeline.py`](../src/pharma_ad_compliance/pipeline.py) runs all six checkers under `asyncio.gather(return_exceptions=True)`. If one checker raises (transient LLM error, malformed JSON, timeout), the error is logged and its module slug is recorded in `ComplianceReport.diagnostics["failed_checkers"]`. The Web UI, CLI, and `renderers/export.py` (including `format_telegram_chunks`) surface this as a partial-results warning.

Variant recheck and quality scoring are also isolated per variant: a failed recheck marks `compliance_passed=False` (logged as warning), and a failed quality score leaves `quality_score=None`.
