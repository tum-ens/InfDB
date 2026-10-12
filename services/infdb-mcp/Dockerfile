FROM ghcr.io/astral-sh/uv:0.12.22-python3.12-trixie-slim@sha256:1ff88987c417eb9c1ebcf6e8dc728d26b61f538d3010bf4c18f33fcc1a67c6b6

WORKDIR /workspaces/infdb-mcp
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

COPY config.py database.py http_auth.py policy.py server.py ./
USER 65532:65532
ENV PYTHONDONTWRITEBYTECODE=1
CMD [".venv/bin/python", "server.py", "--transport", "streamable-http"]
