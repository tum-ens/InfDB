# Multi-arch OCI index digest (linux/amd64 + linux/arm64) for PostgreSQL 18.7 + PostGIS 3.7.0 + pgRouting 4.0.2
FROM timescale/timescaledb-ha:pg18@sha256:cfde258edee845c7ad0879e87a20c28600d4b9a7599ec22884a5aa65493716cf

# Install pgRouting + GDAL (postgresql-18-pgrouting is also bundled in pg18-ha;
# keeping it explicit guarantees availability across upstream image updates).
USER root
RUN apt-get update && \
    apt-get install -y --no-install-recommends postgresql-18-pgrouting gdal-bin && \
    rm -rf /var/lib/apt/lists/*

# Copy 3DCityDB 5.1.4 files, initialization script, and PG major-version guard
COPY 3dcitydb-5.1.4 /tmp/3dcitydb
COPY 020_init-3dcitydb.sh /docker-entrypoint-initdb.d/020_init-3dcitydb.sh
COPY infdb-entrypoint.sh /usr/local/bin/infdb-entrypoint.sh
RUN chmod +x /docker-entrypoint-initdb.d/020_init-3dcitydb.sh /usr/local/bin/infdb-entrypoint.sh
# Pre-create public.changelog before optional role setup so tool_user grants and
# selective pg_restore work on fresh volumes without manual reruns.
COPY 025_init-changelog.sh /docker-entrypoint-initdb.d/025_init-changelog.sh
COPY sql/changelog.sql /docker-entrypoint-initdb.d/sql/changelog.sql
RUN chmod +x /docker-entrypoint-initdb.d/025_init-changelog.sh
# Optional FDW and tool logins, only with SERVICES_POSTGRES_ROLES_ENABLED=true (#166).
# roles.sql sits in a subfolder, so the entrypoint does not run it on its own.
COPY 030_init-roles.sh /docker-entrypoint-initdb.d/030_init-roles.sh
COPY sql/roles.sql /docker-entrypoint-initdb.d/sql/roles.sql
RUN chmod +x /docker-entrypoint-initdb.d/030_init-roles.sh

# Docker volumes are owned by root but DB requires to own it by postgres user.
# Therefore, this init container sets the ownership to postgres as root user before starting the real DB.
RUN mkdir -p /infdb-data && chown -R postgres:postgres /infdb-data

USER postgres
ENTRYPOINT ["/usr/local/bin/infdb-entrypoint.sh"]
CMD ["postgres"]
