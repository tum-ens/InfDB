# Linear heat density FDW benchmark

The benchmark compares the complete `linear` profile with local building
inputs and with the same inputs exposed through `postgres_fdw`.

## Run

Configure `basedata_fdw` in InfDB using the existing FDW setup, then run:

```bash
uv run python scripts/linear_heat_density_benchmark.py \
  --ags 09162000 --db-port 54329 --db-name infdb_dest --db-user <username> \
  --db-password --runs 5 --warmup 1
```

The tool containers select the input schema through `INFDB_BUILDINGS_SCHEMA`.
`--db-port` defaults to `54329` and is passed to the host-side runner and each
tool container; set it explicitly when using a different published port.
`--db-name` defaults to `infdb_dest` for the destination database on that port.
Set `--db-user` to the account created in that database.
`--db-password` prompts without echoing the value. You can also pass a value
directly, but the prompt form avoids putting the password in shell history.
The command writes `benchmark.json`, `benchmark.csv`, and one log per run.
Use `--command` to run through another Compose or orchestration command.

Validate outputs after both modes complete:

```bash
uv run python scripts/linear_heat_density_validate.py \
  --dsn 'host=localhost port=54328 dbname=infdb user=infdb_user' \
  --local-schema linear_heat_density_local \
  --fdw-schema linear_heat_density_fdw
```

Capture planner and pushdown evidence with
`scripts/linear_heat_density_explain.sql`. Keep the source snapshot, AGS,
configuration, Git commit, database versions, row counts, and network topology
with the benchmark result directory. Repeat the benchmark for small, medium,
and large AGSs after the representative workload passes validation.
