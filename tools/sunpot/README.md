# Setup Solar Potential Analysis
The instructions on how to use the tool can be found [here](https://advanced-gis-for-ee.netlify.app/software-lab-2/solar-potential-analysis)

## Credentials
Copy `config-sunpot.yml.template` to `config-sunpot.yml` and enter your own LRZ GitLab user and a personal access
token with `read_registry` scope. `config-sunpot.yml` and the generated `.env` are ignored by git; never commit them.
`python generate-env.py` logs in to the registry and writes `.env`.

Known gap: `exporter.py`, `importer.py` and the `Dockerfile` still import `src/core`, which no longer exists in this
repository, so the export-and-import step does not run yet.

## Sunpot configuration
`sunpot-core` reads `tools/sunpot/sunpotConfig.xml`, mounted read-only to `/sunpotConfig.xml`. Edit the parameters
there. Database host, name, user and password come from the command line (`CITYDBV4_*` in `.env`), not from the XML.
Earlier versions mounted `src/services/sunpot/sunpotConfig.xml`, which no longer exists; Docker then created an empty
directory there and the core failed with "Premature end of file". You can delete that leftover directory. A failing
core run now stops the Compose run before texturing.

```bash
docker login gitlab.lrz.de:5005 --username <lrz-user> --password-stdin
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

## Migrating Solar Potential Calculations to CityDB v5 from CityDB v4
Currently solar potential calculations only run for CityDB v4.
Normally we load LOD2 data with `loaders` we have. You can check under `services/loader` directory for this.
We are using bind mounts, and once we download any file through `loader` we also have the data in the base project path.
So, in order to make Solar Potential Calculations, those LOD2 data is being inserted into CityDB v4 via Importer/Exporter tool.

Then Solarpotential calculations are executed and `sunpot` schema created.
At this step we run `export-and-import` service that has been developped under `src/services/sunpot`.
This service downloads data into csv, then loads those csvs to CityDB v5.

In order to test this, you have to be in the project base directory.
You should have CityDB v5 already running on your machine via `loader`.

Then you can run:
```bash
  docker compose -f tools/sunpot/docker-compose.yml --profile sunpot up --build
```

Services would run sequentially once CityDB v4 is ready.
