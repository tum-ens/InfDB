"""Real PostgreSQL/PostGIS regressions for mixed-use promotion and schema upgrades."""

import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
SQL_DIR = ROOT / "tools/infdb-basedata-buildings/sql/buildings_sql"


def source(name):
    if os.environ.get("INFDB_MIXED_SQL_BASELINE") == "1":
        return subprocess.check_output(
            ["git", "show", f"HEAD:tools/infdb-basedata-buildings/sql/buildings_sql/{name}"],
            cwd=ROOT,
            text=True,
        )
    return (SQL_DIR / name).read_text()


@pytest.fixture
def query():
    container = os.environ.get("INFDB_MIXED_USE_TEST_CONTAINER")
    if not container:
        pytest.skip("requires the isolated mixed-use PostgreSQL test container")

    def execute(sql):
        result = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                container,
                "psql",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-qAt",
                "-F",
                "|",
                "-U",
                "postgres",
                "-d",
                "mixed_ci",
            ],
            input=sql,
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip().splitlines()

    return execute


def mixed_sql(status="active", quota=False, indicators=("osm_nonresidential",), osm=False):
    values = {
        "input_schema": "mixed_inputs",
        "EPSG": 25832,
        "mu_status": status,
        "mu_non_residential_indicators": ", ".join(repr(flag) for flag in indicators),
        "mu_max_false_positive_rate": 0.01,
        "mu_pedestrian_buffer_m": 25,
        "mu_commercial_floors_pedestrian": 2,
        "mu_commercial_floors_default": 1,
        "mu_min_residential_share": 0.2,
        "mu_max_residential_share": 0.8,
    }
    for name in (
        "osm",
        "poi",
        "landuse",
        "pedestrian",
        "osm_amenity_polygon",
        "osm_landuse_polygon",
        "osm_infrastructure_polygon",
        "osm_poi_point",
        "osm_amenity_point",
        "osm_leisure_point",
        "osm_infrastructure_point",
    ):
        values[f"mu_{name}_available"] = "false"
    values["mu_osm_available"] = str(osm).lower()
    values["mu_zensus_2011_100m_gebaeude_art_available"] = str(quota).lower()
    return source("06_z_fill_mixed_use.sql").format(**values)


def fixture_sql():
    return """
    CREATE EXTENSION IF NOT EXISTS postgis;
    CREATE SCHEMA IF NOT EXISTS mixed_inputs;
    CREATE TEMP TABLE temp_buildings (
        id int, objectid text, building_use text, building_use_id text,
        floor_area double precision, floor_number int, height double precision,
        geom geometry(Polygon, 25832), centroid geometry(Point, 25832),
        residential_floor_area double precision, nonresidential_floor_area double precision,
        mix_rule text, mix_exclusion_reason text
    );
    INSERT INTO temp_buildings(id,objectid,building_use,building_use_id,floor_area,floor_number,height,geom,centroid)
    VALUES (1,'unknown','Unknown','31001_9998',100,3,9,
            ST_MakeEnvelope(10,10,20,20,25832), ST_SetSRID(ST_Point(15,15),25832)),
           (2,'residential','Residential','31001_1000',100,2,6,
            ST_MakeEnvelope(30,10,40,20,25832), ST_SetSRID(ST_Point(35,15),25832)),
           (3,'commercial','Commercial','31001_2000',100,2,6,
            ST_MakeEnvelope(50,10,60,20,25832), ST_SetSRID(ST_Point(55,15),25832)),
           (4,'single-floor','Unknown','31001_9998',100,1,3,
            ST_MakeEnvelope(70,10,80,20,25832), ST_SetSRID(ST_Point(75,15),25832));
    CREATE TEMP TABLE temp_buildings_grid_100m AS
    SELECT 1 AS id, 50 AS x_mp, 50 AS y_mp, ST_MakeEnvelope(0,0,100,100,25832) AS geom;
    DROP TABLE IF EXISTS mixed_inputs.zensus_2011_100m_gebaeude_art;
    CREATE TABLE mixed_inputs.zensus_2011_100m_gebaeude_art
    (x_mp_100m int, y_mp_100m int, sonstige_gebaeude_mit_wohnraum int);
    INSERT INTO mixed_inputs.zensus_2011_100m_gebaeude_art VALUES (50,50,2);
    """


def test_missing_optional_evidence_preserves_area_sum_and_single_floor(query):
    rows = query(
        fixture_sql()
        + mixed_sql()
        + """
        SELECT objectid,building_use,round(residential_floor_area::numeric,2),
               round(nonresidential_floor_area::numeric,2),
               residential_floor_area + nonresidential_floor_area = floor_area * floor_number
        FROM temp_buildings ORDER BY id;
    """
    )
    assert rows == [
        "unknown|Mixed|200.00|100.00|t",
        "residential|Residential|200.00|0.00|t",
        "commercial|Commercial|0.00|200.00|t",
        "single-floor|Unknown|0.00|100.00|t",
    ]


def test_disabled_promotion_ignores_even_an_available_census_quota(query):
    rows = query(
        fixture_sql()
        + mixed_sql(status="not-active", quota=True)
        + """
        SELECT objectid,building_use FROM temp_buildings ORDER BY id;
    """
    )
    assert rows == [
        "unknown|Unknown",
        "residential|Residential",
        "commercial|Commercial",
        "single-floor|Unknown",
    ]


def test_active_quota_is_repeatable_and_does_not_promote_single_floor(query):
    sql = (
        fixture_sql()
        + mixed_sql(quota=True)
        + """
        SELECT objectid,building_use FROM temp_buildings ORDER BY id;
    """
    )
    first, second = query(sql), query(sql)
    assert first == second
    assert sum(row.endswith("|Mixed") for row in first) == 2
    assert first[-1] == "single-floor|Unknown"


def test_existing_schema_is_upgraded_without_removing_data_and_reruns(query):
    init = source("00_initalization.sql").format(
        output_schema="mixed_upgrade",
        input_schema="mixed_upgrade_inputs",
        EPSG=25832,
    )
    setup = """
    CREATE EXTENSION IF NOT EXISTS postgis;
    CREATE TABLE IF NOT EXISTS public.changelog (id bigint PRIMARY KEY);
    CREATE SCHEMA IF NOT EXISTS mixed_upgrade_inputs;
    CREATE TABLE IF NOT EXISTS mixed_upgrade_inputs.building_surface
    (building_objectid text, objectclass_id int, surface_type text, area double precision, gemeindeschluessel text);
    DROP SCHEMA IF EXISTS mixed_upgrade CASCADE;
    """
    query(setup + init)
    query("""
        INSERT INTO mixed_upgrade.buildings(objectid,building_use,building_use_id,gemeindeschluessel)
        VALUES ('retained','Residential','31001_1000','09185149');
        ALTER TABLE mixed_upgrade.buildings DROP COLUMN residential_floor_area,
            DROP COLUMN nonresidential_floor_area, DROP COLUMN mix_rule, DROP COLUMN mix_exclusion_reason;
    """)
    rows = query(
        init
        + init
        + """
        SELECT count(*) FROM information_schema.columns WHERE table_schema='mixed_upgrade' AND table_name='buildings'
          AND column_name IN ('residential_floor_area','nonresidential_floor_area','mix_rule','mix_exclusion_reason');
        SELECT objectid FROM mixed_upgrade.buildings;
    """
    )
    assert rows == ["4", "retained"]


@pytest.mark.parametrize("indicators,expected", [(("osm_nonresidential",), "Unknown"), ((), "Mixed")])
def test_only_configured_exclusions_block_promotion(query, indicators, expected):
    evidence = """
    DROP TABLE IF EXISTS mixed_inputs.osm_building_polygon;
    CREATE TABLE mixed_inputs.osm_building_polygon(osm_subtype text, geom geometry(Polygon,25832));
    INSERT INTO mixed_inputs.osm_building_polygon
    VALUES ('office', ST_MakeEnvelope(10,10,20,20,25832));
    """
    rows = query(
        fixture_sql()
        + evidence
        + mixed_sql(indicators=indicators, osm=True)
        + "SELECT building_use FROM temp_buildings WHERE objectid='unknown';"
    )
    assert rows == [expected]


def allocation_fixture(population, average=2):
    return (
        fixture_sql()
        + f"""
        ALTER TABLE temp_buildings ADD COLUMN occupants int, ADD COLUMN households int;
        ALTER TABLE temp_buildings_grid_100m ADD COLUMN einwohner int,
            ADD COLUMN durchschnhhgroesse double precision;
        UPDATE temp_buildings_grid_100m SET einwohner={population}, durchschnhhgroesse={average};
        UPDATE temp_buildings SET building_use='Residential' WHERE id IN (1,2,3);
    """
    )


@pytest.mark.parametrize("population", [0, 1, 2, 5, 17])
def test_population_total_is_conserved_for_residential_and_mixed_stock(query, population):
    # Three eligible buildings in the cell, even when fewer residents than buildings exist.
    rows = query(
        allocation_fixture(population)
        + mixed_sql(quota=True)
        + source("07_fill_occupants.sql")
        + """
        SELECT sum(occupants),count(*) FILTER (WHERE occupants < 0),
               count(*) FILTER (WHERE building_use='Mixed' AND occupants IS NOT NULL)
        FROM temp_buildings;
        SELECT occupants IS NULL FROM temp_buildings WHERE id=4;
        """
    )
    assert rows == [f"{population}|0|2", "t"]


def test_rounding_ties_are_repeatable_after_input_order_changes(query):
    sql = allocation_fixture(1) + mixed_sql() + source("07_fill_occupants.sql")
    output = "SELECT objectid,occupants FROM temp_buildings WHERE id IN (1,2,3) ORDER BY objectid;"
    first = query(sql + output)
    reordered = (
        allocation_fixture(1)
        + """
        CREATE TEMP TABLE reordered AS SELECT * FROM temp_buildings ORDER BY id DESC;
        TRUNCATE temp_buildings;
        INSERT INTO temp_buildings SELECT * FROM reordered;
    """
        + mixed_sql()
        + source("07_fill_occupants.sql")
        + output
    )
    assert first == query(reordered)
    assert sum(int(row.split("|")[1]) for row in first) == 1


def test_empty_population_produces_zero_households(query):
    rows = query(
        allocation_fixture(0)
        + mixed_sql()
        + source("07_fill_occupants.sql")
        + source("08_fill_households.sql")
        + "SELECT sum(occupants),sum(households) FROM temp_buildings;"
    )
    assert rows == ["0|0"]


def test_missing_population_does_not_invent_occupants_or_households(query):
    rows = query(
        allocation_fixture("NULL")
        + mixed_sql()
        + source("07_fill_occupants.sql")
        + source("08_fill_households.sql")
        + "SELECT count(*) FILTER(WHERE occupants IS NOT NULL OR households IS NOT NULL) FROM temp_buildings;"
    )
    assert rows == ["0"]


def test_zero_household_size_does_not_divide_by_zero(query):
    rows = query(
        allocation_fixture(9, average=0)
        + mixed_sql()
        + source("07_fill_occupants.sql")
        + source("08_fill_households.sql")
        + "SELECT sum(occupants),count(*) FILTER(WHERE households IS NOT NULL) FROM temp_buildings;"
    )
    assert rows == ["9|0"]


def test_population_cells_without_eligible_area_are_reported(query):
    rows = query(
        allocation_fixture(9)
        + "UPDATE temp_buildings SET building_use='Commercial';"
        + mixed_sql()
        + source("07_fill_occupants.sql")
        + """
        SELECT census_occupants,assigned_occupants,residential_candidates,status
        FROM temp_building_population_balance;
        SELECT count(*) FILTER(WHERE occupants IS NOT NULL) FROM temp_buildings;
        """
    )
    assert rows == ["9|0|0|no_eligible_residential_area", "0"]


def test_missing_population_is_reported_separately_from_empty_population(query):
    rows = query(
        allocation_fixture("NULL")
        + mixed_sql()
        + source("07_fill_occupants.sql")
        + "SELECT assigned_occupants,status FROM temp_building_population_balance;"
    )
    assert rows == ["0|missing_population"]
