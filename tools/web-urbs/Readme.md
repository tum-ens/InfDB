# web-urbs

Exports an aggregated hourly heat-demand JSON input file for [web-urbs](https://urbs.readthedocs.io/) from InfDB for a single municipality (`AGS`).

## Prerequisites

- InfDB database populated with BKG municipality data (`opendata.bkg_vg5000_gem`) and building base data (`basedata.buildings`).
- `tools/ro-heat` executed with an EnTiSe timeseries method (`method: 1R1C` or `method: 1R0C`) and `storage.store_timeseries: true` so `ro_heat.entise_ts_data` and `ro_heat.entise_ts_metadata` contain `ro_heat_heating_load` hourly series for the configured `period`. (The default `ro-heat` mode `1R0C_internal` does not populate `entise_ts_data`.)

## Configuration

Edit `configs/config-web-urbs.yml` to adjust:
- `data.input` schemas/tables/columns
- `data.period` (`start` inclusive, `end` exclusive; naive timestamps are treated as UTC; optional `fill-missing-hours: 0.0` if missing hours should be zero-filled instead of failing)
- `data.output` target path and filename (written under `data/`, does not write any database tables)
- `urbs` global/site/commodity parameters

## Usage

Run via `tools.py` or Docker Compose (requires `AGS` set in `.env` or passed via environment):

```bash
uv run python3 tools/tools.py -t web-urbs -a 09184120
# Or directly via Docker Compose (passing the root .env file):
AGS=09184120 docker compose --env-file .env -f tools/compose.yml --profile web-urbs up web-urbs
```

## License

Licensed under the repository-wide Apache License 2.0 (see root `LICENSE`).
