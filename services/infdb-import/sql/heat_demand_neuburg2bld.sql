-- Create heat demand to building mapping table.
-- The heat_demand_neuburg table already contains normalized zip_code, city, street,
-- house_number and house_number_suffix columns.
--
-- building_lod2 has only one house_number column, so suffixes like 38c are split here:
--   38c   -> house_number = 38, suffix = c
--   1,1a  -> house_number = 1,1, suffix = ,a
--
-- Matching rules:
-- 1) City is matched exactly, except "Neuburg an der Donau" is accepted as
--    "Neuburg a.d.Donau" from LoD2.
--
-- 2) Street is matched exactly, but LoD2 street suffixes / variants are also accepted.
--    Example: heat street "Bahnhofstraße" matches LoD2 street "Bahnhofstraße B".
--    Example: heat street "Schlesierstraße" matches LoD2 street "Schlesier Straße 171/".
--    Example: heat street "Grünau" matches LoD2 street "Grünauer Straße".
--
-- 3) A LoD2 building matches when all of its normalized house-number parts are contained
--    in the heat demand house-number parts.
--    Example: heat 6,8,10,12 matches LoD2 6,8 and LoD2 10,12.
--
-- 4) A heat demand house-number set also matches a LoD2 building if all distinct LoD2
--    base house numbers are contained in the heat demand base house numbers.
--    Example: heat 1 matches LoD2 1,1a.
--    Example: heat 51,53 matches LoD2 51,51a,51b,53,53a,53b.
--
-- 5) A heat demand base house number does not match a LoD2 building with additional
--    different base house numbers.
--    Example: heat 13 does not match LoD2 13,15.
--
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

        -- Street key for special LoD2 street variants.
        -- Example: "Schlesierstraße" -> "schlesierstraße".
        regexp_replace(lower(trim(h.street)), '\s+', '', 'g') AS street_key,

        ARRAY(
            SELECT
                lower(trim(hn.value)) || '|' || lower(trim(COALESCE(hs.value, '')))
            FROM unnest(string_to_array(h.house_number, ',')) WITH ORDINALITY AS hn(value, ord)
            LEFT JOIN unnest(string_to_array(COALESCE(h.house_number_suffix, ''), ',')) WITH ORDINALITY AS hs(value, ord)
                ON hn.ord = hs.ord
        ) AS house_number_parts,

        ARRAY(
            SELECT
                lower(trim(hn.value))
            FROM unnest(string_to_array(h.house_number, ',')) WITH ORDINALITY AS hn(value, ord)
        ) AS house_number_base_parts

    FROM heat_demand h
),

lod2_parts AS (
    SELECT
        b.objectid,
        b.city,
        b.street,

        -- Street key for special LoD2 street variants.
        -- Example: "Schlesier Straße 171/" -> "schlesierstraße".
        regexp_replace(
            lower(
                trim(
                    regexp_replace(b.street, '\s+[0-9]+/\s*$', '')
                )
            ),
            '\s+',
            '',
            'g'
        ) AS street_key,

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
        street_key,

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
        ) AS house_number_parts,

        ARRAY(
            SELECT
                lower(trim(lp.house_number_part))
            FROM lod2_parts lp
            WHERE lp.objectid = lod2_parts.objectid
            ORDER BY lp.ord
        ) AS house_number_base_parts,

        ARRAY(
            SELECT DISTINCT
                lower(trim(lp.house_number_part))
            FROM lod2_parts lp
            WHERE lp.objectid = lod2_parts.objectid
        ) AS distinct_house_number_base_parts

    FROM lod2_parts
    GROUP BY objectid, city, street, street_key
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
   AND (
        lower(trim(h.street)) = lower(trim(b.street))
        OR lower(trim(b.street)) LIKE lower(trim(h.street)) || ' %'
        OR h.street_key = b.street_key
        OR (
            lower(trim(h.street)) = 'grünau'
            AND lower(trim(b.street)) = 'grünauer straße'
        )
   )
   AND (
        b.house_number_parts <@ h.house_number_parts
        OR b.distinct_house_number_base_parts <@ h.house_number_base_parts
   );

CREATE INDEX IF NOT EXISTS {heat_demand_table}2bld_heat_demand_id_idx
    ON {output_schema}.{heat_demand_table}2bld (heat_demand_id);

CREATE INDEX IF NOT EXISTS {heat_demand_table}2bld_building_objectid_idx
    ON {output_schema}.{heat_demand_table}2bld (building_objectid);

CREATE INDEX IF NOT EXISTS {heat_demand_table}2bld_year_idx
    ON {output_schema}.{heat_demand_table}2bld (year);

CREATE INDEX IF NOT EXISTS {heat_demand_table}2bld_address_idx
    ON {output_schema}.{heat_demand_table}2bld (city, street, house_number, house_number_suffix);