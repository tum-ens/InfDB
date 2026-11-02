# Baublock

Creates Baublöcke for a municipality and aggregates building heat demand per block, as
required for the block-based maps of the municipal heat plan (WPG Anlage 2).

## Table of Contents

- [Overview](#overview)
- [Features](#features)
- [Prerequisites](#prerequisites)
- [Configuration](#configuration)
- [Usage](#usage)
- [Output](#output)
- [Limitations](#limitations)
- [Troubleshooting](#troubleshooting)
- [License and Citation](#license-and-citation)
- [Contact](#contact)

## Overview

The WPG defines a Baublock in
[§ 3 Abs. 1 Nr. 1](https://www.gesetze-im-internet.de/wpg/__3.html) as one or more
buildings or properties enclosed by streets, rails or other natural or built boundaries.
[WPG Anlage 2](https://www.gesetze-im-internet.de/wpg/anlage_2.html) requires several
indicators "in Form einer baublockbezogenen Darstellung" (e.g. Wärmeverbrauchsdichte,
predominant building type).

Data providers do not delimit Baublöcke consistently: in NRW and Bavaria the block boundary follows the edge of the street (scenario 1), while in Hesse and Baden-Württemberg it follows the street centre line (scenario 2). The solution proposed below implements scenario 2.

This tool derives Baublöcke from the road network that InfDB already imports, labels them
with settlement land use and assigns the building heat demand of `ro-heat` to the blocks.
Block boundaries follow the street centre line. It provides:
- Block-based heat density maps (MWh/ha·a) for municipal heat planning
- Predominant building type per block

**Use Cases:**
- KWP (Kommunale Wärmeplanung)

## Features

- Block geometry from `basemap.de` road axes and the municipality boundary (`ST_Polygonize`),
  with automatic closing of small gaps at open street ends
- Land-use labelling with `basemap.de` settlement areas (Basis-DLM SIE02); blocks without
  heated land use (forest, fields, traffic islands, …) are marked as removed
- Heat demand, heat density and predominant building type (weighted by heat demand) per block
- One run per AGS; results of other municipalities in the same tables are kept
- Built-in checks: block area = municipality area, heat in blocks + outside blocks = total heat

## Prerequisites

- InfDB instance running with imported open data (`bash infdb.sh import`) including
  `bkg` (VG5000), `basemap` (`verkehrslinie`, `siedlungsflaeche`) and LoD2
- Results of `infdb-basedata-buildings` (`basedata.buildings`) and `ro-heat`
  (`ro_heat.annual_heating_demand`) for the same AGS
- Docker and Docker Compose

## Configuration

The tool is configured via `configs/config-baublock.yml`. Database connection parameters
are taken from the InfDB root `.env`.

**Inputs** (`baublock/inputs`): table and column names of the municipality boundary,
streets, land use, buildings and heat demand. The defaults match the current InfDB import.

**Parameters** (`baublock/parameters`):

| Parameter | Description | Default |
|-----------|-------------|---------|
| `epsg` | Projected CRS; all tolerances are in metres | `25832` |
| `gap_tol_m` | Open street ends closer than this to another street are connected | `3.0` |
| `snap_grid_m` | Coordinate snapping before noding the network | `0.01` |
| `min_area_m2` | Blocks below this area get `flag_small` | `500` |
| `min_compactness` | Blocks below this value (4πA/P²) get `flag_sliver` | `0.15` |
| `min_heated_area_m2` | Minimum heated land-use area for a block to be kept | `100` |
| `road_klasse` | Street classes used as block boundaries | Gemeinde-, Kreis-, Landes-, Bundesstraße, Bundesautobahn |
| `skip_objektart` | Street objects not used (carriageway axes of dual carriageways) | `Fahrbahnachse` |
| `rail_objektart`, `use_rail` | Rail lines as block boundaries | `Bahnstrecke`, `false` |
| `landuse_wohnen`, `landuse_gewerbe` | Land-use classes counted as heated area | Wohnbaufläche, gemischte Nutzung, besondere funktionale Prägung / Industrie und Gewerbe |

## Usage

> **Note:** The tool is currently being tested on Dortmund (AGS `05913000`) only.
> This section will be updated.

Run from the repository root:

```bash
bash tools/tools.sh -t baublock 05913000
```

The SQL scripts in `sql/` are executed in alphabetical order:

| Script | Step |
|---|---|
| `00_initialization.sql` | Create schema and tables, delete previous results of this AGS |
| `01_create_blocks.sql` | Polygonize streets + municipality boundary into blocks, building checks |
| `02_label_landuse.sql` | Land-use areas per block, keep/remove decision |
| `03_heat_per_block.sql` | Heat demand, density and predominant building type per kept block |

At the end, the log shows a summary per AGS and the result of the built-in checks.

## Output

All tables are written to the schema `baublock` and are keyed by `gemeindeschluessel`.

| Table | Description |
|---|---|
| `baublock.blocks` | All blocks: geometry, area, compactness, flags, land-use areas, `keep`, `removal_reason` |
| `baublock.blocks_heat` | Kept blocks: heat demand (MWh/a), heat density (MWh/ha·a, based on the heated land-use area), number of heated buildings per type, predominant building type and its share |
| `baublock.summary` | Key figures of each run |
| `baublock.debug_*` | Street statistics, input lines, gap connectors, buildings outside or split by blocks, heated buildings outside kept blocks |

## Limitations

- Rail lines are not used as boundaries yet (parallel tracks and tram lines in the street
  centre create sliver blocks); tunnels are not handled.
- The VG5000 municipality boundary is generalised; some buildings near the boundary may
  fall outside all blocks (see `debug_bld_unassigned`).
- `ro-heat` covers residential and mixed-use buildings only; heat density in commercial and
  industrial blocks is therefore underestimated.
- Blocks with fewer than five buildings are not aggregated (data protection for publication).

## Troubleshooting

**Issue**: `Environment variable 'SERVICES_POSTGRES_EXPOSED_PORT' is not set`
**Solution**: `compose.yml` must load the root `.env` (`env_file: - ../../.env`).

---

**Issue**: `relation "opendata.basemap_siedlungsflaeche" does not exist`
**Solution**: enable the layer `siedlungsflaeche` for `basemap` in
`configs/config-infdb-import.yml` and run the import again.

---

**Issue**: `blocks` is empty or `heat_total_gwh` is 0
**Solution**: run `infdb-basedata-buildings` and `ro-heat` for the same AGS first.

### Logging

```bash
docker compose -f tools/compose.yml logs baublock
cat tools/baublock/baublock.log
```

## License and Citation

See [LICENSE](LICENSE) for rights and obligations.
See the *Cite this repository* function or [CITATION.cff](CITATION.cff) for citation.

## Contact

Nhat-Anh Pham
TU Dortmund University
Email: nhat-anh.pham@tu-dortmund.de

---

**Part of the InfDB ecosystem**: [https://tum-ens.github.io/InfDB](https://tum-ens.github.io/InfDB)
