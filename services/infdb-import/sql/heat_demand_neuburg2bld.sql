-- Create heat demand to building mapping table.
-- The address from heat_demand_neuburg is split into zip_code, city, street and house_number.
-- For now, only exact street and house_number matches against opendata.building_lod2 are used.

DROP TABLE IF EXISTS {output_schema}.heat_demand_neuburg2bld;

CREATE TABLE {output_schema}.heat_demand_neuburg2bld AS
WITH parsed_heat_demand AS (
    SELECT
        id AS heat_demand_id,
        year,

        substring(address FROM '^([0-9]{{5}})') AS zip_code,

        trim(
            substring(address FROM '^[0-9]{{5}}\s+([^,]+),')
        ) AS city,

        trim(
            regexp_replace(
                substring(address FROM ',\s*(.+)$'),
                '\s+[0-9].*$',
                ''
            )
        ) AS street,

        trim(
            substring(
                substring(address FROM ',\s*(.+)$')
                FROM '\s+([0-9].*)$'
            )
        ) AS house_number

    FROM {output_schema}.{heat_demand_table}
    WHERE address IS NOT NULL
)
SELECT
    h.heat_demand_id,
    h.year,
    b.objectid AS building_objectid,
    h.zip_code,
    h.city,
    h.street,
    h.house_number
FROM parsed_heat_demand h
JOIN {input_schema}.building_lod2 b
    ON (
        lower(trim(h.city)) = lower(trim(b.city))
        OR (
            lower(trim(h.city)) = 'neuburg an der donau'
            AND lower(trim(b.city)) = 'neuburg a.d.donau'
        )
    )
   AND lower(trim(h.street)) = lower(trim(b.street))
   AND lower(trim(h.house_number)) = lower(trim(b.house_number))
WHERE h.city IS NOT NULL
  AND h.street IS NOT NULL
  AND h.house_number IS NOT NULL
  AND b.city IS NOT NULL
  AND b.street IS NOT NULL
  AND b.house_number IS NOT NULL;

CREATE INDEX IF NOT EXISTS heat_demand_neuburg2bld_heat_demand_id_idx
    ON {output_schema}.heat_demand_neuburg2bld (heat_demand_id);

CREATE INDEX IF NOT EXISTS heat_demand_neuburg2bld_building_objectid_idx
    ON {output_schema}.heat_demand_neuburg2bld (building_objectid);

CREATE INDEX IF NOT EXISTS heat_demand_neuburg2bld_year_idx
    ON {output_schema}.heat_demand_neuburg2bld (year);

CREATE INDEX IF NOT EXISTS heat_demand_neuburg2bld_address_idx
    ON {output_schema}.heat_demand_neuburg2bld (city, street, house_number);