DO $$
DECLARE
    v_changelog_id BIGINT;
BEGIN
    SELECT public.fn_begin_changelog('{tool_name}', 'EnTiSe annual heating summary', session_user::TEXT, '{ags}', '{process_id}')
    INTO v_changelog_id;

INSERT INTO {output_schema}.entise_summary (
    building_objectid,
    "heating:demand[Wh]",
    "heating:load_max[W]",
    "cooling:demand[Wh]",
    "cooling:load_max[W]"
)
SELECT
    building_objectid,
    ROUND("heating:demand[Wh]"::numeric, {output_decimal_places}),
    ROUND("heating:load_max[W]"::numeric, {output_decimal_places}),
    ROUND("cooling:demand[Wh]"::numeric, {output_decimal_places}),
    ROUND("cooling:load_max[W]"::numeric, {output_decimal_places})
FROM {output_schema}.temp_entise_summary_{ags}
ON CONFLICT (building_objectid)
DO UPDATE SET "heating:demand[Wh]" = EXCLUDED."heating:demand[Wh]",
"heating:load_max[W]" = EXCLUDED."heating:load_max[W]",
"cooling:demand[Wh]" = EXCLUDED."cooling:demand[Wh]",
"cooling:load_max[W]" = EXCLUDED."cooling:load_max[W]";

-- Publish the same calculation to the common interface consumed by
-- linear-heat-density. EnTiSe integrates energy in Wh; LHD requires kWh.
-- Peak power is already in W and must not be divided by 1000.
INSERT INTO {output_schema}.annual_heating_demand (
    building_objectid, "heating:demand[kWh]", pmax, changelog_id
)
SELECT
    building_objectid,
    "heating:demand[Wh]" / 1000.0,
    "heating:load_max[W]",
    v_changelog_id
FROM {output_schema}.temp_entise_summary_{ags}
ON CONFLICT (building_objectid) DO UPDATE SET
    "heating:demand[kWh]" = EXCLUDED."heating:demand[kWh]",
    pmax = EXCLUDED.pmax,
    changelog_id = EXCLUDED.changelog_id;

DROP TABLE {output_schema}.temp_entise_summary_{ags};
END;
$$;
