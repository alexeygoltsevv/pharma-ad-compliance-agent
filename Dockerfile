FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Cyrillic-capable TTF fonts for «Паспорт пре-чека» PDF rendering (PyMuPDF Story).
RUN apt-get update && \
    apt-get install -y --no-install-recommends fonts-dejavu-core && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.lock pyproject.toml README.md ./
RUN pip install --no-cache-dir -r requirements.lock

COPY src ./src
COPY alembic.ini ./
COPY alembic ./alembic
COPY case_law ./case_law
COPY docs ./docs

RUN pip install --no-cache-dir --no-deps .

RUN useradd --create-home --shell /bin/bash --uid 1000 app && \
    chown -R app:app /app
USER app

EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/api/v1/health', timeout=3)"]

CMD ["uvicorn", "pharma_ad_compliance.server:app", "--host", "0.0.0.0", "--port", "8501"]
