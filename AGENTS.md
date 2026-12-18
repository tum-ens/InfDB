# Repository Guidelines for Automated & Human Contributors (`NEED-infdb`)

## 1. Environment & Verification Commands
Run all Python checks via `uv` using the locked test group:

```bash
uv sync --locked --group test
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests scripts
uv run pytest
uv run mkdocs build --strict -f docs/mkdocs/mkdocs.yml --site-dir /tmp/infdb-site
```

Validate `.gitlab-ci.yml` changes against the GitLab CI Lint API (`valid=True`, 0 errors, 0 warnings) before pushing.

## 2. Change Risk Tiers
- **Low:** Docs, comments, pure unit tests. Require green lint, tests, and `mkdocs build --strict`.
- **Medium:** Tool logic, CLI scripts, Compose profiles. Require cross-service contract tests (`test_schema_contracts.py`, `test_compose_matrix.py`, `test_docs_parity.py`) and targeted integration tests.
- **High:** Database roles/ACL (`services/infdb-db/sql/roles.sql`), schema/changelog migrations, FDW/staging pipelines, `.gitlab-ci.yml` routing, and E2E harnesses. Require explicit negative controls (exact SQLSTATE checks, fail-closed tests) and live E2E verification on the target runner.

## 3. Three Database Lifecycle Modes (Always Consider All Three)
Whenever modifying `services/infdb-db/`, SQL schemas, extensions, or roles, verify behavior across:
1. **Fresh `initdb`:** New PostgreSQL 18 volume with 3DCityDB 5.1.4, `pgrouting` in `public`, and `030_init-roles.sh`.
2. **Existing DB upgrade / rerun:** Idempotent rerun of `030_init-roles.sh` on an already-populated database without dropping `public.changelog`.
3. **Selective TOC backup/restore:** `pg_dump -F c` / `pg_restore -L` preserving `public.changelog` rows, `changelog_id_seq`, foreign keys, and restricted role grants.

## 4. Schema & Contract Discipline
- Never rename or drop columns in `basedata.*`, `ro_heat.*`, `linear_heat_density.*`, `opendata.*`, or `public.changelog` without updating all downstream SQLs and `tests/unit/test_schema_contracts.py`.
- Keep `services/infdb-import/src/infdb_fdw_setup.py` (`DEFAULT_REQUIRED_TABLES`) synchronized with `scripts/prepare_ags_stage.py`.
- Never commit secrets, tokens, local absolute paths, or internal hostnames/IPs. Use RFC 5737 (`192.0.2.0/24`) for example IPs in docs and tests.

## 5. Data-Quality Checks
- When you fix a bug in or add a feature to a tool in the `tools/` folder, add a data-quality check to `tools/<tool>/checks/sql/`.
- Follow `docs/mkdocs/docs/tools/dev-container/checks.md` when you write a check.
