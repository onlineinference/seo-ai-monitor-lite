# Stage 1: Build React + Vite static SPA
FROM node:22-slim AS web-builder
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm install
COPY frontend/ ./
RUN npm run build

# Stage 2: FastAPI + SQLite + Static UI in a single container
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app/backend

COPY backend/pyproject.toml backend/uv.lock* ./
RUN uv sync --no-dev --no-install-project

COPY backend/ ./
COPY sample_data/ /app/sample_data/
COPY --from=web-builder /web/dist /app/static
RUN uv sync --no-dev && mkdir -p /data

EXPOSE 8000

# Single worker ensures safe SQLite WAL concurrency when backed by a persistent volume
CMD ["sh", "-c", "uv run uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
