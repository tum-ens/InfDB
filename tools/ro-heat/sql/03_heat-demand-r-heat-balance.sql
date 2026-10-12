DO $$
DECLARE
    v_changelog_id BIGINT;
BEGIN
-- create a new changelog id and store it in a variable for later reference in the insert statements
SELECT public.fn_begin_changelog('{tool_name}', 'no comment', session_user::TEXT, '{ags}', '{process_id}') INTO v_changelog_id;

INSERT INTO {output_schema}.annual_heating_demand (building_objectid, "heating:demand[kWh]", pmax, changelog_id)
    SELECT
        bldrc.building_objectid,
        -- Hourly balance [W]: parallel envelope/ventilation losses minus gains.
        -- Keep the original aggregation when both optional terms are zero.
        ROUND((CASE WHEN COALESCE(hb.ventilation, 0) = 0 AND COALESCE(hb.internal_gains, 0) = 0 THEN
            (count(ts.value)*1/bldrc.resistance)*({temp_in} - avg({heating_temperature}))/1000
        ELSE
            sum(GREATEST(({temp_in} - ({heating_temperature})) * (1/bldrc.resistance + hb.ventilation)
                         - hb.internal_gains, 0.0))/1000
        END)::numeric, {output_decimal_places}) AS "heating:demand[kWh]",
        ROUND((CASE WHEN COALESCE(hb.ventilation, 0) = 0 AND COALESCE(hb.internal_gains, 0) = 0 THEN
            max(({temp_in} - ({heating_temperature}))/bldrc.resistance)
        ELSE
            max(GREATEST(({temp_in} - ({heating_temperature})) * (1/bldrc.resistance + hb.ventilation)
                         - hb.internal_gains, 0.0))
        END)::numeric, {output_decimal_places}) AS pmax,
        v_changelog_id
    FROM
        {output_schema}.buildings_rc AS bldrc
    JOIN {output_schema}.temp_heat_balance_{ags} AS hb
        ON bldrc.building_objectid = hb.building_objectid
    JOIN
        {basedata_schema}.bld2ts
        ON bldrc.building_objectid = {basedata_schema}.bld2ts.bld_objectid
    JOIN
        {opendata_schema}.openmeteo_ts_data AS ts
        ON {basedata_schema}.bld2ts.ts_metadata_id = ts.ts_metadata_id
    {heating_season_join}
    JOIN {opendata_schema}.openmeteo_ts_metadata
        ON ts.ts_metadata_id = {opendata_schema}.openmeteo_ts_metadata.id
    JOIN {basedata_schema}.buildings
        ON bldrc.building_objectid = {basedata_schema}.buildings.objectid
    WHERE
        {temp_in} > ts.value AND    -- constraint of upper equation (Tin > Tout) for all time steps
        {opendata_schema}.openmeteo_ts_metadata.name = 'openmeteo_hourly_temperature_2m'
        AND ts.time  >= '{start_time}'
        AND ts.time <  '{end_time}'
        AND {basedata_schema}.buildings.gemeindeschluessel LIKE '{ags}'
    GROUP BY bldrc.building_objectid, bldrc.resistance, hb.ventilation, hb.internal_gains
ON CONFLICT (building_objectid)
DO UPDATE SET
    "heating:demand[kWh]" = EXCLUDED."heating:demand[kWh]",
    pmax = EXCLUDED.pmax,
    changelog_id = EXCLUDED.changelog_id;

DROP TABLE {output_schema}.temp_heat_balance_{ags};

END;
$$;
