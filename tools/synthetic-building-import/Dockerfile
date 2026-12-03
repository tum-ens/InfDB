FROM ghcr.io/astral-sh/uv:python3.12-trixie-slim
WORKDIR /app
COPY pyproject.toml .
RUN uv sync --no-dev
COPY main.py .
COPY src src
CMD ["uv", "run", "--no-sync", "python", "main.py"]
