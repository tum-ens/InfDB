DO $$
DECLARE
    v_changelog_id BIGINT;
BEGIN
-- create a new changelog id and store it in a variable for later reference in the insert statements
SELECT public.fn_begin_changelog('{tool_name}', 'no comment', session_user::TEXT, '{ags}', '{process_id}') INTO v_changelog_id;

INSERT INTO {output_schema}.annual_heating_demand (building_objectid, "heating:demand[kWh]", pmax, changelog_id)
    SELECT
        bldrc.building_objectid,
        -- simplified heat demand equation (6.4) in Patrick's phd thesis
        ROUND(((count(ts.value)*1/bldrc.resistance)*({temp_in} - avg({heating_temperature}))/1000)::numeric,
              {output_decimal_places}) AS "heating:demand[kWh]",
        ROUND(max(({temp_in} - ({heating_temperature}))/bldrc.resistance)::numeric, {output_decimal_places}) AS pmax,
        v_changelog_id
    FROM
        {output_schema}.buildings_rc AS bldrc
    JOIN
        {basedata_schema}.bld2ts AS bt
        ON bldrc.building_objectid = bt.bld_objectid
    JOIN
        {opendata_schema}.openmeteo_ts_data AS ts
        ON bt.ts_metadata_id = ts.ts_metadata_id
    {heating_season_join}
    JOIN {opendata_schema}.openmeteo_ts_metadata
        ON ts.ts_metadata_id = {opendata_schema}.openmeteo_ts_metadata.id
    JOIN {basedata_schema}.buildings AS b
        ON bldrc.building_objectid = b.objectid
    WHERE
        {temp_in} > ts.value AND    -- constraint of upper equation (Tin > Tout) for all time steps
        {opendata_schema}.openmeteo_ts_metadata.name = 'openmeteo_hourly_temperature_2m'
        AND ts.time  >= '{start_time}'
        AND ts.time <  '{end_time}'
        AND b.gemeindeschluessel LIKE '{ags}'
    GROUP BY bldrc.building_objectid, bldrc.resistance
ON CONFLICT (building_objectid)
DO UPDATE SET
    "heating:demand[kWh]" = EXCLUDED."heating:demand[kWh]",
    pmax = EXCLUDED.pmax,
    changelog_id = EXCLUDED.changelog_id;

END;
$$;
