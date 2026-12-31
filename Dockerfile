# Runtime image for the digest one-shot container (see PLAN.md §3, §6).
# Not built on the VM: this image is only ever built by
# .github/workflows/release.yml and pulled by the configured runtime.
# The existing VM uses Ansible; Azure Jobs use the app-owned infrastructure.
# `docker build .` / `docker compose build` here are for local dev only.

FROM node:26-bookworm-slim@sha256:7aca44a7e957ff8170d0ea1fcfdc4c5828cd31927abd829007d4e5b668ad207e AS node-runtime

FROM python:3.14-slim-bookworm AS dependencies

# --- uv ---
# Pinned uv release tag (not :latest) for reproducible builds. Renovate
# tracks COPY --from=<image>:<tag> references, so it can open a bump PR here
# same as it does for FROM lines.
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv

# --- Node.js + Codex CLI ---
# The Codex CLI is an npm package with a Node launcher; bookworm's apt Node 18
# is older than the pinned toolchain.
# Copy only Node and its npm modules from the official digest-pinned image.
# The tag remains discoverable by Renovate; no headers/yarn/build tools ship.
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node-runtime /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN apt-get update \
    && apt-get install -y --no-install-recommends libstdc++6 libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# Owner-approved CLI pin, bumped by Renovate. digest/codex_cli.py disables
# CLI features by name and an unknown name fails every call, so CI checks those
# names against this version (.github/workflows/azure-application.yml).
RUN npm install -g @openai/codex@0.179.0

WORKDIR /app

# uv Docker guidance: use the system interpreter (already 3.14 here) instead
# of letting uv download its own, and copy instead of hardlink since the
# layer cache and the final image are on different filesystems.
ENV UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv

# Copy only the dependency manifests first so `uv sync` is cached across
# builds unless pyproject.toml/uv.lock actually changed.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Non-root runtime user.
RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin digest \
    && mkdir -p /data /home/digest/.codex \
    && chmod 700 /home/digest/.codex \
    && chown -R digest:digest /app /data /home/digest/.codex
USER digest

ENV PATH="/app/.venv/bin:${PATH}"
# The Codex login is never baked in. /home/digest/.codex is the CLI's default
# home and exists only as a private, writable place for `auth.json`: the Azure
# jobs restore the login into it from Key Vault (digest/codex_auth.py, with
# CODEX_HOME set by Terraform), and local dev mounts a volume there
# (compose.yml). CODEX_HOME is deliberately NOT set here: an env_file can only
# override an image ENV, never unset one.

# Only the paid-post job needs a browser. Use the Firefox revision paired
# with the locked Playwright package and keep the normal image browser-free.
FROM dependencies AS club
USER root
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/club-browsers
RUN uv sync --frozen --no-dev --no-install-project --extra club \
    && python -m playwright install --with-deps firefox \
    && rm -rf /var/lib/apt/lists/*
USER digest
COPY digest/ ./digest/
COPY prompts/ ./prompts/
ARG APP_VERSION=
ENV DIGEST_APP_VERSION=${APP_VERSION}
ENTRYPOINT ["python", "-m", "digest"]

FROM dependencies AS runtime
# Runtime needs only the application package and the prompt template.
# tests/ (dev-only suite) and scripts/ (one-time interactive Telegram login,
# PR tooling) are intentionally left out of the image — they're never
# invoked by the running container.
COPY digest/ ./digest/
COPY prompts/ ./prompts/

# Release version, baked in by .github/workflows/release.yml via
# --build-arg APP_VERSION (the tag without its "v"); local builds leave it
# empty and the app then records no version. Placed last so a new version
# only invalidates this metadata layer, not the dependency/code layers.
ARG APP_VERSION=
ENV DIGEST_APP_VERSION=${APP_VERSION}

ENTRYPOINT ["python", "-m", "digest"]
