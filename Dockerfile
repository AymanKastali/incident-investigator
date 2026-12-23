FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS python-base

FROM python-base AS builder
WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=0 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1
# Dependencies first, so a source change does not reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python-base
WORKDIR /app
ARG INVESTIGATOR_UID=10001
ARG INVESTIGATOR_GID=10001
RUN groupadd --gid "$INVESTIGATOR_GID" investigator \
    && useradd --uid "$INVESTIGATOR_UID" --gid investigator --no-create-home --shell /usr/sbin/nologin investigator
# Owned by root, so the running process cannot change its own code.
COPY --from=builder /app/.venv ./.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1
USER ${INVESTIGATOR_UID}:${INVESTIGATOR_GID}
ENTRYPOINT ["incident-investigator"]
