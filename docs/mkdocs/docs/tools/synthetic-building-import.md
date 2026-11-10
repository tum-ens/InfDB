---
icon: material/database-import
---

# Synthetic building probability import

Import building-level construction-period and heating-carrier probabilities from a
Zenodo GeoPackage into InfDB. The tool uses the municipality scope already selected
for the source import and joins predictions by LoD2 identifier.

The source model runs separately. This tool imports its outputs; it does not run
prediction models or assign construction periods in `basedata.buildings`.

## Pipeline

```text
.env: Zenodo record + filename + optional draft token
                     |
Download metadata -> verify cached file or download -> verify checksum
                     |
ZIP -> extract one GeoPackage
                     |
YAML scope -> BKG AGS codes -> eligible LoD2 objectids
                     |
Indexed lookup by lod2_id -> validate -> stage -> commit selected regions
                     |
Probability table + source provenance + JSON coverage report
```

## Before you start

- Start InfDB with `bash infdb.sh start`.
- Enable BKG boundaries and LoD2 in `configs/config-infdb-import.yml`.
- Quote scope codes so leading zeros survive YAML parsing:

```yaml
infdb-import:
    scope:
        - "09185149" # Neuburg an der Donau
```

State/region prefixes and `%` / `_` wildcards follow the existing importer's scope
rules. For example, `"09"` selects Bavaria. An optional `AGS` environment variable
(comma-separated codes) overrides the YAML scope.

Every selected municipality must have eligible imported buildings and at least one
matching prediction. A region with no matches aborts the import and preserves its
existing predictions; narrow the scope when the dataset does not cover a region.

## Configure Zenodo in `.env`

Copy the synthetic settings from `.env.template` into your ignored root `.env`.
For a **published public record**, set:

```dotenv
SYNTHETIC_ZENODO_MODE=published
SYNTHETIC_ZENODO_BASE_URL=https://zenodo.org
SYNTHETIC_ZENODO_RECORD_ID=<specific-version-record-id>
SYNTHETIC_ZENODO_FILENAME=need_lod2_building_probabilities.gpkg.zip
SYNTHETIC_ZENODO_TOKEN=
SYNTHETIC_GPKG_LAYER=building_probabilities
SYNTHETIC_REFRESH=false
SYNTHETIC_DB_SCHEMA=synthetic_building_energy
```

For an **unpublished draft**, use its upload/deposition ID and your account token:

```dotenv
SYNTHETIC_ZENODO_MODE=draft
SYNTHETIC_ZENODO_RECORD_ID=<draft-id>
SYNTHETIC_ZENODO_TOKEN=<your-token>
```

The draft API lists files at `/api/deposit/depositions/{id}/files`. The tool follows
the returned `links.download`, including the authenticated draft-content endpoint.
Public records use `/api/records/{id}` and the selected file's link. No publishing,
uploading, or record edits occur. Use `https://sandbox.zenodo.org` and a Sandbox
account token for Sandbox records. Keep tokens out of Git, command arguments, PRs,
and logs. Public mode does not send the token.

Pin a version's record ID for repeatable published imports. A draft can change
under the same ID; its checksum distinguishes each downloaded revision. Authentication
or missing-file errors stop the run instead of falling back to another dataset.

The connection uses the existing `SERVICES_POSTGRES_HOST`,
`SERVICES_POSTGRES_EXPOSED_PORT`, `SERVICES_POSTGRES_DB`,
`SERVICES_POSTGRES_USER`, and `SERVICES_POSTGRES_PASSWORD` settings.

## Run during data import

```bash
bash infdb.sh import --synthetic
```

This runs the source importer first and waits for it to finish. If it succeeds,
the synthetic tool runs. Source-loader failures return a nonzero status and prevent
the synthetic step. The two steps are separate transactions: a synthetic failure
does not roll back the normal source import.

Without `--synthetic`, the normal import command keeps its existing behavior.
Synthetic flags cannot be mixed with Docker Compose passthrough arguments.

### Import predictions into existing source data

```bash
bash infdb.sh import --synthetic-only
```

Use this after BKG and LoD2 are already loaded. It does not rerun the source importer
or its development schema cleanup. The tool checks source tables and scope before
downloading the dataset.

### Run through the tool runner

```bash
bash tools/tools.sh -t synthetic-building-import 09185149
```

Build the tool image first if using this runner:

```bash
docker compose --env-file .env \
  -f tools/synthetic-building-import/compose.yml build synthetic-building-import
```

The runner's `AGS` selects that municipality. The Python multi-municipality runner
can also select this tool, but its existing connection-termination behavior makes
the import entrypoint preferable when other database work is running.

## Cache and reports

The Compose service mounts the repository's ignored `data/` directory:

```text
data/synthetic-building-import/
├── draft/                       # or published/
│   └── <record-id>/
│       ├── .lock
│       └── <checksum>/
│           ├── <filename>.gpkg.zip
│           ├── <filename>.gpkg
│           └── source.json
└── reports/
    └── <record-id>-<scope-hash>.json
```

Metadata is fetched each run. A cached archive is reused only after checksum
verification. Set `SYNTHETIC_REFRESH=true` to force another download. Interrupted
or incorrect downloads never replace a verified cached archive. ZIP extraction
streams exactly one `.gpkg` member into a fixed destination; archive paths are not
used to create directories. No other ZIP contents are extracted.

A shared filesystem lock prevents overlapping cache writes. Database imports use
an advisory transaction lock per output schema. The report is written after commit
and includes eligible/matched counts, unmatched IDs, source checksums, and time.
If report writing fails after commit, the database import remains committed; fix
filesystem permissions and rerun to regenerate the report.

## Expected input

The GeoPackage may contain an attribute-only layer; geometry is not required.

| Fields | Meaning |
| --- | --- |
| `building_uid` | Unique source record identifier, commonly tile + building ID |
| `citygml_id`, `lod2_id` | Source identifiers; `lod2_id` joins InfDB `objectid` |
| `tile_id` | Source tile |
| `p_age_pre1919` | Probability of construction before 1919 |
| `p_age_1919_1948` through `p_age_2011_2019` | Six intermediate construction-period probabilities |
| `p_age_2020_plus` | Probability of construction in 2020 or later |
| `p_heat_gas`, `p_heat_oil_coal` | Heating-carrier probabilities |
| `p_heat_district`, `p_heat_other` | District heating and other individual heating probabilities |

An index on `lod2_id` is recommended for large files. The tool preserves all twelve
probabilities; it does not interpret them as measured attributes or heat demand.
Each probability must be finite and within `[0, 1]`. Each age/heating group must
sum to one within `0.00002`. Missing identifiers, duplicate matched LoD2 IDs, and
duplicate source UIDs within a municipality fail the transaction.

## Scope and matching

Eligible IDs come from `opendata.building_view`, using the current
`infdb-basedata-buildings` filters: selected `gemeindeschluessel`, function codes
starting with `31001_`, excluding garages (`31001_2463`) and water containers
(`31001_2513`), with non-null geometry. Building parts are collapsed to distinct
municipality/objectid pairs before matching so their probabilities are not duplicated.

Unmatched buildings are reported and receive no synthetic row. The tool does not
manufacture predictions, perform spatial matching, or fall back to a different ID.
That allows a residential-only prediction dataset to coexist with nonresidential
buildings in the same municipality.

## Database tables and reruns

The default schema is `synthetic_building_energy`:

- `dataset_versions`: record ID, mode, filename, archive checksum, GeoPackage
  SHA-256, Zenodo host, and first import time.
- `building_probabilities`: `ags`, source identifiers, twelve probabilities,
  `dataset_version_id`, and import time. Primary key: `(ags, building_uid)`;
  unique match key: `(ags, lod2_id)`.

Each successful run replaces the selected municipalities' current probability
snapshot, including removal of stale rows in those regions. Other municipalities
are preserved. Dataset-version metadata is retained; historical prediction rows
are not retained. All staging, validation, provenance, and row replacement occur
in one PostgreSQL transaction. A failed run preserves the previous snapshot.

```sql
SELECT p.ags, p.lod2_id, p.p_age_pre1919, p.p_heat_gas, d.record_id
FROM synthetic_building_energy.building_probabilities p
JOIN synthetic_building_energy.dataset_versions d ON d.id = p.dataset_version_id
WHERE p.ags = '09185149'
LIMIT 10;
```

No foreign key targets the rebuildable `opendata.building_view`. Joins use the
stable source ID rather than a generated database ID.

!!! note "Existing experimental tables"
    A previously hand-loaded table without `ags` and `dataset_version_id` is not
    automatically migrated or deleted. Preserve/rename that table explicitly, or
    set a different `SYNTHETIC_DB_SCHEMA` for the new importer. An incompatible
    table causes a rollback with a clear error.

## Validation and development

Unit tests cover draft/public metadata, authentication boundaries, checksum/cache
failures, archive handling, probability validation, and environment settings:

```bash
python -m unittest discover -s tests/unit -p 'test_synthetic_building_import.py' -v
```

Install the tool dependencies first, or run the tests in its built container.
`SYNTHETIC_TEST_DB=1` enables an additional PostgreSQL test against local Neuburg
source data. It creates a uniquely named test schema and removes it afterward.
The test checks reruns, scope isolation, invalid-data rollback, and duplicate-ID
rollback. It never replaces the configured output schema.

A full live Zenodo draft download needs an owner-authorized token. Fixture tests do
not establish access to a particular draft. No Zenodo credentials are bundled.

## References

- [Zenodo REST API](https://developers.zenodo.org/)
- [InfDB source import](../usage/services/infdb-import.md)
- [Building base-data tool](infdb-basedata-buildings/index.md)
