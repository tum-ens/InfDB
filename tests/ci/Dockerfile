FROM ghcr.io/astral-sh/uv:python3.12-trixie-slim
# Runtime prerequisites for real HTTP/aria2 tests and locked EnTiSe Git sources.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git aria2 ca-certificates \
    && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1 UV_LINK_MODE=copy
