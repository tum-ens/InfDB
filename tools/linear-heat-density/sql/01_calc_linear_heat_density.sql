DO $$
DECLARE
    v_changelog_id BIGINT;
BEGIN

-- create a new changelog id and store it in a variable for later reference in the insert statements
SELECT public.fn_begin_changelog('{tool_name}', 'no comment', session_user::TEXT, '{ags}', '{process_id}') INTO v_changelog_id;

-- Serialize concurrent reruns for the same output table and AGS so an overlapping
-- worker cannot interleave DELETE and INSERT and leave stale rows behind.
PERFORM pg_advisory_xact_lock(hashtext('{output_schema}.{output_table}'), hashtext('{ags}'));

-- Replace this AGS's rows instead of only upserting them, so segments that no
-- longer exist (e.g. re-segmented streets with new IDs) do not stay behind.
-- The DO block is one transaction: readers see the old or the new rows.
DELETE FROM {output_schema}.{output_table} WHERE gemeindeschluessel = '{ags}';

-- Pre-calculate street lengths to avoid repeated ST_Length calls
WITH street_lengths AS (
    -- Get all streets that intersect with the specified municipality (AGS)
    SELECT
        {streets_id_expr} AS street_id,
        s.{streets_geom} AS geom,
        s.length_geo AS street_length
    FROM
        {streets_schema}.{streets_table} AS s
    WHERE
        s.ags = '{ags}' AND s.klasse <> 'connection_line'
),
-- Aggregate heat demand for each street from connected buildings
street_heat_demand AS (
    SELECT
        bts.{buildings_to_streets_ways_id_column} as street_id,
        SUM(h.{heat_demand_column}) AS total_heat_demand
    FROM
        {buildings_to_streets_schema}.{buildings_to_streets_table} AS bts
    JOIN
        {heat_demand_schema}.{heat_demand_table} AS h
    ON
        bts.{buildings_to_streets_building_id_column}::text = {heat_demand_id_expr}
    WHERE bts.gemeindeschluessel = '{ags}'
    GROUP BY
        bts.{buildings_to_streets_ways_id_column}
)
-- Insert or update records with calculated linear heat density.
-- linear_heat_density is a generated alias (#138) and is not written.
INSERT INTO {output_schema}.{output_table} (
    street_id, geom, total_heat_demand, street_length,
    linear_heat_density_residential, gemeindeschluessel, changelog_id
)
SELECT
    sl.street_id,
    sl.geom,
    COALESCE(shd.total_heat_demand, 0),
    sl.street_length,
    -- Calculate linear heat density (heat demand per meter of street)
    CASE WHEN sl.street_length > 0
        THEN COALESCE(shd.total_heat_demand, 0) / sl.street_length
        ELSE 0 END,
    '{ags}',
    v_changelog_id

FROM
    street_lengths AS sl
LEFT JOIN
    street_heat_demand AS shd ON sl.street_id = shd.street_id
ON CONFLICT (street_id) DO UPDATE SET
    geom = EXCLUDED.geom,
    total_heat_demand = EXCLUDED.total_heat_demand,
    street_length = EXCLUDED.street_length,
    linear_heat_density_residential = EXCLUDED.linear_heat_density_residential,
    gemeindeschluessel = EXCLUDED.gemeindeschluessel,
    changelog_id = EXCLUDED.changelog_id;

END;
$$;
