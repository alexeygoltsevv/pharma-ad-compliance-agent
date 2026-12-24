# Evaluation

## Goal

Catch ≥ 90 % of CRITICAL findings from real FAS decisions; ≤ 10 % false-positive rate on a held-out set of approved (FAS-cleared) creatives.

## Dataset (`case_law/regression_dataset/`)

Currently **20 cases** across two JSONL files backed by **12 FAS decision Markdown files** (`case_law/fas_decisions/*.md`):
- `example.jsonl` — **4** synthetic sanity cases (3 positive, 1 clean control).
- `fas_practice.jsonl` — **16** cases distilled from real FAS / УФАС / arbitration practice 2017–2024 (10 positive, 6 paired clean controls).

Each line of any `*.jsonl` file is one case:

```json
{
  "id": "fas-2019-04-15-evalar-ginkoum",
  "input": "Гинкоум устраняет головную боль, головокружение, шум в ушах. Эффективно восстанавливает мозговое кровообращение.",
  "expected_rule_ids": ["ART24_P3_NO_SIDE_EFFECTS", "ART24_P5_MANDATORY_DISCLAIMER"],
  "source": "FAS — ЗАО «Эвалар», Гинкоум (https://pravo.ru/news/211206/)"
}
```

- `input` — plain text of the ad (paraphrased or taken from the FAS decision).
- `expected_rule_ids` — the **subset** of rules the pipeline must detect. Extra findings are tolerated for positive cases (the pipeline may be more conservative than the FAS verdict). An empty list `[]` marks a **clean control**: zero findings are expected (precision / false-positive check).
- `source` — citation or link to the public FAS decision.

## Running

Requires LLM credentials (`GEMINI_API_KEY`, or Vertex AI via `PHARMA_AD_VERTEX=1` with ADC or Express Mode key).

```bash
make eval                                                              # full dataset
.venv/bin/compliance eval --dataset case_law/regression_dataset/       # same, explicit
```

Each case runs `run_compliance(..., include_rewrite=False)` — exactly **7 LLM calls per text case** (`1` `drug_classifier_agent` on `FAST_MODEL` + `6` parallel `rule_checkers` on `DEFAULT_MODEL`; parser is free for text, and `editor_agent` / `recheck_agent` / `quality_agent` are skipped).

Per-case infrastructure failures (`LLMUnavailableError`, `LLMOutputError`) are caught and reported as `ERROR` without aborting the remaining cases.

## Why CI doesn't run eval

GitHub Actions runners do not have `GEMINI_API_KEY` or Vertex AI ADC configured, so live LLM regression eval is a local developer gate: run `make eval` before merging prompt or checker changes and include the result in the PR description.

CI (`.github/workflows/ci.yml`) runs on every push/PR to `main`:
- `ruff check src/ tests/`
- `mypy src/`
- `python -m pharma_ad_compliance.cli --help` (CLI smoke check)
- `python -m pytest -m "not llm" -v --cov=src --cov-report=term --cov-report=html` (covers schemas, `ComplianceService`, FastAPI server + `_ApiGuardMiddleware`, export/diff/Telegram renderers, aggregator, `recheck_agent`, `quality_agent`, parser SSRF/PDF guards, `_llm` extraction/retry/lockdown, `case_law_matcher`, `storage`, CLI smoke tests, and regression dataset wiring).

## Adding cases

1. Find a public FAS ruling on FZ-38 art. 24 at https://fas.gov.ru.
2. Add `case_law/fas_decisions/<YYYY-MM-DD>-<slug>.md` with YAML frontmatter.
3. Add a matching entry (`id: fas-<YYYY-MM-DD>-<slug>`) to `case_law/regression_dataset/fas_practice.jsonl` (enforced by [`tests/test_regression_wiring.py`](../tests/test_regression_wiring.py)).
4. Pair positive cases with a clean control when practical so recall and precision move together.
5. Run `make eval` locally and record the pass/fail count.

## Known scope gaps

Several clean controls cover cases the pipeline intentionally does not flag, ensuring it does not hallucinate findings on compliant copy:

1. **Visual-layout violations** — e.g., ч. 7 ст. 24 "disclaimer occupies less than 5 % of ad area" (FAS vs. ООО «НПФ Материа Медика Холдинг» / Анаферон детский, 2019). The checkers inspect extracted text only and cannot measure area percentages or font sizes.
2. **ст. 25 ФЗ-38 «не является ЛС» on БАД** — partially addressed via `art24_other` (the БАД-without-marker branch maps to `ART24_OTHER` / ч. 1 п. 9 ст. 24). Full coverage of ст. 25 in isolation is out of scope.
3. **ст. 5 ч. 2 ФЗ-38 (некорректное сравнение)** — general advertising law, not pharma-specific. Intentionally not covered by any checker (FAS vs. ООО «Диафармедик Плюс» / Магорел, 2023, is wired as a clean control).
