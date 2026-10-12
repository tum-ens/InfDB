# Setup Solar Potential Analysis
The instructions on how to use the tool can be found [here](https://advanced-gis-for-ee.netlify.app/software-lab-2/solar-potential-analysis)

## Local credential files

Copy `tools/sunpot/config-sunpot.yml.template` to
`tools/sunpot/config-sunpot.yml` and fill in your own registry account and
password locally. The local YAML and generated `.env` are ignored by Git.
The registry password must be a valid token for your own account.
`tools/sunpot/.env.template` documents the required environment variables.

```bash
cp tools/sunpot/config-sunpot.yml.template tools/sunpot/config-sunpot.yml
```

Before using an old checkout, revoke any credentials previously committed in
its Sunpot `.env` at the issuing registry account and replace them locally.
Removing a current file does not remove credentials from existing Git history.

## Upgrading existing installations: CityDB v4 password

`CITYDBV4_PASSWORD` is now required by the environment generator, Compose and
the exporter. The YAML template no longer supplies a default password.

1. Before regenerating `tools/sunpot/.env`, keep a private backup and check that
   its `CITYDBV4_PASSWORD` still authenticates as the configured `CITYDBV4_USER`
   against the existing CityDB v4 database. Copy that same password into
   `tools/sunpot/config-sunpot.yml` as a quoted YAML string; preserve the existing
   database, user and host settings. Do not commit populated credential files.
2. Run the generator from the repository root in a Python environment with the
   dependencies of `src/infdb_package/pyproject.toml` installed:

   ```bash
   PYTHONPATH=src/infdb_package python tools/sunpot/generate-env.py \
     --import-config configs/config-infdb-import.yml \
     --data-dir /absolute/path/to/infdb-data \
     --sunset-dir sunset
   ```

   Supply your active importer YAML and the host data directory mounted as
   `../data` in the importer. The generator uses the current
   `infdb-import.sources.lod2.path.gml` key and resolves YAML placeholders with
   `InfdbConfig`. Relative GML paths are relative to `--data-dir`; absolute GML
   paths are used directly. The resulting `GML_DIR` is made relative to the
   repository root for the existing Compose mount `../../${GML_DIR}:/data`.
   Pass the existing relative `SUNSET_DIR` value from your working `.env` with
   `--sunset-dir` (replace the example `sunset` accordingly). Compose continues
   to mount it from `tools/${SUNSET_DIR}` to `/app/${SUNSET_DIR}`. Keep the
   exporter/importer CSV directory consistent with this container path.
   The old `base.base_sunset_dir` setting has no current importer equivalent.
   Credentials default to `tools/sunpot/config-sunpot.yml`, output to
   `tools/sunpot/.env`; override them with `--config` and `--output` if needed.
   It requires a nonempty YAML string and does not read the old `.env` as a
   fallback. A missing password aborts generation before modifying `.env`.
   A working existing `.env` can still be used without regeneration.
3. Ensure your Compose invocation loads the Sunpot environment explicitly,
   for example with `docker compose --env-file tools/sunpot/.env
   -f tools/sunpot/docker-compose.yml --profile sunpot up --build` from the
   repository root. Preserve your deployment's existing project name and volume
   selection. Check for an exported `CITYDBV4_PASSWORD` in the invoking shell:
   it overrides the env-file value and must match the database password.
   For a manual exporter invocation, supply the same password in its process
   environment or the `.env` loaded by `load_dotenv()`.

For an initialized `citydb_data_v4` volume, changing `CITYDBV4_PASSWORD` (mapped
to `POSTGRES_PASSWORD`) does not change the stored PostgreSQL role password;
see the [PostgreSQL image documentation](https://hub.docker.com/_/postgres).
Keep the working password during the upgrade. To rotate it later, back up the
database, stop the Sunpot consumers, change the configured role's password in
an authenticated PostgreSQL administrator session, then update YAML, regenerate
`.env` and update any exported/manual environments before restarting all
consumers. Verify authentication with the new password. Do not delete or
reinitialize the database volume to satisfy the new password requirement.

```bash
docker login gitlab.lrz.de:5005 --username YOUR_REGISTRY_USER
docker pull gitlab.lrz.de:5005/sunpot/sunpot-core
```

The following parts are copied from the instructions above.
## Core Computations
```bash
docker run -i -t --rm --net=host --name sunpot-core \
  -v sunpotConfig.xml:/config/sunpotConfig.xml \
  gitlab.lrz.de:5005/sunpot/sunpot-core \
  -r -h localhost -p 1235 -d citydb -u postgres -pw need \
  /config/sunpotConfig.xml
```
## Texturing
```bash
docker run -i -t --net=host --name sunpot-tex \
 gitlab.lrz.de:5005/sunpot/sunpot-texture \
 -h localhost -p 1235 -d citydb -u postgres -pw need -y
```

## Upgrading the Sunpot XML configuration
Before the first run after upgrading, check whether you previously created your own
`src/services/sunpot/sunpotConfig.xml`. Compose now reads only
`tools/sunpot/sunpotConfig.xml`, mounted read-only at `/sunpotConfig.xml`.
An old custom XML is no longer loaded automatically; the bundled XML uses
`SUN-year` 2024. Generating `.env` does not transfer XML parameters.

If you have an old custom XML, run this from the repository root to validate and
back it up outside the repository (requires Python 3):

```bash
python3 - <<'PY'
from pathlib import Path
import shutil
import tempfile
import xml.etree.ElementTree as ET

legacy = Path('src/services/sunpot/sunpotConfig.xml')
if not legacy.is_file() or legacy.stat().st_size == 0:
    raise SystemExit('Old configuration is not a non-empty XML file; stop and inspect it.')
ET.parse(legacy)
backup = Path(tempfile.mkdtemp(prefix='sunpot-config-backup-')) / 'sunpotConfig.xml'
shutil.copy2(legacy, backup)
print(f'Backup: {backup}')
PY
```

Keep the printed backup in a durable location outside the repository. If validation
fails, stop here. A directory at the old path may have been created by the former
bind mount; it is not an XML configuration to migrate. If you never had a custom
XML, review the bundled configuration directly.

Compare the old XML with the active file:

```bash
diff -u src/services/sunpot/sunpotConfig.xml tools/sunpot/sunpotConfig.xml
```

`diff` exit status 1 means differences were found. Manually transfer the intended
parameters into `tools/sunpot/sunpotConfig.xml`, including the simulation year and
its matching leap-year setting. Review all differences before replacing the entire
file. Validate the edited file before running Compose:

```bash
python3 -c 'import xml.etree.ElementTree as ET; ET.parse("tools/sunpot/sunpotConfig.xml")'
```

This checks XML well-formedness, not compatibility with the Sunpot image. Keep
existing CityDB v4/v5 volumes; the mount correction requires no volume reset.
Recompute results only after deliberately reviewing the calculation parameters.

## Migrating Solar Potential Calculations to CityDB v5 from CityDB v4
Currently solar potential calculations only run for CityDB v4.
Normally we load LOD2 data with `loaders` we have. You can check under `services/loader` directory for this.
We are using bind mounts, and once we download any file through `loader` we also have the data in the base project path.
So, in order to make Solar Potential Calculations, those LOD2 data is being inserted into CityDB v4 via Importer/Exporter tool.

Then Solarpotential calculations are executed and `sunpot` schema created.
At this step we run `export-and-import` service that has been developped under `tools/sunpot`.
This service downloads data into csv, then loads those csvs to CityDB v5.

In order to test this, you have to be in the project base directory.
You should have CityDB v5 already running on your machine via `loader`.

After reviewing the XML configuration above and checking `tools/sunpot/.env`,
the Compose invocation from the repository root is:
```bash
docker compose --env-file tools/sunpot/.env -f tools/sunpot/docker-compose.yml --profile sunpot up --build
```

The profile activates the Sunpot services, and the explicit environment file
supplies their settings. Services would run sequentially once CityDB v4 is ready;
dependent stages stop if the Core process exits with a failure status.

The v4-to-v5 export stage still needs updating: its Dockerfile references removed
`src/core`, `src/services/sunpot` and `requirements_loader.txt`, and its Compose
build paths are outdated. The command above points to the current Compose file;
the complete `up --build` workflow requires those export-stage repairs first.
