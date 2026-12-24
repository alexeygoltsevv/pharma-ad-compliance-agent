# Evaluation

See [`corporate-rf-design.md`](corporate-rf-design.md) for the corporate RF release roadmap (including Release 2 Shadow-Mode Calibration over 30–50 historical MLR cases).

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

Requires a reachable RF or on-prem OpenAI-compatible LLM endpoint (`PHARMA_AD_LLM_BASE_URL` and optional `PHARMA_AD_LLM_API_KEY`, plus `PHARMA_AD_MODEL` / `PHARMA_AD_FAST_MODEL`).

```bash
make eval                                                              # full dataset
.venv/bin/compliance eval --dataset case_law/regression_dataset/       # same, explicit
```

Each case runs `run_compliance(..., include_rewrite=False)` — up to **10 LLM calls per text case** (`1` `drug_classifier_agent` on `FAST_MODEL` + up to `9` `ALL_CHECKERS` on `DEFAULT_MODEL`; parser is free for text, and `editor_agent` / `recheck_agent` / `quality_agent` are skipped).

Per-case infrastructure failures (`LLMUnavailableError`, `LLMOutputError`) are caught and reported as `ERROR` without aborting the remaining cases.

## Why CI doesn't run eval

GitHub Actions runners do not have access to an RF/on-prem LLM endpoint, so live LLM regression eval is a local/on-prem developer gate: run `make eval` before merging prompt or checker changes and record the result in the PR description.

CI (`.github/workflows/ci.yml`) runs on every push/PR to `main`:
- `ruff check src/ tests/` (and locally `make lint` also includes `alembic/`)
- `mypy src/`
- `python -m pharma_ad_compliance.cli --help` (CLI smoke check)
- `python -m pytest -m "not llm" -v` (covers schemas, `ComplianceService`, FastAPI server + RBAC + `_ApiGuardMiddleware`, export/diff/Passport HTML+PDF renderers, `auth`, `db/repositories`, `rag` hybrid retriever + ОХЛП parser + `seed_fas_decisions`, `ocr_engine`, `banner_geometry`, `ohlp_matcher`, `art5`/`art25`/`art18_1` checkers, aggregator, `recheck_agent`, `quality_agent`, parser SSRF/zip/PDF/DOCX/PPTX/batch guards, `_llm` client, `case_law_matcher`, `storage`, CLI `check`/`serve`/`init-admin`/`seed-fas` tests, and regression dataset wiring).

## Adding cases

1. Find a public FAS ruling on FZ-38 at https://fas.gov.ru.
2. Add `case_law/fas_decisions/<YYYY-MM-DD>-<slug>.md` with YAML frontmatter.
3. Add a matching entry (`id: fas-<YYYY-MM-DD>-<slug>`) to `case_law/regression_dataset/fas_practice.jsonl` (enforced by [`tests/test_regression_wiring.py`](../tests/test_regression_wiring.py)).
4. Pair positive cases with a clean control when practical so recall and precision move together.
5. Run `make eval` locally and record the pass/fail count.

## Known scope notes

- **Visual-layout violations (now covered for images):** `banner_geometry.py` checks disclaimer area percentage (≥ 5% for drugs, ≥ 10% for БАД) and WCAG contrast ratio (≥ 3.0) using OCR pixel bounding boxes. Plain-text cases cannot measure layout geometry.
- **ст. 25 ФЗ-38 («не является ЛС» on БАД):** covered by `art25_supplements.py` (active when `DrugClass.BAD`).
- **ст. 5 ФЗ-38 (сравнения / превосходная степень):** covered by `art5_comparisons.py`.
- **ст. 18.1 ФЗ-38 (маркировка интернет-рекламы / `erid`):** covered by `art18_1_erir.py`.
- Note: some existing historical clean controls in `fas_practice.jsonl` were written before Release 1 added `art5_comparisons`, `art25_supplements`, `art18_1_erir`, and `banner_geometry`; review expected rule sets during the Release 2 calibration run against your target RF/on-prem LLM.
