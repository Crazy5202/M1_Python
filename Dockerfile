FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

RUN useradd --create-home --uid 10001 app

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

COPY pyproject.toml uv.lock README.md ./
# Зависимости ставим отдельно от проекта: на этом слое исходников ещё нет,
# а проект — src-layout пакет, который uv иначе попытается собрать.
RUN uv sync --frozen --extra ml --extra api --no-dev --no-install-project

COPY src ./src
COPY scripts ./scripts
COPY docker ./docker
COPY data ./data
RUN uv sync --frozen --extra ml --extra api --no-dev

RUN mkdir -p /data && chown -R app:app /app /data
USER app

ENV PATH="/app/.venv/bin:$PATH" \
    SCHOOL_LAB_MODE=ml \
    SCHOOL_LAB_MODEL_PROVIDER=stub \
    SCHOOL_DB=/data/app.db \
    SCHOOL_AUTH_CONFIG=/data/auth.json

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=5 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"

ENTRYPOINT ["sh", "/app/docker/entrypoint.sh"]
