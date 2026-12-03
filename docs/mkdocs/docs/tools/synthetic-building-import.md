# Synthetic building probabilities

Import building construction-period and heating-source probabilities from
[Zenodo](https://zenodo.org/records/24080012) and use the age probabilities in
`infdb-basedata-buildings`. The dataset covers Bavaria; only buildings belonging
to the configured scope are imported. No Zenodo API token is required.

## Requirements

- Docker and a configured InfDB `.env`.
- The usual `infdb-basedata-buildings` source data: BKG, LoD2, census,
  basemap, OSM, postal codes, and weather data. Keep these sources enabled in
  `configs/config-infdb-import.yml`; synthetic age probabilities do not replace
  the census inputs needed for other building attributes.

## Configuration

Set these values in the root `.env`:

```dotenv
SYNTHETIC_ZENODO_RECORD_ID=24080012
SYNTHETIC_ZENODO_FILENAME=need_lod2_building_probabilities.gpkg.zip
SYNTHETIC_DB_SCHEMA=synthetic_building_energy
BUILDINGS_CONSTRUCTION_YEAR_SOURCE=synthetic
```

Select municipalities in `configs/config-infdb-import.yml`, for example:

```yaml
infdb-import:
    scope:
        - "09185149" # Neuburg an der Donau
```

Keep the rest of the YAML configuration. Add or replace AGS codes for other
municipalities. The full Bavaria ZIP is downloaded and cached once; matching
records are selected using the scoped InfDB building IDs.

## Run

Execute from the repository root:

```bash
bash infdb.sh start
bash infdb.sh import --synthetic
bash tools/tools.sh -t infdb-basedata-buildings 09185149
```

Replace `09185149` with the municipality to process. If the normal source data is
already imported, use `bash infdb.sh import --synthetic-only` for the second command.

For multiple imported municipalities, use the existing runner (requires `uv`):

```bash
uv run python3 tools/tools.py -t infdb-basedata-buildings
```

Matched buildings receive a reproducibly sampled construction period from their
synthetic probabilities. Unmatched buildings use census fallback. The run logs
synthetic, census, and unresolved assignment counts. Set
`BUILDINGS_CONSTRUCTION_YEAR_SOURCE=census` to return to census-only assignment.

## Output Data

- `synthetic_building_energy.building_probabilities`: scoped age/heating probabilities.
- `synthetic_building_energy.dataset_versions`: source record and checksum information.
- `basedata.buildings.construction_year`: final construction periods after a successful base-data run.
- `data/synthetic-building-import/`: cached downloads and coverage reports.

Heating probabilities are stored; this tool does not assign heating systems.

To inspect the result:

```bash
docker compose exec postgres psql -U infdb_user -d infdb
```

```sql
SELECT
    b.objectid,
    a.age_class AS argmax_age_class,
    ROUND(a.probability::numeric, 4) AS argmax_probability,
    b.construction_year AS assigned_period,
    b.construction_year = a.age_class AS matches_argmax
FROM basedata.buildings b
JOIN synthetic_building_energy.building_probabilities p
    ON p.lod2_id = b.objectid
   AND p.ags = b.gemeindeschluessel
CROSS JOIN LATERAL (
    SELECT age_class, probability
    FROM (
        VALUES
            (1, '-1919',     p.p_age_pre1919),
            (2, '1919-1948', p.p_age_1919_1948),
            (3, '1949-1978', p.p_age_1949_1978),
            (4, '1979-1990', p.p_age_1979_1990),
            (5, '1991-2000', p.p_age_1991_2000),
            (6, '2001-2010', p.p_age_2001_2010),
            (7, '2011-2019', p.p_age_2011_2019),
            (8, '2020-',     p.p_age_2020_plus)
    ) AS ages(period_order, age_class, probability)
    ORDER BY probability DESC, period_order
    LIMIT 1
) a
WHERE b.gemeindeschluessel = '09185149'
ORDER BY b.objectid
LIMIT 100;
```
