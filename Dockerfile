FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ANKI_DATA_DIR=/data \
    ANKI_ENV_FILE=/app/.env

# Run as an unprivileged user. Match UID/GID to your host user so that
# ./data and .env stay owned by you (docker compose build --build-arg UID=$(id -u) ...).
ARG UID=1000
ARG GID=1000
RUN groupadd -g ${GID} app && useradd -u ${UID} -g ${GID} -m -s /usr/sbin/nologin app

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install .

# --- tests: docker compose run --rm test ---------------------------------------
FROM base AS test
RUN pip install ".[dev]"
COPY tests ./tests
USER app
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]

# --- runtime ---------------------------------------------------------------------
FROM base AS runtime
USER app
EXPOSE 8000
ENTRYPOINT ["anki-mcp"]
CMD ["serve"]
