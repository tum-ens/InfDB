---
icon: material/earth
---
# pygeoapi :material-earth:

The pygeoapi service provides a standards-based interface for sharing spatial data with external GIS tools and web applications.

## Configuration

The configuration is managed via environment variables:

```bash title=".env"
# ==============================================================================
# SERVICE ACTIVATION
# ==============================================================================
# Select profiles to activate
COMPOSE_PROFILES=...,pygeoapi,...  # (1)

# ==============================================================================
# PYGEOAPI SERVICE
# ==============================================================================
# Profile: pygeoapi

# Port on which the pygeoapi is available on the host machine
SERVICES_PYGEOAPI_EXPOSED_PORT=5000 # (2)
```

1.  **Activate service**: The `pygeoapi` profile must be included to activate the pygeoapi service.
2.  **Port**: The port on which the pygeoapi is available.

## Access

If you activate the service, it should be available on the default port `SERVICES_PYGEOAPI_EXPOSED_PORT=5000` via your browser:

=== "Local"
    http://localhost:5000

=== "Remote"
    http://IP-ADDRESS-OF-HOST:5000

## Relational data and time series

The Compose service pins pygeoapi **0.24.0**. Its
[PostgreSQL feature provider](https://docs.pygeoapi.io/en/0.24.0/publishing/ogcapi-features.html#postgresql)
supports property, spatial and `datetime` filters. This integration uses OGC API
- Features: each observation is one feature. It does not expose EDR or an OGC
API - Records catalogue.

Pygeowatch discovers PostGIS tables and views with a column named `geom` and
an identifier column containing `id`. A `time` column of PostgreSQL type
`timestamp` or `timestamptz` enables `time_field: time`. Other timestamp names
are not guessed; alias the intended timestamp to `time` in a view. Text columns
named `time` do not enable temporal filtering.

### Open-Meteo example

The importer stores observations in `opendata.openmeteo_ts_data`
(`ts_metadata_id`, `time`, `value`) and points/variable information in
`opendata.openmeteo_ts_metadata`. The data table has no geometry or single-column
primary key. `ts_metadata_id` alone identifies a series, not an observation.

After importing Open-Meteo, check the identifier prerequisites. Both queries
must return **no rows**:

```sql
SELECT ts_metadata_id, time
FROM opendata.openmeteo_ts_data
WHERE ts_metadata_id IS NULL OR time IS NULL;

SELECT ts_metadata_id, time, count(*)
FROM opendata.openmeteo_ts_data
GROUP BY ts_metadata_id, time
HAVING count(*) > 1;
```

Then execute `services/infdb-api/pygeoapi/examples/openmeteo.sql` against InfDB.
Adapt the schema and metadata table name if the importer configuration differs.
The script creates two optional views:

- `openmeteo_observations` joins each value to the metadata point and includes
  variable name, type and unit. Its identifier combines the series ID and the
  UTC timestamp including microseconds, independent of session timezone or row
  order. The inner join omits observations with missing metadata.
- `openmeteo_values` exposes the relational observations with
  `NULL::geometry(Point, 4326) AS geom`. The typed column lets the existing
  discovery mechanism find the view; the PostgreSQL provider returns
  `geometry: null`. The same pattern works for other non-spatial tables: select
  their unique, non-null identifier as `id` and add the typed null `geom`.

Creating these views is an explicit publication step; the service does not
create them automatically. Pygeowatch detects their geometry columns and adds
the collections. Restart pygeowatch if immediate regeneration is needed. Do not
edit the generated `/workspaces/pygeoapi/pygeoapi-config.yml`, which gets replaced.

For `SERVICES_POSTGRES_EPSG=4326`, the generated collection has this structure
(connection values below are placeholders):

```yaml
resources:
  openmeteo_observations:
    type: collection
    title: openmeteo_observations
    description: openmeteo_observations
    keywords: [openmeteo, observations]
    extents:
      spatial:
        bbox: [5.866315, 47.270111, 15.041932, 55.058384]
        crs: http://www.opengis.net/def/crs/OGC/1.3/CRS84
      temporal: {begin: null, end: null}
    providers:
      - type: feature
        name: PostgreSQL
        data:
          host: infdb-db
          port: 5432
          dbname: infdb
          user: infdb
          password: REPLACE_WITH_CONFIGURED_PASSWORD
          search_path: [opendata]
        table: openmeteo_observations
        id_field: id
        geom_field: geom
        time_field: time
        properties: [id, ts_metadata_id, time, value, name, type, unit]
        storage_crs: http://www.opengis.net/def/crs/EPSG/0/4326
        crs:
          - http://www.opengis.net/def/crs/OGC/1.3/CRS84
          - http://www.opengis.net/def/crs/EPSG/0/4326
```

For another target EPSG, the existing generator normally creates and references
a transformed helper view. The API collection keeps the original view name.

Example requests, relative to the configured service URL:

```text
/collections/openmeteo_observations/items?f=json&limit=10
/collections/openmeteo_observations/items?f=json&ts_metadata_id=1&datetime=2025-01-01T00:00:00Z/2025-01-01T23:00:00Z&sortby=time
/collections/openmeteo_values/items?f=json&ts_metadata_id=1&datetime=2025-01-01T00:00:00Z
```

The provider's closed `datetime` interval includes both endpoints. Use the actual
series ID from the metadata; ID `1` above is illustrative. Spatial filters on
`openmeteo_values` cannot match its null geometries. The current generator uses
a fixed Germany bounding box and unknown temporal bounds for all collections;
these metadata are placeholders, including for relational views, not measured
data coverage. Values remain live database queries; no time interpolation,
aggregation or resampling is performed.

The importer drops/recreates its tables. Before re-importing, remove the example
views and their generated CRS helper views (or explicitly drop each example view
with `CASCADE` after reviewing its dependents). Recreate the examples after the
import. Otherwise PostgreSQL dependencies prevent the importer from dropping the
source tables. No importer schema or uniqueness constraint is changed here.

### Offline validation

Run the focused tests without Docker, a database or network access:

```bash
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s services/infdb-api/pygeoapi/tests -v
```

The tests require PyYAML, parse the service/example YAML, and generate a full
configuration using fake database metadata into a temporary directory outside
the repository. This checks structure and temporal-provider selection, not a
running PostgreSQL/PostGIS/TimescaleDB deployment.

## License
pygeoapi is released under the Creative Commons Attribution 4.0 International (CC BY 4.0) license.
