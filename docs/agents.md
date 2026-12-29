# Agents

See [`corporate-rf-design.md`](corporate-rf-design.md) for overall corporate RF architecture and regulatory scope.

| Agent / Module | Model | Input | Output | Role |
|---|---|---|---|---|
| `parser_agent` | OCR via `ocr_engine` (free for text/URL/DOCX) | `Creative` (text / image / url / pdf / docx / pptx) | `ParsedCreative` | Normalize input to Russian text + optional `ocr_boxes` / `image_size`. SSRF guard for URLs, zip-bomb guard for DOCX/PPTX, PyMuPDF + OCR fallback (< 80 chars/page) for PDFs. |
| `ocr_engine` | `local_ocr` (`RapidOCR`) / `vlm` (`PHARMA_AD_VISION_MODEL`) / `hybrid` | raw image bytes | `OcrResult` | Extract reading-order text and pixel bounding boxes (telemetry disabled). |
| `drug_classifier_agent` | `FAST_MODEL` | `ParsedCreative` | `DrugClass` | Classify `RX` / `OTC` / `BAD` / `UNKNOWN`. Skipped when `ProductContext.drug_class != UNKNOWN`. |
| `rule_checkers/art24_p1_minors` | `DEFAULT_MODEL` | `ParsedCreative`, `DrugClass` | `list[Violation]` | Appeals to minors (ст. 24 ч. 1 п. 1). |
| `rule_checkers/art24_p2_specific_cases` | `DEFAULT_MODEL` | same | same | Specific cure testimonials (ст. 24 ч. 1 п. 2). |
| `rule_checkers/art24_p3_no_side_effects` | `DEFAULT_MODEL` | same | same | Guarantees of safety / efficacy / no side effects (ст. 24 ч. 1 п. 8). |
| `rule_checkers/art24_p4_doctor_recommendation` | `DEFAULT_MODEL` | same | same | Pseudo-doctor / pseudo-pharmacist endorsements (ст. 24 ч. 1 п. 4 & ст. 5). |
| `rule_checkers/art24_p5_mandatory_disclaimer` | `DEFAULT_MODEL` | same | same | Missing or distorted disclaimer (ст. 24 ч. 7). Skipped for `BAD`. |
| `rule_checkers/art24_other` | `DEFAULT_MODEL` | same | same | Catch-all for ст. 24 ч. 1 п. 3, 4, 5, 6, 7, 9, 10. |
| `rule_checkers/art5_comparisons` | `DEFAULT_MODEL` | same | same | Unsubstantiated comparisons & superlatives (ст. 5 ч. 2 п. 1, ч. 3 п. 1). |
| `rule_checkers/art25_supplements` | deterministic + `DEFAULT_MODEL` | same | same | БАД-specific rules (ст. 25 ФЗ-38; active only for `BAD`). Mandatory «не является лекарственным средством» checked deterministically. |
| `rule_checkers/art18_1_erir` | deterministic + `DEFAULT_MODEL` | same | same | Internet ad labeling, advertiser info, and `erid` token (ст. 18.1 ФЗ-38; LLM pass on digital sources). |
| `rule_checkers/ohlp_matcher` | deterministic + `DEFAULT_MODEL` | `ParsedCreative`, `DrugClass`, `ProductContext` | `list[Violation]` | Deterministic brand stopwords (`BRAND_STOPWORD`) + semantic check against ОХЛП/ИМП sections in `<reference_context>` (`OHLP_MISMATCH`). |
| `rule_checkers/banner_geometry` | pure Python (PIL + OCR bbox) | `ParsedCreative`, `DrugClass`, optional `image_bytes` | `(BannerGeometryMetrics, list[Violation])` | Disclaimer area share (≥ 5% for drugs, ≥ 10% for БАД) and WCAG contrast ratio (≥ 3.0) emitting `ART24_DISCLAIMER_AREA`. |
| `aggregator_agent` | pure Python | `list[Violation]` | `list[Violation]` | Dedupe by `(rule_id, normalized_quote)`, keep higher severity + richer `suggested_fix`, drop redundant `ART24_OTHER`, sort by severity. |
| `editor_agent` | `FAST_MODEL` | `ParsedCreative`, `DrugClass`, `list[Violation]` | `list[tuple[str, RewriteFrame]]` | Generate up to 3 frame-tagged compliant rewrites (`mechanism`, `jtbd`, `benefit`). Skipped when `include_rewrite=False` or `violations == []`. |
| `recheck_agent` | `FAST_MODEL` | rewrite text, `DrugClass`, original `violations` | `list[Violation]` | Single batched compliance recheck per variant across rules (skipped disclaimer for `BAD`). Replaced by all 9 `ALL_CHECKERS` when `PHARMA_AD_STRICT_RECHECK=1`. |
| `quality_agent` | `FAST_MODEL` | original text, rewrite text, `frame` | `RewriteScore` (best-effort) | Grades one rewrite 0–100 across 5 criteria (`concreteness`, `mechanism`, `jtbd`, `voice_and_structure`, `register`, 0–20 each) using `prompts/rewrite_quality_rubric.md`. |

Defaults: `DEFAULT_MODEL` = `Qwen/Qwen2.5-72B-Instruct` (`PHARMA_AD_MODEL`), `FAST_MODEL` = `Qwen/Qwen2.5-14B-Instruct` (`PHARMA_AD_FAST_MODEL`). All LLM calls go through [`agents/_llm.py`](../src/pharma_ad_compliance/agents/_llm.py) with zero tool definitions (`tools`, `tool_choice`, `functions` are never sent).

Non-LLM supporting modules invoked alongside agents:
- [`rag/retriever.py`](../src/pharma_ad_compliance/rag/retriever.py) — tenant-isolated hybrid RAG (`pgvector` + Russian FTS + RRF) injecting ОХЛП sections, FAS precedents, and approved org examples as `rag_context`.
- [`case_law_matcher.py`](../src/pharma_ad_compliance/case_law_matcher.py) — attaches up to 3 `CaseRef` precedents from `case_law/fas_decisions/` and `case_law/approved_reports/` to `CRITICAL` findings using lexical overlap.
- [`storage.py`](../src/pharma_ad_compliance/storage.py) — atomic persistence of approved reports (`local` mode) and `managed_temp_file` upload cleanup.
- [`renderers/export.py`](../src/pharma_ad_compliance/renderers/export.py) & [`renderers/passport.py`](../src/pharma_ad_compliance/renderers/passport.py) — `txt`/`md`/`html`/`json` exporters, highlights, word diffs, and Cyrillic-safe HTML/PDF «Паспорт пре-чека».

## LLM call counts (upper bound, text input)

Without `ProductContext` (some checkers skip deterministically based on `DrugClass` and source kind, e.g. `art25_supplements` for non-`BAD` and `art24_p5_mandatory_disclaimer` for `BAD`). Add +1 when `ohlp_matcher` runs; subtract 1 when `ProductContext.drug_class` is preset; for images/OCR-PDF add 1 call per image/page only under `vlm` or `hybrid` OCR backends.

| Mode | Classifier | `ALL_CHECKERS` (max) | Editor | Recheck | Quality | Total (max) |
|---|---|---|---|---|---|---|
| `--no-rewrite` (or 0 violations) | 1 | 9 | 0 | 0 | 0 | **10** |
| `--variants 1` (`mechanism`) | 1 | 9 | 1 | 1 (9 strict*) | 1 | **13** (21 strict*) |
| `--variants 2` (`mechanism`, `jtbd`) | 1 | 9 | 2 | 2 (18 strict*) | 2 | **16** (32 strict*) |
| `--variants 3` (default) | 1 | 9 | 3 | 3 (27 strict*) | 3 | **19** (43 strict*) |

<sub>*With `PHARMA_AD_STRICT_RECHECK=1`, `_recheck_one_variant` runs all 9 `ALL_CHECKERS` per variant instead of 1 `FAST_MODEL` `recheck_agent` call.</sub>

## Checker signature

Every rule checker registered in `ALL_CHECKERS` exports:

```python
async def check(
    parsed: ParsedCreative,
    drug_class: DrugClass,
    *,
    user_feedback: list[str] | None = None,
    rag_context: str | None = None,
) -> list[Violation]: ...
```

`user_feedback` threads bounded reviewer comments (5 items × 500 chars) and `rag_context` injects tenant-scoped ОХЛП/FAS/approved context inside isolated data blocks.

## Adding a new checker

1. Create `src/pharma_ad_compliance/agents/rule_checkers/<rule_name>.py` exporting `RULE_ID`, `FOCUS`, and `async def check(parsed, drug_class, *, user_feedback=None, rag_context=None)`.
2. Append it to `ALL_CHECKERS` in `src/pharma_ad_compliance/agents/rule_checkers/__init__.py`.
3. Add the enum member to `RuleId` in [`src/pharma_ad_compliance/schemas/violation.py`](../src/pharma_ad_compliance/schemas/violation.py).
4. Update Russian label/article maps in [`src/pharma_ad_compliance/renderers/_shared.py`](../src/pharma_ad_compliance/renderers/_shared.py) (`RULE_LABELS`, `RULE_ARTICLE_REFS`) and mirror them in `src/pharma_ad_compliance/web/app.js` (verified by `tests/test_server.py`).
5. Add positive and clean-control cases in `case_law/regression_dataset/`.

## Partial-results behavior

[`pipeline.py`](../src/pharma_ad_compliance/pipeline.py) runs all checkers under `asyncio.gather(return_exceptions=True)`. If a checker raises, its slug is recorded in `ComplianceReport.diagnostics["failed_checkers"]`, and unreadable banner contrast sets `diagnostics["banner_contrast_unavailable"] = True`. The Web UI, CLI, exports, and Pre-check Passport surface these warnings explicitly.
