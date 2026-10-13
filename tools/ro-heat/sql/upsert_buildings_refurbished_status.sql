DO $$
DECLARE
    v_changelog_id BIGINT;
BEGIN

-- create a new changelog id and store it in a variable for later reference in the insert statements
SELECT public.fn_begin_changelog('{tool_name}', 'no comment', session_user::TEXT, '{ags}', '{process_id}') INTO v_changelog_id;

INSERT INTO {output_schema}.buildings_refurbished_status (
    building_objectid,
    floor_area,
    floor_number,
    building_type,
    construction_year,
    wall_area,
    roof_area,
    window_area,
    outer_wall,
    rooftop,
    "window",
    changelog_id
)
SELECT building_objectid,
    ROUND(floor_area::numeric, {output_decimal_places}),
    floor_number,
    building_type,
    construction_year,
    ROUND(wall_area::numeric, {output_decimal_places}),
    ROUND(roof_area::numeric, {output_decimal_places}),
    ROUND(window_area::numeric, {output_decimal_places}),
    outer_wall,
    rooftop,
    "window",
    v_changelog_id
FROM {output_schema}.temp_buildings_refurbished_status_{ags}
ON CONFLICT (building_objectid)
DO UPDATE SET floor_area = EXCLUDED.floor_area,
floor_number = EXCLUDED.floor_number,
building_type = EXCLUDED.building_type,
construction_year = EXCLUDED.construction_year,
wall_area = EXCLUDED.wall_area,
roof_area = EXCLUDED.roof_area,
window_area = EXCLUDED.window_area,
outer_wall = EXCLUDED.outer_wall,
rooftop = EXCLUDED.rooftop,
"window" = EXCLUDED."window",
changelog_id = EXCLUDED.changelog_id;

DROP table {output_schema}.temp_buildings_refurbished_status_{ags};

END;
$$;
