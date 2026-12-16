FROM docker.io/library/python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS build

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

RUN python -m pip install --no-cache-dir uv==0.11.3

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable --no-cache


FROM docker.io/library/python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS runtime

ARG VCS_REF
LABEL org.opencontainers.image.revision=$VCS_REF

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080

RUN groupadd --system --gid 10001 mfdataindia \
    && useradd --system --uid 10001 --gid mfdataindia --home-dir /app mfdataindia

WORKDIR /app

COPY --from=build --chown=mfdataindia:mfdataindia /app/.venv /app/.venv
COPY --chown=mfdataindia:mfdataindia scripts ./scripts
COPY --chown=mfdataindia:mfdataindia sql ./sql
COPY --chown=mfdataindia:mfdataindia contracts ./contracts
COPY --chown=mfdataindia:mfdataindia config ./config

USER 10001:10001

EXPOSE 8080

CMD ["sh", "-c", "exec uvicorn mfdataindia.datasets.app:create_app --factory --host 0.0.0.0 --port \"${PORT:-8080}\" --no-access-log"]
