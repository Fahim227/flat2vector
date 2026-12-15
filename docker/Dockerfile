FROM python:3.14-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.16 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /srv/app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
COPY docker/gunicorn.conf.py ./
COPY scripts ./scripts
COPY sketch2vector_v3.py ./

FROM python:3.14-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends libcairo2 poppler-utils \
 && rm -rf /var/lib/apt/lists/*
RUN useradd --system --uid 10001 --create-home appuser \
 && mkdir -p /srv/app/data && chown appuser:appuser /srv/app/data
COPY --from=build --chown=appuser:appuser /srv/app /srv/app
ENV PATH=/srv/app/.venv/bin:$PATH
WORKDIR /srv/app
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=5s --timeout=3s --retries=5 CMD ["python", "-c", "import urllib.request;urllib.request.urlopen('http://localhost:8000/healthz')"]
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
