# Remix CI fixes, 13 October 2026

Baseline: style/ruff-green, 058efe32 (stacked A–E remix). All reproduction,
code changes and tests were performed on infdb-gitlab-runner in
/home/infdb-admin/infdb-ci-debug-2026-10-13/stack.

The original test job passed 18 tests and skipped 10 conditional integration/E2E
cases. It failed only when the GitLab artifact endpoint returned HTTP 500
three times. Retry job 3766300 passed, including artifact upload; the server's
internal failure cause is unknown without GitLab server logs.

Changes:
- Upgrade importer python-dotenv from 1.0.1 to 1.2.4; minimum 1.2.2 addresses
  CVE-2026-28684 (set_key/unset_key symlink overwrite fallback).
  https://github.com/theskumar/python-dotenv/security/advisories/GHSA-mf9w-mj56-hr94
- Validate HTTP(S) for postal-code downloads and set a timeout.
- Use psql argument arrays and an explicit pipefail raster pipeline rather than
  five unnecessary shell=True calls. Quote the raster target at the shell boundary.
- Correct optional database/config annotations and supported filesystem paths.
- Fix Construction.from_U_value's invalid DataFrame .yt attribute; preserve
  its numeric film coefficients using scalar lookup.
- Install actual FastAPI/Psycopg3 dependencies for the existing typechecks,
  with an updated root lockfile. BeautifulSoup has no typing marker; its existing
  importer utility needs a targeted missing-stub override.
- Check the single Compose !reset file with the custom-tag syntax hook; keep
  ordinary YAML checks active.
- Apply the existing trailing-whitespace/end-of-file hooks. Convert the UTF16-LE
  tests README losslessly to UTF8 so the EOF hook cannot corrupt its byte pairing.
  These mechanical changes include vendored SQL/docs; no GitHub workflow logic
  was added or changed.

Runner verification:
- pytest + coverage + JUnit: 18 passed, 10 conditional skips.
- All nine existing mypy invocations passed (root, tests, API projects, Buildings,
  Ways, Heat and LHD).
- Ruff check/format and every pre-commit hook passed.
- Bandit at the existing medium profile: zero medium/high findings.
- Safety must still be verified by the authenticated GitLab job.

Logs beside the checkout: stack-tests-final.log, stack-mypy-second.log,
stack-mypy-last.log, stack-bandit.log, stack-lint-last.log.
No deployment, merge, existing database mutation, global scanner-ignore expansion
or new GitHub CI was performed.

Actual GitLab pipeline 941489 on d469bc70 passed tests/artifact upload, Ruff,
typechecks and Safety. Only pre-commit failed: the diagnostic git snapshot had
omitted already-tracked compose.yml/.env aliases because their names match
.gitignore. The original-history checkout reproduces all 15 EOF/whitespace
changes; the follow-up commit includes them. No settings or scanner rules change.
