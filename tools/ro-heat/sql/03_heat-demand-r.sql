DO $$
DECLARE
    v_changelog_id BIGINT;
BEGIN
-- create a new changelog id and store it in a variable for later reference in the insert statements
SELECT public.fn_begin_changelog('{tool_name}', 'no comment', session_user::TEXT, '{ags}', '{process_id}') INTO v_changelog_id;

INSERT INTO {output_schema}.annual_heating_demand (building_objectid, "heating:demand[kWh]", pmax, changelog_id)
    -- Pre-aggregate hourly weather temperatures per ts_metadata_id before joining to buildings:
    -- since building resistance R is constant over time,
    --   sum(Tin - T) / R / 1000
    --   and max((Tin - T) / R) == (CASE WHEN R < 0 THEN min(Tin - T) ELSE max(Tin - T) END) / R
    -- are algebraically identical to the per-building hourly join while scanning each weather
    -- time series once per grid cell instead of once per building.
    WITH target_buildings AS (
        SELECT
            bldrc.building_objectid,
            bldrc.resistance,
            b2t.ts_metadata_id
        FROM {output_schema}.buildings_rc AS bldrc
        JOIN {input_schema}.buildings AS b
            ON bldrc.building_objectid = b.objectid
        JOIN {input_schema}.bld2ts AS b2t
            ON bldrc.building_objectid = b2t.bld_objectid
        JOIN {opendata_schema}.openmeteo_ts_metadata AS meta
            ON b2t.ts_metadata_id = meta.id
        WHERE
            meta.name = 'openmeteo_hourly_temperature_2m'
            AND b.gemeindeschluessel LIKE '{ags}'
    ),
    needed_ts AS MATERIALIZED (
        SELECT DISTINCT ts_metadata_id
        FROM target_buildings
    ),
    weather_agg AS MATERIALIZED (
        SELECT
            ts.ts_metadata_id,
            -- simplified heat demand equation (6.4) in Patrick's phd thesis, summed over the heating hours
            -- (Tin > Tout and inside the heating season). The FILTER keeps buildings without heating hours,
            -- so a rerun overwrites their previous result with 0 instead of keeping it.
            sum({temp_in} - ts.value) FILTER (WHERE {temp_in} > ts.value AND {heating_season}) AS hdd_sum,
            max({temp_in} - ts.value) FILTER (WHERE {temp_in} > ts.value AND {heating_season}) AS hdd_max,
            min({temp_in} - ts.value) FILTER (WHERE {temp_in} > ts.value AND {heating_season}) AS hdd_min
        FROM {opendata_schema}.openmeteo_ts_data AS ts
        JOIN needed_ts AS nt
            ON ts.ts_metadata_id = nt.ts_metadata_id
        WHERE
            ts.time >= '{start_time}'
            AND ts.time < '{end_time}'
        GROUP BY ts.ts_metadata_id
    )
    SELECT
        tb.building_objectid,
        COALESCE(sum(wa.hdd_sum) / tb.resistance / 1000, 0) AS "heating:demand[kWh]",
        COALESCE(
            CASE
                WHEN tb.resistance < 0 THEN min(wa.hdd_min)
                ELSE max(wa.hdd_max)
            END / tb.resistance,
            0
        ) AS pmax,
        v_changelog_id
    FROM target_buildings AS tb
    JOIN weather_agg AS wa
        ON tb.ts_metadata_id = wa.ts_metadata_id
    GROUP BY tb.building_objectid, tb.resistance
ON CONFLICT (building_objectid)
DO UPDATE SET
    "heating:demand[kWh]" = EXCLUDED."heating:demand[kWh]",
    pmax = EXCLUDED.pmax,
    changelog_id = EXCLUDED.changelog_id;

END;
$$;
