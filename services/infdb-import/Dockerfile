FROM 3dcitydb/citydb-tool

WORKDIR /workspaces/infdb-import
USER root
ENV DEBIAN_FRONTEND=noninteractive

# Base tooling + GDAL + aria2 + unzip
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates \
    aria2 unzip \
    gdal-bin \
 && rm -rf /var/lib/apt/lists/*

# Docker CLI (client only) - the OSM loader (src/osm.py) launches the pgosm-flex
# container as a sibling via the mounted host Docker socket (see compose.yml).
RUN curl -fsSL https://download.docker.com/linux/static/stable/$(uname -m)/docker-27.5.1.tgz \
    | tar -xz --strip-components=1 -C /usr/local/bin docker/docker

# PostgreSQL client (PGDG) + PostGIS necessary for shp2pgsql / raster2pgsql
RUN install -d /usr/share/postgresql-common/pgdg && \
    curl -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc --fail https://www.postgresql.org/media/keys/ACCC4CF8.asc && \
    . /etc/os-release && \
    bash -c "echo 'deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt $VERSION_CODENAME-pgdg main' > /etc/apt/sources.list.d/pgdg.list" && \
    apt-get update && \
    apt-get install -y --no-install-recommends \
      postgresql-client-18 \
      postgis \
    && rm -rf /var/lib/apt/lists/*

# Install uv
ADD https://astral.sh/uv/install.sh /uv-installer.sh
RUN sh /uv-installer.sh && rm /uv-installer.sh
ENV PATH="/root/.local/bin/:$PATH"

# Project files in WORKDIR so uv and InfDB can see them
# uv.lock pins the resolved dependency versions; `uv run` keeps them unless pyproject.toml changes
COPY pyproject.toml uv.lock ./

# Source code in WORKDIR
COPY src src
COPY sql sql
COPY main.py main.py
COPY setup_fdw.py setup_fdw.py

# Reset entrypoint to the default because of citydb-tool image
ENTRYPOINT []

# Run main.py with uv and environment defined in pyproject.toml
CMD ["uv", "run", "python", "main.py"]
