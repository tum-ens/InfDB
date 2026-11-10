---
icon: material/database-import
---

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
SELECT objectid, construction_year
FROM basedata.buildings
WHERE gemeindeschluessel = '09185149'
LIMIT 20;
```
