-- Create heat demand to building mapping table.
-- The heat_demand_neuburg table already contains normalized zip_code, city, street,
-- house_number and house_number_suffix columns.
-- building_lod2 has only one house_number column, so suffixes like 38c are split here.
-- One heat demand row can match multiple building objects; in that case, we create
-- one output row per matched building object.

DROP TABLE IF EXISTS {output_schema}.{heat_demand_table}2bld;

CREATE TABLE {output_schema}.{heat_demand_table}2bld AS
WITH heat_demand AS (
    SELECT
        id AS heat_demand_id,
        year,
        zip_code,
        city,
        street,
        house_number,
        house_number_suffix
    FROM {output_schema}.{heat_demand_table}
    WHERE city IS NOT NULL
      AND street IS NOT NULL
      AND house_number IS NOT NULL
),
normalized_heat_demand AS (
    SELECT
        h.*,
        ARRAY(
            SELECT
                lower(trim(hn.value)) || '|' || lower(trim(COALESCE(hs.value, '')))
            FROM unnest(string_to_array(h.house_number, ',')) WITH ORDINALITY AS hn(value, ord)
            LEFT JOIN unnest(string_to_array(COALESCE(h.house_number_suffix, ''), ',')) WITH ORDINALITY AS hs(value, ord)
                ON hn.ord = hs.ord
        ) AS house_number_parts
    FROM heat_demand h
),
lod2_parts AS (
    SELECT
        b.objectid,
        b.city,
        b.street,
        part.ord,
        substring(trim(part.value) FROM '^([0-9]+)') AS house_number_part,
        lower(
            trim(
                COALESCE(
                    substring(trim(part.value) FROM '^[0-9]+\s*([A-Za-z]+)$'),
                    ''
                )
            )
        ) AS house_number_suffix_part
    FROM {input_schema}.building_lod2 b
    CROSS JOIN LATERAL unnest(string_to_array(b.house_number, ',')) WITH ORDINALITY AS part(value, ord)
    WHERE b.city IS NOT NULL
      AND b.street IS NOT NULL
      AND b.house_number IS NOT NULL
      AND substring(trim(part.value) FROM '^([0-9]+)') IS NOT NULL
),
normalized_lod2 AS (
    SELECT
        objectid,
        city,
        street,
        string_agg(house_number_part, ',' ORDER BY ord) AS house_number,
        CASE
            WHEN bool_or(house_number_suffix_part <> '')
                THEN string_agg(house_number_suffix_part, ',' ORDER BY ord)
            ELSE NULL
        END AS house_number_suffix,
        ARRAY(
            SELECT
                lower(trim(lp.house_number_part)) || '|' || lower(trim(lp.house_number_suffix_part))
            FROM lod2_parts lp
            WHERE lp.objectid = lod2_parts.objectid
            ORDER BY lp.ord
        ) AS house_number_parts
    FROM lod2_parts
    GROUP BY objectid, city, street
)
SELECT
    h.heat_demand_id,
    h.year,
    b.objectid AS building_objectid,
    h.zip_code,
    h.city,
    h.street,
    b.house_number,
    b.house_number_suffix
FROM normalized_heat_demand h
JOIN normalized_lod2 b
    ON (
        lower(trim(h.city)) = lower(trim(b.city))
        OR (
            lower(trim(h.city)) = 'neuburg an der donau'
            AND lower(trim(b.city)) = 'neuburg a.d.donau'
        )
    )
   AND lower(trim(h.street)) = lower(trim(b.street))
   AND b.house_number_parts <@ h.house_number_parts;

CREATE INDEX IF NOT EXISTS {heat_demand_table}2bld_heat_demand_id_idx
    ON {output_schema}.{heat_demand_table}2bld (heat_demand_id);

CREATE INDEX IF NOT EXISTS {heat_demand_table}2bld_building_objectid_idx
    ON {output_schema}.{heat_demand_table}2bld (building_objectid);

CREATE INDEX IF NOT EXISTS {heat_demand_table}2bld_year_idx
    ON {output_schema}.{heat_demand_table}2bld (year);

CREATE INDEX IF NOT EXISTS {heat_demand_table}2bld_address_idx
    ON {output_schema}.{heat_demand_table}2bld (city, street, house_number, house_number_suffix);