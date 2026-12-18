-- name: building_count
-- tool: infdb-basedata-buildings
-- severity: error
-- description: The municipality has at least one building.
-- threshold: 0
-- owner: simon
SELECT '{ags}' AS gemeindeschluessel, 'no_buildings' AS problem
WHERE NOT EXISTS (
    SELECT 1
    FROM {output_schema}.buildings
    WHERE gemeindeschluessel = '{ags}'
);
