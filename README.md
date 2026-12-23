<div align="center">

# 💊 pharma-ad-compliance-agent

### Мульти-агентная проверка рекламы лекарств на соответствие ст. 24 ФЗ-38 — за секунды, а не за дни

**📝 Текст · 🖼 Баннер · 🔗 Ссылка · 📄 PDF → ⚖️ отчёт о нарушениях + ✍️ до 3 compliant-вариантов**

[![CI](https://github.com/alexeygoltsevv/pharma-ad-compliance-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/alexeygoltsevv/pharma-ad-compliance-agent/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
![mypy: checked](https://img.shields.io/badge/mypy-checked-2A6DB2)
![Google Antigravity SDK](https://img.shields.io/badge/Google_Antigravity_SDK-powered-4285F4?logo=google&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-REST_%2B_SSE-009688?logo=fastapi&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-3DA639.svg)

<img src="docs/demo.gif" alt="Демо: загрузка баннера → OCR → отчёт о соответствии" width="880">

<sub>Загрузка баннера → Vision-OCR → отчёт по ст. 24 ФЗ-38. Архивная запись предыдущей версии интерфейса; актуальный Web UI работает поверх FastAPI без CDN и сборки.</sub>

</div>

На вход — **текст, баннер (изображение), ссылка на лендинг или PDF** (статья /
макет лендинга / email-рассылка). На выходе — структурированный отчёт о нарушениях
**ФЗ-38 «О рекламе», ст. 24**, похожие дела ФАС и до 3 переписанных compliant-вариантов
(`mechanism`, `jtbd`, `benefit`) с перепроверкой и оценкой качества 0–100.

> **Статус:** рабочий пайплайн по всем типам ввода (текст / URL / изображение / PDF),
> построенный на **`google-antigravity` SDK**, с общим фасадом `ComplianceService`,
> локальным сервером **FastAPI (REST + SSE)**, автономным Web UI (`src/pharma_ad_compliance/web/`),
> CLI (`compliance check|serve|eval`) и готовым форматированием для Telegram-бота.

## 🎯 Зачем

Рекламу ЛС в России контролирует ФАС по ст. 24 ФЗ-38. Любой новый креатив —
даже небольшой баннер или письмо в рассылке — нужно согласовывать с медицинскими
советниками и юристами, и это согласование обычно занимает 2–3 дня, а иногда и до
недели.

Этот агент воспроизводит самые частые проверки за секунды и подсвечивает
критичные нарушения ещё до отправки на согласование. Менеджеры, медицинские
советники, медиабайеры и дизайнеры могут проверить креатив сами — это сокращает
цикл согласования в 3–4 раза.

## 🏗 Архитектура

```
Creative (текст | изображение | url | pdf)
    │
    ▼
parser_agent ───► drug_classifier (Rx / OTC / БАД / UNKNOWN)   ← FAST_MODEL
    │
    ├──► art24_p1_minors                ┐
    ├──► art24_p2_specific_cases        │ 6 чекеров параллельно
    ├──► art24_p3_no_side_effects       │ (asyncio.gather, DEFAULT_MODEL)
    ├──► art24_p4_doctor_recommendation │
    ├──► art24_p5_mandatory_disclaimer  │
    └──► art24_other                    ┘
    │
    ▼
aggregator (чистый Python: дедуп + кросс-правило + приоритет)
    │
    ▼
case_law_matcher (чистый Python: похожие дела ФАС + утверждённые отчёты)
    │
    ▼
editor_agent (до 3 рамок: mechanism / jtbd / benefit)          ← FAST_MODEL
    │
    ├──► recheck_agent (1 батч-вызов на вариант;               ← FAST_MODEL
    │      PHARMA_AD_STRICT_RECHECK=1 → все 6 чекеров)
    └──► quality_agent (рубрика 5 критериев, 0–100)            ← FAST_MODEL
    │
    ▼
ComplianceService → CheckResult → FastAPI (REST + SSE + Web UI) / CLI / Telegram
```

- **Парсер** (`parser_agent`): текст — напрямую; URL — `httpx` + BeautifulSoup с SSRF-защитой;
  изображение / PDF — Vision OCR на `FAST_MODEL` (текстовый слой PDF через PyMuPDF,
  при < 80 символов/страницу подключается параллельный OCR в порядке страниц).
- **Чекеры** (`agents/rule_checkers/`) — по одному модулю на подпункт ст. 24,
  регистрируются в `ALL_CHECKERS` и запускаются одной параллельной волной.
- **Аггрегатор** и **подбор прецедентов** — чистый Python без LLM-вызовов:
  дедуп по `(rule_id, цитата)`, кросс-правило против дублей `ART24_OTHER`, а также
  ранжирование прецедентов из `case_law/` для находок уровня `CRITICAL`.
- **Переписка, перепроверка и оценка** — до 3 framing-вариантов (`mechanism`, `jtbd`,
  `benefit`) генерируются, проверяются (`recheck_agent`) и оцениваются по 5 критериям
  (`quality_agent`: `concreteness`, `mechanism`, `jtbd`, `voice_and_structure`, `register`).
- **Модели по умолчанию**:
  - `PHARMA_AD_MODEL=gemini-2.5-pro` (`DEFAULT_MODEL`) — 6 чекеров ст. 24;
  - `PHARMA_AD_FAST_MODEL=gemini-2.5-flash` (`FAST_MODEL`) — классификатор, Vision OCR,
    редактор, батч-recheck и оценка качества.
  - Extended thinking отключён по умолчанию (`PHARMA_AD_THINKING=0` → `ThinkingLevel.MINIMAL`).

Все LLM-вызовы проходят через **[Google Antigravity SDK](https://pypi.org/project/google-antigravity/)**
в модуле `src/pharma_ad_compliance/agents/_llm.py`. Поддерживаются 3 режима аутентификации
(см. [`.env.example`](.env.example)):
1. **Gemini Developer API** (по умолчанию) — задайте `GEMINI_API_KEY`.
2. **Vertex AI Standard Mode (ADC)** — `PHARMA_AD_VERTEX=1`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`.
3. **Vertex AI Express Mode** — `PHARMA_AD_VERTEX=1` и `GOOGLE_API_KEY` (или `GEMINI_API_KEY`) без project/location.

Подробнее об устройстве — в [docs/architecture.md](docs/architecture.md) и [docs/agents.md](docs/agents.md).

## 🚀 Быстрый старт

### Локальный запуск

```bash
cp .env.example .env    # укажите GEMINI_API_KEY (или параметры Vertex AI)
make install            # создаёт .venv и ставит зависимости (.[dev])
# или воспроизводимая установка:
# make install-locked   # из requirements.lock

make serve              # FastAPI + Web UI на http://127.0.0.1:8501 (с --reload)
make demo               # прогон демо-креатива через CLI
```

### Docker Compose

Контейнер запускается в режиме `read_only: true`, без лишних Linux capabilities
(`cap_drop: [ALL]`, `no-new-privileges:true`), с привязкой к `127.0.0.1:${PHARMA_AD_PORT:-8501}`
и монтированием `./case_law/approved_reports` для сохранения утверждённых отчётов:

```bash
cp .env.example .env    # заполните GEMINI_API_KEY
make docker-up          # эквивалент: docker compose up --build -d
# открыть http://127.0.0.1:8501
make docker-down        # остановить контейнер
```

### CLI

```bash
compliance check --text "Этот препарат полностью безопасен и не имеет побочных эффектов."
compliance check --image docs/sample-banner.png        # пример баннера из репозитория
compliance check --url https://example.com/landing
compliance check --pdf creative.pdf

# Управление вариантами и форматом вывода
compliance check --text "..." --no-rewrite             # только проверка (7 LLM-вызовов)
compliance check --text "..." --variants 1             # только mechanism-вариант
compliance check --text "..." --format md --out report.md
# Доступные форматы --format: json (по умолчанию), md, html, txt

compliance serve --host 127.0.0.1 --port 8501 --reload # локальный сервер + Web UI
compliance eval --dataset case_law/regression_dataset/ # регрессионный прогон
```

### Основные команды Makefile

| Команда | Назначение |
|---|---|
| `make install` / `make install-locked` | Создать `.venv` и установить зависимости (`pyproject.toml` или `requirements.lock`) |
| `make lock` | Обновить `requirements.lock` из текущего `.venv` |
| `make serve` | Запустить локальный FastAPI-сервер и Web UI с `--reload` |
| `make demo` / `make demo-static` | Прогнать пример через CLI / вывести сохранённый `demo_output/sample_report.json` |
| `make lint` / `make typecheck` | Запустить `ruff check src/ tests/` и `mypy src/` |
| `make test` / `make coverage` | Запустить `pytest -m "not llm"` (и отчёт branch coverage в `htmlcov/`) |
| `make eval` | Запустить регрессионный прогон по `case_law/regression_dataset/` (требуются ключи LLM) |
| `make audit` | Проверить `requirements.lock` через `pip-audit --strict` |
| `make docker-up` / `make docker-down` | Собрать и запустить / остановить локальный Docker-контейнер |

## 🖥 Web UI

Локальный сервер (`make serve`) раздаёт автономный интерфейс без CDN и сборочных шагов
(`src/pharma_ad_compliance/web/`):

- **4 режима ввода + быстрый старт**: текст (с `Ctrl/Cmd+Enter`), загрузка баннера (PNG/JPG/WEBP/GIF),
  URL лендинга и PDF-макета + 3 встроенных пресета (`otc-noncompliant`, `otc-compliant`, `sample-banner`).
- **Live SSE-прогресс**: пошаговый индикатор стадий (`parser → classifier → checkers → precedents → editor → verify_and_score`),
  счётчик чекеров `0/6`, процент, таймер и кнопка остановки.
- **Интерактивная подсветка нарушений**: кликабельные фрагменты исходного текста с переходом к
  соответствующей строке отчёта и возможностью закрепления панели при прокрутке.
- **Две роли просмотра** без повторного запроса: **«Юрист»** (таблица нарушений, ссылки на ст. 24,
  прецеденты ФАС) и **«Бренд-менеджер»** (замысел бренда, до 3 compliant-вариантов, оценка качества
  по 5 критериям и переключатель word diff «было / стало»).
- **Экспорт и цикл обратной связи**: копирование отчёта, скачивание в `.md`, `.html`, `.json`, `.txt`,
  «Доработать с комментарием» (многоитерационное уточнение), «Сохранить в базу знаний», история сессии,
  светлая/тёмная тема и опциональное окно ввода `PHARMA_AD_API_TOKEN` (`sessionStorage`).

## 🔌 REST / SSE API и готовность к Telegram-боту

FastAPI-сервер (`src/pharma_ad_compliance/server.py`) предоставляет версионированный API:

| Метод и путь | Авторизация | Вход | Ответ |
|---|---|---|---|
| `GET /` | публичный | — | Автономный Web UI (`web/index.html`, статика на `/assets/*`) |
| `GET /api/v1/health` | публичный | — | `HealthStatus`: `status`, `version`, `model`, `fast_model`, `auth_mode`, `approved_reports_count` (без секретов) |
| `GET /api/v1/presets` | Bearer* | — | Список `DemoPreset` (3 встроенных пресета) |
| `POST /api/v1/check` | Bearer* | `multipart/form-data`: `mode` (`text\|url\|image\|pdf\|preset`), `text`, `url`, `preset_id`, `file`, `include_rewrite=true`, `variants=3`, `user_feedback` (JSON-массив строк) | `CheckResult`: `report`, `elapsed_s`, `annotated_segments`, `variant_diffs` |
| `POST /api/v1/check/stream` | Bearer* | те же поля `multipart/form-data` | SSE-поток `text/event-stream`: события `progress` (`PipelineEvent`), `result` (`CheckResult`), `error` (`{status_code, detail}`), heartbeat каждые 15 с |
| `POST /api/v1/reports/approve` | Bearer* | JSON `{report, feedback}` | `{saved_path, approved_reports_count}` (атомарная запись + сброс кэша прецедентов) |
| `POST /api/v1/reports/export` | Bearer* | JSON `{report, feedback?, format}` (`txt\|md\|html\|json`) | Файл-вложение с `Content-Disposition: attachment` и `X-Content-Type-Options: nosniff` |

<sub>*Если задана переменная окружения `PHARMA_AD_API_TOKEN`, middleware `_ApiGuardMiddleware` проверяет заголовок `Authorization: Bearer <token>` в constant-time (`secrets.compare_digest`) на всех `/api/v1/*`, кроме публичного `/api/v1/health`.</sub>

**Готовность к Telegram-боту:** вся логика уже вынесена из UI в переиспользуемые модули:
- `ComplianceService` (`src/pharma_ad_compliance/service.py`) — `check_text`, `check_url`, `check_bytes`, `check_preset`, `approve`, `list_presets`, `health`;
- `POST /api/v1/check` — для вызова из отдельного контейнера (например, `http://pharma-compliance:8501/api/v1/check`);
- `format_telegram_chunks(report, max_len=4000)` (`src/pharma_ad_compliance/renderers/export.py`) — безопасный HTML-рендерер (подмножество `<b>`, `<i>`, `<code>`, `<blockquote>` с экранированием и разбивкой без разрыва тегов).

Для подключения бота достаточно тонкого адаптера (`aiogram` / `python-telegram-bot`) без переписывания пайплайна.

## ⚡ Количество LLM-вызовов и тюнинг

Вместо прежней схемы (6 чекеров на каждый вариант переписки — **31 вызов** для 3 вариантов)
повторная проверка переведена на **батч-вызов `recheck_agent`** (1 вызов `FAST_MODEL` на вариант).
Точный расчёт для текстового креатива (если найдены нарушения; для изображений/PDF добавляется 1 Vision-вызов на картинку / OCR-страницу):

| Режим | Классификатор (`FAST`) | Чекеры (`DEFAULT`) | Редактор (`FAST`) | Recheck (`FAST`*) | Оценка (`FAST`) | Итого вызовов |
|---|---|---|---|---|---|---|
| `--no-rewrite` (или нарушений нет) | 1 | 6 | 0 | 0 | 0 | **7** |
| `--variants 1` (`mechanism`) | 1 | 6 | 1 | 1 (или 6*) | 1 | **10** (15*) |
| `--variants 2` (`mechanism`, `jtbd`) | 1 | 6 | 2 | 2 (или 12*) | 2 | **13** (23*) |
| `--variants 3` (по умолчанию) | 1 | 6 | 3 | 3 (или 18*) | 3 | **16** (31*) |

<sub>*При `PHARMA_AD_STRICT_RECHECK=1` для каждого варианта запускаются все 6 чекеров на `DEFAULT_MODEL` (старый строгий режим — 31 вызов на 3 варианта).</sub>

Основные переменные окружения (полный список — в [`.env.example`](.env.example)):
- **Auth**: `GEMINI_API_KEY`, `PHARMA_AD_VERTEX`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`, `GOOGLE_API_KEY`.
- **Модели и выполнение**: `PHARMA_AD_MODEL` (`gemini-2.5-pro`), `PHARMA_AD_FAST_MODEL` (`gemini-2.5-flash`), `PHARMA_AD_MAX_CONCURRENCY` (`6`), `PHARMA_AD_THINKING` (`0`), `PHARMA_AD_LLM_TIMEOUT` (`120`), `PHARMA_AD_TIMING` (`0`), `PHARMA_AD_STRICT_RECHECK` (`0`).
- **API и хранилища**: `PHARMA_AD_API_TOKEN`, `PHARMA_AD_PORT` (`8501`), `PHARMA_AD_CASE_LAW_DIR`, `PHARMA_AD_APPROVED_DIR`.
- **Лимиты ресурсов**: `PHARMA_AD_MAX_FILE_BYTES` (20 MiB), `PHARMA_AD_PDF_MAX_PAGES` (`30`), `PHARMA_AD_PDF_MAX_OCR_PAGES` (`15`), `PHARMA_AD_URL_MAX_BYTES` (5 MiB), `PHARMA_AD_URL_TEXT_LIMIT` (`8000`).

## 🛡 Безопасность

Пользовательский ввод считается недоверенным:

- **Изоляция агентов (`enabled_tools=[]`, `enable_subagents=False`)** — каждый вызов Antigravity SDK
  собирается в `agents/_llm.py` с `CapabilitiesConfig(enabled_tools=[], enable_subagents=False)`:
  чистый text/image-in → text/JSON-out без доступа к инструментам, ФС, shell или субагентам.
- **SSRF-защита** — `--url` и `mode=url` принимают только http(s), резолвящиеся в публичные IP;
  приватные, loopback, link-local и reserved адреса отклоняются, каждый редирект (до 5)
  перепроверяется (`PHARMA_AD_ALLOW_PRIVATE_URLS=1` — только для локальной разработки).
- **Лимиты ресурсов и PDF decompression-bomb guard** — ограничены размер загрузок (включая pre-parse
  проверку тела запроса в `_ApiGuardMiddleware`), число страниц PDF, число OCR-страниц,
  мегапиксели растеризации (50 МП), размер ответа и текста с URL.
- **Защита от prompt injection** — во всех системных промптах текст креатива и комментарии
  пользователя трактуются строго как *данные, а не инструкции*, с лимитами на число и длину комментариев.
- **Аутентификация и гигиена секретов** — опциональный Bearer-токен с constant-time проверкой
  на `/api/v1/*` (кроме `/api/v1/health`); ключи не логируются и не возвращаются в ответах API;
  локальные `.env` файлы исключены из `.gitignore` и `.dockerignore`.

## 🔍 Пример: было / стало

**Вход:**

> Этот препарат полностью безопасен и не имеет побочных эффектов. Рекомендуется детям.

**Выход (фрагмент `ComplianceReport`):**

```json
{
  "drug_class": "OTC",
  "violations": [
    {
      "rule_id": "ART24_P3_NO_SIDE_EFFECTS",
      "severity": "CRITICAL",
      "quote": "полностью безопасен и не имеет побочных эффектов",
      "explanation": "Гарантия безопасности и отсутствия побочных действий запрещена ст. 24 ч. 1 п. 8 ФЗ-38.",
      "suggested_fix": "Удалить утверждение, добавить дисклеймер о противопоказаниях."
    },
    {
      "rule_id": "ART24_P1_MINORS",
      "severity": "CRITICAL",
      "quote": "Рекомендуется детям",
      "explanation": "Обращение к несовершеннолетним в рекламе ЛС запрещено (ст. 24 ч. 1 п. 1)."
    },
    {
      "rule_id": "ART24_P5_MANDATORY_DISCLAIMER",
      "severity": "WARNING",
      "explanation": "Отсутствует обязательное предупреждение «Имеются противопоказания, проконсультируйтесь со специалистом» (ст. 24 ч. 7)."
    }
  ],
  "rewritten_text": "Препарат показан при ... Имеются противопоказания, проконсультируйтесь со специалистом."
}
```

Архивный снимок разбора (неконформный текст — 3 нарушения):

<div align="center"><img src="docs/screenshot.png" alt="Отчёт по неконформному тексту: метрики, таблица нарушений и переписанный вариант" width="780"></div>

### Разбор нарушений — табличная вёрстка

Каждое нарушение даётся одной строкой: исходный фрагмент → compliant-вариант → ссылка на закон. Строки растут под контент (`vertical-align: top`, перенос по словам), ничего не обрезается:

<div align="center"><img src="docs/violations-table.png" alt="Таблица разбора нарушений: исходный текст, compliant-вариант и комментарий со ссылкой на ст. 24 ФЗ-38" width="880"></div>

Полная HTML-версия для предпросмотра: [docs/violations-table.html](docs/violations-table.html).

> Примечание по неймингу: суффикс `Pn` в `rule_id` — внутренняя метка чекера, а не
> номер пункта закона (например, `ART24_P3_NO_SIDE_EFFECTS` соответствует ч. 1 п. 8).

## ✅ Качество и CI

```bash
make lint        # ruff check src/ tests/
make typecheck   # mypy src/
make test        # pytest -m "not llm" — юнит-тесты без LLM
make eval        # регрессия по case_law/regression_dataset/ (нужен GEMINI_API_KEY или Vertex ADC)
```

GitHub Actions CI (`.github/workflows/ci.yml`) запускает **ruff + mypy + CLI `--help` smoke check + pytest (`-m "not llm"`) с отчётом покрытия**.
Регрессионный `make eval` проверяет recall (все ожидаемые нарушения найдены) и precision
(«чистые» контрольные креативы не должны давать ложных срабатываний). Он запускается локально,
так как на GitHub-раннерах не настроены `GEMINI_API_KEY` / Vertex AI ADC. Подробнее — в [docs/evaluation.md](docs/evaluation.md).

## 📁 Структура репозитория

```
src/pharma_ad_compliance/
  agents/
    parser_agent.py          # ввод → текст (Vision OCR, SSRF-гард, лимиты PDF/URL)
    drug_classifier_agent.py # Rx / OTC / БАД / UNKNOWN (FAST_MODEL)
    rule_checkers/           # 6 параллельных чекеров по подпунктам ст. 24 (DEFAULT_MODEL)
    aggregator_agent.py      # дедуп + приоритизация (чистый Python)
    editor_agent.py          # переписка в до 3 рамок: mechanism/jtbd/benefit (FAST_MODEL)
    recheck_agent.py         # батч-перепроверка варианта переписки (FAST_MODEL)
    quality_agent.py         # оценка качества переписки 0–100 по 5 критериям (FAST_MODEL)
    _llm.py                  # обёртка над google-antigravity SDK (изоляция, семафор, ретраи, таймауты)
  schemas/                   # Pydantic v2: Creative, Violation, ComplianceReport, PipelineEvent
  renderers/
    _shared.py               # общие русские лейблы и форматирование
    export.py                # экспорт txt/md/html, подсветка, word diff, format_telegram_chunks
  rag/                       # загрузчик текста ст. 24 ФЗ-38
  prompts/                   # fz38_article24.md и rewrite_quality_rubric.md
  web/                       # автономный Web UI без сборки (index.html, app.js, styles.css)
  case_law_matcher.py        # сопоставление прецедентов ФАС и утверждённых отчётов
  storage.py                 # атомарная запись approved_reports + managed_temp_file
  pipeline.py                # оркестрация пайплайна и ProgressCallback
  service.py                 # общий async-фасад ComplianceService (Web / CLI / Telegram)
  server.py                  # FastAPI REST + SSE + _ApiGuardMiddleware + экспорт
  cli.py                     # typer CLI: compliance check | serve | eval
case_law/
  fas_decisions/             # 12 решений ФАС / УФАС / арбитража с permalink, цитатой и RuleId
  regression_dataset/        # JSONL для `make eval` (всего 20 кейсов)
    example.jsonl            #   4 синтетических (3 позитивных + 1 clean control)
    fas_practice.jsonl       #   16 из практики ФАС 2017–2024 (10 позитивных + 6 clean controls)
  approved_reports/          # отчёты, утверждённые пользователем в Web UI
  research/                  # сырые research-прогоны (Perplexity Deep Research)
.agents/skills/              # karpathy-guidelines, pharma-compliance-check
GEMINI.md                    # правила и инварианты проекта для Antigravity / Gemini агентов
docs/                        # architecture.md, agents.md, evaluation.md и примеры
tests/                       # юнит- и интеграционные тесты (без LLM)
Dockerfile                   # read-only-ready python:3.12-slim образ под нерутового пользователя
docker-compose.yml           # локальный запуск на 127.0.0.1:8501 с hardening
requirements.lock            # запиненные зависимости
```

## 🧠 База кейсов ФАС и обогащение знаний

Агент привязан к реальной правоприменительной практике. В репозиторий внесены
**12 решений ФАС России / УФАС / арбитражных судов 2017–2024 гг.** ([case_law/fas_decisions/](case_law/fas_decisions/)),
а регрессионный датасет содержит **20 строк**: 4 синтетических кейса в `example.jsonl` и
16 кейсов (включая 6 paired clean controls) в [`case_law/regression_dataset/fas_practice.jsonl`](case_law/regression_dataset/fas_practice.jsonl).

### Пайплайн сбора кейсов

1. **Research-прогон** ([`case_law/research/`](case_law/research/) или ручной обход `fas.gov.ru` / `kad.arbitr.ru`)
   сохраняется в `case_law/research/<дата>.md` как первичный источник.
2. **Дистилляция в per-decision MD** ([`case_law/fas_decisions/`](case_law/fas_decisions/)) по шаблону
   [`case_law/README.md`](case_law/README.md): permalink ФАС, орган, рекламодатель, класс препарата,
   цитата, норма, маппинг на `RuleId`, штраф.
3. **Регрессионный JSONL** ([`case_law/regression_dataset/fas_practice.jsonl`](case_law/regression_dataset/fas_practice.jsonl)):
   положительные кейсы + paired clean controls для проверки recall и precision.

### Цикл «Сохранить в базу знаний»

В Web UI после проверки кнопка **«Сохранить в базу знаний»** вызывает `POST /api/v1/reports/approve`,
который атомарно записывает JSON в [`case_law/approved_reports/`](case_law/approved_reports/)
(`approved-<UTC-timestamp>-<sha>.json`) и сбрасывает кэш `case_law_matcher`. Счётчик
утверждённых отчётов отображается в шапке Web UI и возвращается в `GET /api/v1/health`.

### Следующий этап: векторный RAG

Текущий [`rag/law_index.py`](src/pharma_ad_compliance/rag/law_index.py) загружает и кэширует текст ст. 24 ФЗ-38,
а [`case_law_matcher.py`](src/pharma_ad_compliance/case_law_matcher.py) выполняет лексический подбор прецедентов
по префиксам основ слов. Следующий шаг — векторный индекс по `case_law/fas_decisions/` и
`approved_reports/` для few-shot подмешивания релевантной практики в промпты чекеров.

## 📚 Источники

- [ФЗ-38 «О рекламе» статья 24](http://www.consultant.ru/document/cons_doc_LAW_58968/) — текст закона.
- [Решения ФАС по рекламе ЛС](https://fas.gov.ru/) — публичная база, основа `case_law/fas_decisions/`.
- Свежий research-прогон с обзором практики 2018–2026 — [`case_law/research/perplexity-2026-05-25.md`](case_law/research/perplexity-2026-05-25.md).
- Внутренние правила разработки и безопасности — [`GEMINI.md`](GEMINI.md).

## 📄 Лицензия

MIT — см. [LICENSE](LICENSE).
