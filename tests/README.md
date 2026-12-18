## Test Structure
- **unit/**: Unit tests for individual components
- **integration/**: Tests for component interactions
- **e2e/**: End-to-end tests for the application

## Running Tests During Development

To run the test suite locally, first install the project dependencies using the `test` dependency group:

```bash
uv sync --group=test
```

Then activate the virtual environment and run pytest:

```bash
source .venv/bin/activate
pytest
```

To run only a specific subset of tests, pass the corresponding directory:

```bash
pytest tests/unit/
pytest tests/integration/
pytest tests/e2e/
```

To also generate a coverage report:

```bash
pytest --cov=src --cov-report=html
```

The HTML report is written to `htmlcov/index.html`.

## PostGIS SQL tests

Some unit tests run the tools' real SQL files and need a disposable PostGIS server. They are skipped
unless `INFDB_TEST_POSTGIS_DSN` is set:

```bash
docker run -d --rm --name infdb-sqltest -e POSTGRES_PASSWORD=postgres -p 127.0.0.1:55443:5432 postgis/postgis:16-3.4
INFDB_TEST_POSTGIS_DSN=postgresql://postgres:postgres@127.0.0.1:55443/postgres pytest tests/unit
```

The CI job `test` starts such a container itself and sets `INFDB_REQUIRE_DB_TESTS=1`. With that variable,
pytest stops with an error when `INFDB_TEST_POSTGIS_DSN` is missing, so the SQL tests cannot be skipped
unnoticed.

## Automated CI

Tests are executed automatically on every push via the GitLab CI pipeline (see `.gitlab-ci.yml`). The pipeline runs the full test suite, including the PostGIS SQL tests, and publishes a Cobertura coverage report alongside the build artifacts.

### Nightly Per-Commit README + Linear Heat Density Demo (`readme-demo-e2e`)

To catch README or demo breakages automatically on every new commit without slowing down daytime pushes, `.gitlab-ci.yml` defines:

- **`readme-demo-e2e`** (`tests/ci/readme_demo_e2e.sh`): runs a bounded README Quick Start + Linear Heat Density demo (`infdb.sh start --wait`, public `infdb.sh import` for Neuburg a. d. Donau `09185149` and `simulation_year=2023`, `tools/tools.py -p linear`) against a fresh PostgreSQL 18 database and checks SQL row counts and finite physical plausibility invariants (`basedata`, `ro_heat`, `linear_heat_density`). Runs manually on any branch/MR (`when: manual`) or automatically when triggered with `RUN_README_DEMO_E2E=1`, serialized with `readme-install-e2e` via `resource_group: infdb-docker-e2e`.
- **`nightly-readme-demo-dispatch`** (`tests/ci/nightly_readme_dispatch.py`): runs when triggered with `NIGHTLY_README_DISPATCH=1` and triggers `RUN_README_DEMO_E2E=1` once per unique untested commit SHA across `develop`, `main`, open non-draft MRs, and draft MRs updated within the last 7 days (`NIGHTLY_ACTIVE_DRAFT_DAYS=7`, capped at `NIGHTLY_MAX_RUNS=4` per night, retrying a failed SHA at most once via `NIGHTLY_MAX_FAILED_ATTEMPTS=2`).

**One-time GitLab setup (Maintainer — least-privilege recommended):**
1. **Settings → Access Tokens:** create a Project Access Token with scope `read_api` (role *Developer* or *Reporter*) and store it under **Settings → CI/CD → Variables** (masked, protected) as `CI_README_READ_TOKEN`.
2. **Settings → CI/CD → Pipeline trigger tokens:** create a trigger token (owned by a Maintainer so it can trigger protected `develop`/`main` and pass pipeline variables) and store it (masked, protected) as `CI_README_TRIGGER_TOKEN`. *(Alternatively, a single Maintainer `api` token may be stored as `CI_README_DISPATCH_TOKEN`.)*
3. **Build → Pipeline schedules:** create a daily schedule on `develop` (e.g. `0 1 * * *`, `Europe/Berlin`) with variable `NIGHTLY_README_DISPATCH=1`.

### Weekend Deep Soak & Release-Qualification Suite (`weekend-deep-e2e`)

For longer multi-hour integration checks that exceed nightly time budgets, `.gitlab-ci.yml` defines **`weekend-deep-e2e`** (`tests/ci/weekend_deep_e2e.sh`, `timeout: 24h`, serialized via `resource_group: infdb-docker-e2e`, manual on branches/MRs or automatic when `WEEKEND_DEEP_E2E=1`):

1. **Phase 1 — Restricted roles & startup import:** fresh PostgreSQL 18 instance with `SERVICES_POSTGRES_ROLES_ENABLED=true`, `INFDB_IMPORT_ON_START=true`, `SERVICES_POSTGRES_FDW_SCHEMAS=basedata`, running `tools/tools.py -p linear` as the restricted `tool_user` plus negative ACL verification for `tool_user` and `fdw_user`.
2. **Phase 2 — Two-instance FDW & stage promotion:** `infdb-fdw-setup` (`read_only: true` as `fdw_user`) → `scripts/prepare_ags_stage.py` → `scripts/linear_stage_promotion.py promote` → `tools/tools.py -p linear --use-active-stage`.
3. **Phase 3 — Synthetic building import & changelog monotonicity:** `infdb.sh import --synthetic-only` and verification that `public.changelog` stays non-destructive.
4. **Phase 4 — PostgreSQL 17 → PostgreSQL 18 selective TOC restore drill:** disposable PG17 backup (`pg_dump -Fc`) restored into a fresh PG18 instance using the exact TOC procedure documented in `docs/mkdocs/docs/usage/services/infdb-db.md`, verifying FKs, sequence state, and `030_init-roles.sh`.
5. **Phase 5 — Multi-AGS scale run with data-quality checks:** runs `WEEKEND_PRIMARY_AGS` (default `09185149`), then imports and runs every AGS of the federal state `WEEKEND_STATE` (default `09` = Bavaria) with `SILENT_CHECKS=on`. With `WEEKEND_STATE=""` it runs only the primary AGS plus `WEEKEND_EXTRA_AGS` (default `09780139`, set empty to skip) instead, which is much faster. The checks of each tool decide whether the data is plausible. An AGS that fails does not stop the others; the job fails at the end.

**Optional GitLab weekly schedule:** create a weekly schedule on `develop` (e.g. `0 2 * * 6`, `Europe/Berlin`) with variable `WEEKEND_DEEP_E2E=1` (and optionally `WEEKEND_PHASES=1,2,3,4,5` or `WEEKEND_EXTRA_AGS=...`).
