# One image, two services. The command decides which one runs.
FROM ghcr.io/astral-sh/uv:0.12.23-python3.12-trixie-slim AS build
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY README.md LICENSE ./
COPY src ./src
COPY demo_idp ./demo_idp
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.12-slim-trixie
WORKDIR /app
RUN useradd --system --no-create-home app
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PORT=8080
USER app
EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn --factory countersign.app:create_app --host 0.0.0.0 --port ${PORT} --no-server-header"]
