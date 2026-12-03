FROM ghcr.io/astral-sh/uv:python3.12-trixie-slim

WORKDIR /workspaces/web-urbs

# Copy project definition into the container
COPY pyproject.toml pyproject.toml

# Copy the source code into the container
COPY src src
COPY main.py main.py

# Run main.py with uv and environment defined in pyproject.toml
CMD ["uv", "run", "python", "main.py"]
