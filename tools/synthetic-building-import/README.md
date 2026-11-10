# Synthetic building probability importer

Download a published public Zenodo dataset, verify its checksum, and
import age/heating probabilities for the existing InfDB municipality scope.

Configure `SYNTHETIC_ZENODO_*` in the ignored root `.env`, then run from the
repository root:

```bash
bash infdb.sh import --synthetic
# Or reuse already imported BKG/LoD2 source data:
bash infdb.sh import --synthetic-only
```

Downloads and reports live under `data/synthetic-building-import/`. The default
output is `synthetic_building_energy.building_probabilities`, with source provenance
in `synthetic_building_energy.dataset_versions`. Imports replace only selected
municipalities in a transaction.

To apply the probabilities, set `BUILDINGS_CONSTRUCTION_YEAR_SOURCE=synthetic` in
`.env`, then run the existing `infdb-basedata-buildings` tool. It samples construction
periods from building-level probabilities and retains census fallback for unmatched
buildings. The default remains census-only; heating-system assignment is unchanged.

See the [complete guide](../../docs/mkdocs/docs/tools/synthetic-building-import.md)
for configuration, public downloads, scope, schema, caching, reruns, and tests.

No Zenodo API token is needed. See the [fresh Neuburg setup](../../docs/mkdocs/docs/tools/neuburg-fresh-setup.md).
