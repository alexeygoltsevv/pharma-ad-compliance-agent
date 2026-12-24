<div align="center">

# 💊 pharma-ad-compliance-agent

### Корпоративная мульти-агентная проверка рекламы лекарств и БАД (ФЗ-38 + ОХЛП/ИМП + геометрия баннеров)

**📝 Текст · 🖼 Баннеры (до 20 шт.) · 🔗 Ссылка · 📄 PDF / DOCX / PPTX → ⚖️ «Паспорт пре-чека» (PDF/HTML) + ✍️ до 3 compliant-вариантов**

[![CI](https://github.com/alexeygoltsevv/pharma-ad-compliance-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/alexeygoltsevv/pharma-ad-compliance-agent/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
![mypy: checked](https://img.shields.io/badge/mypy-checked-2A6DB2)
![PostgreSQL 16 + pgvector](https://img.shields.io/badge/PostgreSQL_16-pgvector-336791?logo=postgresql&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-REST_%2B_SSE-009688?logo=fastapi&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-3DA639.svg)

<img src="docs/screenshot.png" alt="Корпоративный Web UI ФармКомплаенс: проверка рекламного креатива" width="880">

<sub>Автономный air-gapped Web UI поверх FastAPI: вход по RBAC, профили брендов и ОХЛП, пакетная проверка баннеров, SSE-прогресс, подсветка нарушений, до 3 compliant-вариантов и выгрузка PDF/HTML «Паспорта пре-чека».</sub>

</div>

Корпоративный инструмент предварительной проверки (**Pre-check Gate**) для
in-house фармкомпаний и фармацевтических рекламных агентств в РФ. На вход —
**текст, баннер или пакет ресайзов (до 20 изображений), ссылка на лендинг, PDF,
DOCX или PPTX**. На выходе — структурированный отчёт по **ст. 24, ст. 5, ст. 25,
ст. 18.1 ФЗ-38 «О рекламе»**, сверка с актуальной **ОХЛП/ИМП** и стоп-словами бренда,
детерминированный расчёт **площади и контрастности дисклеймера на баннере**,
похожие дела ФАС, официальный **«Паспорт пре-чека» (PDF/HTML)** с SHA-256 штампом
и до 3 compliant-вариантов (`mechanism`, `jtbd`, `benefit`).

> **Суверенитет данных (152-ФЗ):** сервис работает исключительно с российскими
> или локальными OpenAI-совместимыми LLM/embedding-эндпоинтами (Cloud.ru Foundation Models,
> Yandex Cloud AI Studio, прокси GigaChat, локальный vLLM / SGLang / Ollama) и
> встроенным локальным OCR (`RapidOCR`). Внешние зарубежные LLM SDK и мессенджеры
> полностью исключены.
>
> Подробный архитектурный проект и требования ИБ: **[docs/corporate-rf-design.md](docs/corporate-rf-design.md)**.

## 🎯 Зачем

Рекламу ЛС и БАД в России контролирует ФАС по ФЗ-38 (ст. 24, 5, 25, 18.1). Новый
креатив проходит 3–5 итераций возвратов между агентством, бренд-командой,
медицинскими советниками и юристами (MLR), что затягивает запуск на 3–7 дней.

Сервис воспроизводит типовые проверки до входа в MLR: находит критичные нарушения
закона, расхождения с ОХЛП/ИМП, отсутствие токена `erid` и слишком мелкий дисклеймер
на баннере ещё на этапе черновика. Система **не заменяет юриста и медсоветника**,
а снимает рутину и фиксирует результат в официальном **«Паспорте пре-чека»**.

## 🏗 Архитектура

```
Creative (текст | изображение | пакет баннеров ≤20 | url | pdf | docx | pptx)
    │
    ▼
parser_agent ───► ocr_engine (local_ocr / vlm / hybrid + pixel bbox)
    │
    ▼
drug_classifier (Rx / OTC / БАД / UNKNOWN; пропускается, если задан в ProductContext)
    │
    ├──► HybridRetriever (PostgreSQL pgvector + Russian FTS, RRF — изоляция по org/brand)
    │
    ├──► art24_p1_minors                  ┐
    ├──► art24_p2_specific_cases          │
    ├──► art24_p3_no_side_effects         │
    ├──► art24_p4_doctor_recommendation   │ 9 чекеров ALL_CHECKERS
    ├──► art24_p5_mandatory_disclaimer    │ (asyncio.gather, DEFAULT_MODEL)
    ├──► art24_other                      │
    ├──► art5_comparisons                 │
    ├──► art25_supplements (только БАД)   │
    ├──► art18_1_erir (маркировка / erid) ┘
    ├──► ohlp_matcher (стоп-слова + сверка с ОХЛП при наличии ProductContext)
    └──► banner_geometry (площадь ≥ 5%/10% и контраст WCAG ≥ 3.0 по OCR bbox)
    │
    ▼
aggregator (чистый Python: дедуп + кросс-правило + приоритет)
    │
    ▼
case_law_matcher (прецеденты ФАС + утверждённые эталоны)
    │
    ▼
editor_agent (до 3 рамок: mechanism / jtbd / benefit)            ← FAST_MODEL
    │
    ├──► recheck_agent (1 батч-вызов на вариант;                 ← FAST_MODEL
    │      PHARMA_AD_STRICT_RECHECK=1 → все 9 ALL_CHECKERS)
    └──► quality_agent (рубрика 5 критериев, 0–100)              ← FAST_MODEL
    │
    ▼
ComplianceService → CheckResult / BatchComplianceReport
    │
    ▼
FastAPI (RBAC + REST + SSE + Web UI + «Паспорт пре-чека» PDF/HTML) / Typer CLI
```

- **Парсер** (`parser_agent`): текст — напрямую; URL — `httpx` + BeautifulSoup с SSRF-защитой;
  DOCX / PPTX — извлечение текста, таблиц и слайдов с защитой от zip-бомб; изображения / PDF —
  подключаемый движок `ocr_engine` (`local_ocr` на базе `RapidOCR` с пиксельными bbox, `vlm` или
  `hybrid`) и текстовый слой PDF через PyMuPDF (при < 80 символов/страницу подключается OCR).
- **LLM-транспорт** (`agents/_llm.py`): тонкий клиент над OpenAI-совместимым
  `POST /chat/completions` (`PHARMA_AD_LLM_BASE_URL`, `PHARMA_AD_LLM_API_KEY`).
  Инвариант безопасности: в запросы **никогда** не передаются `tools`, `tool_choice` или `functions`.
  Поддерживаются стриппинг `<think>...</think>`, авто-fallback `response_format: json_schema`,
  семафор параллельности, таймауты, ретраи и редактирование секретов в логах.
- **База данных и гибридный RAG**: PostgreSQL 16 + `pgvector` (`vector(1024)` + полнотекстовый
  поиск `russian` FTS с Reciprocal Rank Fusion), миграции Alembic, SQLAlchemy 2.0 async ORM,
  строгая изоляция арендаторов `Organization → Brand → Product → OhlpVersion → OhlpChunk`,
  аудит-лог и TTL хранения сырых макетов (`raw_expires_at`).
- **Модели по умолчанию**:
  - `PHARMA_AD_MODEL=Qwen/Qwen2.5-72B-Instruct` (`DEFAULT_MODEL`) — чекеры правил и сверка с ОХЛП;
  - `PHARMA_AD_FAST_MODEL=Qwen/Qwen2.5-14B-Instruct` (`FAST_MODEL`) — классификатор, редактор,
    батч-recheck, оценка качества и VLM OCR fallback;
  - `PHARMA_AD_EMBED_MODEL=BAAI/bge-m3` — эмбеддинги (1024-мерные векторы).

Подробнее об устройстве — в [docs/corporate-rf-design.md](docs/corporate-rf-design.md),
[docs/architecture.md](docs/architecture.md) и [docs/agents.md](docs/agents.md).

## 🚀 Быстрый старт

### Docker Compose (PostgreSQL `pgvector` + FastAPI, рекомендуется)

Стек поднимает два сервиса: `postgres` (`pgvector/pgvector:pg16` с томом `pgdata`,
healthcheck и привязкой только к `127.0.0.1:5432`) и `pharma-compliance` (при старте
выполняет `alembic upgrade head`, запускается под `read_only: true`, `cap_drop: [ALL]`,
`no-new-privileges:true`, с привязкой к `127.0.0.1:${PHARMA_AD_PORT:-8501}`):

```bash
cp .env.example .env
# Задайте:
#   PHARMA_AD_JWT_SECRET=<минимум 32 байта>
#   POSTGRES_PASSWORD=<надёжный пароль>
#   PHARMA_AD_LLM_BASE_URL=<Cloud.ru / Yandex AI Studio / vLLM / GigaChat proxy>
#   PHARMA_AD_LLM_API_KEY=<ключ>

make docker-up          # docker compose up --build -d

# Первичное создание организации/администратора (идемпотентно):
docker compose exec pharma-compliance \
  compliance init-admin --org "ФармаПлюс" --email "admin@pharma.ru" --password "<пароль>"

# Индексация решений ФАС в глобальный RAG-контур (добавьте --no-embed без сервиса эмбеддингов):
docker compose exec pharma-compliance compliance seed-fas

# Открыть http://127.0.0.1:8501
make docker-down
```

> В образе на базе `python:3.12-slim` установлен пакет `fonts-dejavu-core` для
> корректного кириллического рендеринга PDF «Паспорта пре-чека». Для продуктивного
> `RapidOCR` задайте пути к кириллическим весам PP-OCR через `PHARMA_AD_OCR_*` (см. [`.env.example`](.env.example)).

### Локальный запуск для разработки

```bash
cp .env.example .env
make install            # создаёт .venv и ставит зависимости (.[dev])
# или воспроизводимая установка:
# make install-locked   # из requirements.lock

# При работе с PostgreSQL:
make migrate            # alembic upgrade head
.venv/bin/compliance init-admin --org "ФармаПлюс" --email "admin@pharma.ru" --password "<пароль>"
.venv/bin/compliance seed-fas --no-embed

# Для однопользовательского локального режима без БД задайте PHARMA_AD_AUTH_MODE=local
make serve              # FastAPI + Web UI на http://127.0.0.1:8501 (с --reload)
make demo               # прогон демо-креатива через CLI
```

### CLI

```bash
# Проверка креативов
compliance check --text "Этот препарат полностью безопасен и не имеет побочных эффектов."
compliance check --image docs/sample-banner.png
compliance check --url https://example.com/landing
compliance check --pdf creative.pdf

# Управление вариантами и экспортом
compliance check --text "..." --no-rewrite
compliance check --text "..." --variants 1
compliance check --text "..." --format md --out report.md
# Доступные форматы --format: json (по умолчанию), md, html, txt

# Первичная настройка и эксплуатация
compliance init-admin --org "ФармаПлюс" --email "admin@pharma.ru" --password "<пароль>"
compliance seed-fas [--case-law-dir case_law] [--no-embed]
compliance serve --host 127.0.0.1 --port 8501 --reload
compliance eval --dataset case_law/regression_dataset/
```

### Основные команды Makefile

| Команда | Назначение |
|---|---|
| `make install` / `make install-locked` | Создать `.venv` и установить зависимости (`pyproject.toml` или `requirements.lock`) |
| `make lock` | Обновить `requirements.lock` из текущего `.venv` |
| `make migrate` | Применить миграции БД (`alembic upgrade head`) |
| `make serve` | Запустить локальный FastAPI-сервер и Web UI с `--reload` |
| `make demo` / `make demo-static` | Прогнать пример через CLI / вывести сохранённый `demo_output/sample_report.json` |
| `make lint` / `make typecheck` | Запустить `ruff check src/ tests/ alembic/` и `mypy src/` |
| `make test` / `make coverage` | Запустить `pytest -m "not llm"` (и отчёт branch coverage в `htmlcov/`) |
| `make eval` | Запустить регрессионный прогон по `case_law/regression_dataset/` (нужен `PHARMA_AD_LLM_BASE_URL`) |
| `make audit` | Проверить `requirements.lock` через `pip-audit --strict` |
| `make docker-up` / `make docker-down` | Собрать и запустить / остановить стек `postgres` + `pharma-compliance` |

## 🖥 Корпоративный Web UI

Локальный сервер (`make serve` или Docker Compose) раздаёт автономный интерфейс без CDN и
внешних шрифтов (`src/pharma_ad_compliance/web/`):

- **RBAC-авторизация и выбор контекста**: экран входа (`author` / `reviewer` / `admin`), выбор
  бренда и препарата с активной версией ОХЛП/ИМП, управление стоп-словами и загрузка новых версий ОХЛП.
- **Все корпоративные форматы ввода**: текст, загрузка одного баннера, **пакетная проверка ресайзов**
  (до 20 баннеров в матрице с процентом площади дисклеймера и контрастом WCAG), URL, PDF, DOCX, PPTX
  и встроенные пресеты.
- **Live SSE-прогресс**: индикатор стадий (`parser → classifier → checkers → aggregator → precedents → editor → verify_and_score`),
  счётчик чекеров, процент, таймер и кнопка остановки.
- **Две роли просмотра** («Юрист» и «Бренд-менеджер»): интерактивная подсветка цитат, прецеденты ФАС,
  до 3 compliant-вариантов, оценка 0–100 по 5 критериям, word diff «было / стало».
- **«Паспорт пре-чека», история и аудит**: поле примечания об исключении (waiver), скачивание
  официального **PDF/HTML «Паспорта пре-чека»**, утверждение эталонов в базу знаний (доступно
  `reviewer` / `admin`), экспорт `.md`/`.html`/`.json`/`.txt`, журнал проверок (`/api/v1/history`),
  светлая/тёмная тема.

## 🔌 REST / SSE API

FastAPI-сервер (`src/pharma_ad_compliance/server.py`) предоставляет версионированный API
(`PHARMA_AD_AUTH_MODE=rbac` по умолчанию при наличии `DATABASE_URL`):

| Метод и путь | Доступ | Назначение |
|---|---|---|
| `GET /` | публичный | Автономный Web UI (`web/index.html`, статика `/assets/*`) |
| `GET /api/v1/health` | публичный | `HealthResponse`: `status`, `version`, `model`, `fast_model`, `auth_mode`, `api_auth_mode`, `approved_reports_count` (без секретов) |
| `POST /api/v1/auth/login` | публичный (`rbac`) | Аутентификация (Argon2id) и выдача HS256 JWT |
| `GET /api/v1/auth/me` | JWT | Профиль пользователя, организация и права по брендам |
| `GET /api/v1/brands`, `POST /api/v1/brands` | JWT (`admin` на запись) | Список и создание брендов организации |
| `GET /api/v1/products`, `POST /api/v1/products` | JWT (`reviewer+` на запись) | Карточки препаратов |
| `PUT /api/v1/products/{id}/stopwords` | JWT (`reviewer+`) | Обновление стоп-слов бренда |
| `POST /api/v1/products/{id}/ohlp` | JWT (`reviewer+`) | Загрузка и чанкинг новой версии ОХЛП/ИМП |
| `GET /api/v1/presets` | JWT / Bearer* | Список встроенных пресетов |
| `POST /api/v1/check` | JWT / Bearer* | Проверка (`text\|url\|image\|pdf\|docx\|pptx\|preset`) → `CheckResult` |
| `POST /api/v1/check/stream` | JWT / Bearer* | SSE-поток: `progress`, `result`, `error`, heartbeat каждые 15 с |
| `POST /api/v1/check/batch` | JWT / Bearer* | Пакетная проверка до 20 баннеров → `BatchComplianceReport` |
| `POST /api/v1/reports/approve` | JWT (`reviewer+`) / Bearer* | Утверждение эталона в `knowledge_entries` (или файловое хранилище в `local`) |
| `POST /api/v1/reports/export` | JWT / Bearer* | Экспорт отчёта (`txt\|md\|html\|json`) |
| `POST /api/v1/reports/passport` | JWT / Bearer* | Генерация официального «Паспорта пре-чека» (`pdf\|html`) с SHA-256 и waiver |
| `GET /api/v1/history`, `GET /api/v1/history/{id}` | JWT (`rbac`) | Журнал проверок в пределах `TenantScope` |

<sub>*В режиме `PHARMA_AD_AUTH_MODE=local`, если задан `PHARMA_AD_API_TOKEN`, middleware проверяет `Authorization: Bearer <token>` в constant-time (`secrets.compare_digest`) на всех `/api/v1/*`, кроме `/api/v1/health`.</sub>

## ⚡ Количество LLM-вызовов и конфигурация

Повторная проверка переведена на **батч-вызов `recheck_agent`** (1 вызов `FAST_MODEL` на вариант).
Верхняя оценка для текстового креатива без `ProductContext` (на практике часть чекеров —
например `art25_supplements` для ЛС и `art24_p5_mandatory_disclaimer` для БАД — пропускается
детерминированно; при наличии `ProductContext` добавляется +1 вызов `ohlp_matcher`, а при заданном
`drug_class` классификатор пропускается; для изображений/OCR-PDF добавляется 1 вызов только в режимах
`vlm`/`hybrid`):

| Режим | Классификатор (`FAST`) | Чекеры (`DEFAULT`, макс.) | Редактор (`FAST`) | Recheck (`FAST`*) | Оценка (`FAST`) | Итого (макс.) |
|---|---|---|---|---|---|---|
| `--no-rewrite` (или 0 нарушений) | 1 | 9 | 0 | 0 | 0 | **10** |
| `--variants 1` (`mechanism`) | 1 | 9 | 1 | 1 (9*) | 1 | **13** (21*) |
| `--variants 2` (`mechanism`, `jtbd`) | 1 | 9 | 2 | 2 (18*) | 2 | **16** (32*) |
| `--variants 3` (по умолчанию) | 1 | 9 | 3 | 3 (27*) | 3 | **19** (43*) |

<sub>*При `PHARMA_AD_STRICT_RECHECK=1` для каждого варианта запускаются все 9 чекеров `ALL_CHECKERS`.</sub>

Полный перечень переменных окружения — в [`.env.example`](.env.example). Основные группы:
- **БД и RBAC**: `DATABASE_URL`, `PHARMA_AD_AUTH_MODE`, `PHARMA_AD_JWT_SECRET`, `PHARMA_AD_JWT_EXPIRE_MINUTES`, `PHARMA_AD_RETENTION_DAYS` (начальное значение `organizations.retention_days` при создании организации через `compliance init-admin`; в рантайме приоритет имеет поле в БД), `PHARMA_AD_API_TOKEN`.
- **LLM (РФ / on-prem)**: `PHARMA_AD_LLM_BASE_URL`, `PHARMA_AD_LLM_API_KEY`, `PHARMA_AD_MODEL`, `PHARMA_AD_FAST_MODEL`, `PHARMA_AD_JSON_SCHEMA_MODE`, `PHARMA_AD_LLM_TIMEOUT`, `PHARMA_AD_MAX_CONCURRENCY`, `PHARMA_AD_STRICT_RECHECK`, `PHARMA_AD_TIMING`.
- **Vision / OCR**: `PHARMA_AD_VISION_BACKEND` (`local_ocr`/`vlm`/`hybrid`), `PHARMA_AD_VISION_BASE_URL`, `PHARMA_AD_VISION_MODEL`, `PHARMA_AD_OCR_CONFIG_PATH`, `PHARMA_AD_OCR_DET_MODEL_PATH`, `PHARMA_AD_OCR_REC_MODEL_PATH`, `PHARMA_AD_OCR_REC_KEYS_PATH`.
- **RAG-эмбеддинги**: `PHARMA_AD_EMBED_BASE_URL`, `PHARMA_AD_EMBED_API_KEY`, `PHARMA_AD_EMBED_MODEL` (`BAAI/bge-m3`), `PHARMA_AD_EMBED_TIMEOUT`.
- **Паспорт и лимиты**: `PHARMA_AD_PDF_FONT_PATH`, `PHARMA_AD_MAX_FILE_BYTES`, `PHARMA_AD_MAX_ARCHIVE_UNCOMPRESSED_BYTES`, `PHARMA_AD_MAX_BATCH_FILES`, `PHARMA_AD_MAX_BATCH_TOTAL_BYTES`, `PHARMA_AD_PDF_MAX_PAGES`, `PHARMA_AD_PDF_MAX_OCR_PAGES`, `PHARMA_AD_URL_MAX_BYTES`, `PHARMA_AD_URL_TEXT_LIMIT`.

## 🛡 Безопасность

Пользовательский ввод считается недоверенным:

- **Нулевой egress и отсутствие tool calling** — клиент `agents/_llm.py` не отправляет `tools`,
  `tool_choice` или `functions`; `ocr_engine.py` отключает телеметрию `onnxruntime`; Web UI
  не содержит внешних CDN и небезопасных HTML-синков (`innerHTML` и т.п.).
- **Многопользовательская изоляция и RBAC** — пароли хешируются Argon2id, сессии подписываются
  HS256 JWT, все запросы к БД проходят через `TenantScope` (`org_id`, `allowed_brand_ids`),
  изменяющие справочники/эталоны операции ограничены ролями `reviewer`/`admin`.
- **SSRF-защита и лимиты архивов/PDF** — блокировка приватных, loopback, link-local и reserved IP
  с перепроверкой редиректов (до 5), лимиты размера файлов/пакетов, защита от zip-бомб в DOCX/PPTX
  и ограничение мегапикселей растеризации PDF (50 МП).
- **Защита от prompt injection** — текст креатива, ОХЛП и комментарии пользователя передаются
  в системных промптах строго как *данные* (изолированные блоки `<reference_context>` и др.).
- **Контейнерный hardening и гигиена секретов** — `read_only: true`, `cap_drop: [ALL]`,
  `no-new-privileges:true`, нерутовый пользователь, привязка портов к `127.0.0.1`, редактирование
  секретов перед логированием и исключением `.env` из git/Docker build context.

## ✅ Качество и CI

```bash
make lint        # ruff check src/ tests/ alembic/
make typecheck   # mypy src/
make test        # pytest -m "not llm"
make eval        # регрессия по case_law/regression_dataset/ (нужен PHARMA_AD_LLM_BASE_URL)
```

GitHub Actions CI (`.github/workflows/ci.yml`) проверяет линтинг, типизацию, CLI `--help` и
полный набор не-LLM тестов (`pytest -m "not llm"`). Регрессионный `make eval` запускается
локально на настроенном российском или on-prem LLM-эндпоинте. Подробнее — в [docs/evaluation.md](docs/evaluation.md).

## 📁 Структура репозитория

```
src/pharma_ad_compliance/
  agents/
    _llm.py                  # OpenAI-совместимый клиент (РФ / on-prem, без tools)
    ocr_engine.py            # local_ocr (RapidOCR) / vlm / hybrid с pixel bbox
    parser_agent.py          # text / image / batch / url / pdf / docx / pptx + SSRF/zip guards
    drug_classifier_agent.py # Rx / OTC / БАД / UNKNOWN
    rule_checkers/           # 9 чекеров ALL_CHECKERS + ohlp_matcher + banner_geometry
    aggregator_agent.py      # дедуп + приоритизация (чистый Python)
    editor_agent.py          # переписка в до 3 рамок: mechanism/jtbd/benefit
    recheck_agent.py         # батч-перепроверка варианта переписки
    quality_agent.py         # оценка качества переписки 0–100 по 5 критериям
  auth.py                    # Argon2id + HS256 JWT + TenantScope + RBAC
  db/                        # SQLAlchemy 2.0 ORM, session, tenant-scoped repositories
  rag/                       # law_index, ohlp_parser, embeddings (bge-m3), HybridRetriever + seed_fas_decisions
  schemas/                   # Pydantic v2 модели (отчёты, пакеты, ОХЛП, OCR bbox, события)
  renderers/                 # export (txt/md/html/json, diff, подсветка) + passport (PDF/HTML)
  web/                       # air-gapped Web UI без сборки (index.html, app.js, styles.css)
  case_law_matcher.py        # лексический подбор прецедентов ФАС и утверждённых отчётов
  storage.py                 # атомарная запись approved_reports + managed_temp_file
  pipeline.py                # одиночная и пакетная оркестрация + ProgressCallback
  service.py                 # общий async-фасад ComplianceService
  server.py                  # FastAPI REST + RBAC + SSE + batch + Passport + история
  cli.py                     # Typer CLI: check | serve | eval | init-admin | seed-fas
alembic/                     # миграции PostgreSQL (0001_initial_corporate_schema.py)
case_law/
  fas_decisions/             # 12 решений ФАС / УФАС / арбитража с permalink, цитатой и RuleId
  regression_dataset/        # JSONL для `make eval` (20 кейсов)
  approved_reports/          # эталонные отчёты (локальный режим)
  research/                  # сырые research-прогоны
.agents/skills/              # karpathy-guidelines, pharma-compliance-check
GEMINI.md                    # правила и инварианты проекта для агентов разработки
docs/                        # corporate-rf-design.md, architecture.md, agents.md, evaluation.md
tests/                       # юнит- и интеграционные тесты (без LLM)
Dockerfile                   # python:3.12-slim + fonts-dejavu-core, нерутовый пользователь
docker-compose.yml           # postgres (pgvector:pg16) + pharma-compliance (hardened)
requirements.lock            # запиненные зависимости
```

## 🧠 База кейсов ФАС и гибридный RAG

В репозиторий включены **12 решений ФАС России / УФАС / арбитражных судов 2017–2024 гг.**
([`case_law/fas_decisions/`](case_law/fas_decisions/)) и регрессионный датасет из **20 кейсов**
(`example.jsonl` и [`case_law/regression_dataset/fas_practice.jsonl`](case_law/regression_dataset/fas_practice.jsonl)).

Команда `compliance seed-fas` идемпотентно импортирует решения в таблицу `knowledge_entries`
(`scope="global"`, `source="fas"`), а `HybridRetriever` объединяет векторный поиск
`pgvector` (`cosine distance`) и русский полнотекстовый поиск PostgreSQL через **RRF** в пределах
`TenantScope`: глобальные решения ФАС видны всем, утверждённые эталоны и ОХЛП — строго своей
организации/бренду.

## 📚 Источники

- [ФЗ-38 «О рекламе» статья 24](http://www.consultant.ru/document/cons_doc_LAW_58968/) — текст закона.
- [Решения ФАС по рекламе ЛС](https://fas.gov.ru/) — публичная база, основа `case_law/fas_decisions/`.
- Архитектура корпоративного контура РФ и дорожная карта Релизов 2–3 — [`docs/corporate-rf-design.md`](docs/corporate-rf-design.md).
- Внутренние правила разработки и безопасности — [`GEMINI.md`](GEMINI.md).

## 📄 Лицензия

MIT — см. [LICENSE](LICENSE).
