# syntax=docker/dockerfile:1
# Base images pinned by digest: a tag can be re-pointed, a digest cannot.
ARG PYTHON_IMAGE=python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d
ARG NODE_IMAGE=node:22.21.1-bookworm-slim@sha256:25b3eb23a00590b7499f2a2ce939322727fcce1b15fdd69754fcd09536a3ae2c

FROM ${UV_IMAGE} AS uv

# ---- ui: static dashboard, built from package-lock.json only (npm ci never resolves) ----
FROM ${NODE_IMAGE} AS ui
WORKDIR /ui
COPY src/frontend/package.json src/frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY src/frontend ./
RUN npm run build

# ---- builder: resolve nothing, install exactly what uv.lock says ----
FROM ${PYTHON_IMAGE} AS builder
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
# Dependencies first so source edits do not invalidate the dependency layer.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable
COPY data ./data

# ---- dev: adds test and lint tools; used by `make test` and `make lint` ----
FROM builder AS dev
RUN uv sync --frozen --no-editable
COPY tests ./tests
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONHASHSEED=0 \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    MKL_NUM_THREADS=1

# ---- runtime: slim image, non-root, no build tools ----
FROM ${PYTHON_IMAGE} AS runtime
RUN useradd --system --uid 10001 --no-create-home app
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/data /app/data
COPY --from=ui /ui/dist /app/static
# Fixed hash seed and single-threaded BLAS: part of the determinism guarantee (ARCHITECTURE section 7).
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORTFOGUARD_STATIC=/app/static \
    PYTHONHASHSEED=0 \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    MKL_NUM_THREADS=1
USER app
ENTRYPOINT ["portfoguard"]
CMD ["run"]
