-- Match the prepared CityDB streets to Basemap roads, retaining original names.
-- temp_street_keys is filled with pyinfdb.address.normalize_street_name by Python.
-- Exact matches within the radius keep priority across all addresses of a building.
-- Fallback is allowed only for one non-null building street key and one road name
-- per key in the AGS input. Repeated segments of that same road name are allowed;
-- distinct long names sharing a short name/key are ambiguous and rejected.
WITH exact_matches AS (
    SELECT ba.building_id, wn.way_id, ST_Distance(ba.centroid, wn.geom) AS distance
    FROM temp_building_addresses ba
    JOIN temp_way_names wn ON ba.street = wn.name OR ba.street = wn.name_kurz
    WHERE ST_DWithin(ba.centroid, wn.geom, 1000)
),
way_keys AS (
    SELECT wn.way_id, wn.geom, k.street_key,
        COALESCE(NULLIF(trim(wn.name), ''), NULLIF(trim(wn.name_kurz), '')) AS road_name
    FROM temp_way_names wn
    JOIN temp_street_keys k ON k.street = wn.name OR k.street = wn.name_kurz
    WHERE k.street_key IS NOT NULL
),
unambiguous_way_keys AS (
    SELECT street_key
    FROM way_keys
    GROUP BY street_key
    HAVING COUNT(DISTINCT road_name) = 1
),
building_keys AS (
    SELECT ba.building_id, ba.centroid, k.street_key
    FROM temp_building_addresses ba
    LEFT JOIN temp_street_keys k ON k.street = ba.street
),
single_street_buildings AS (
    SELECT building_id
    FROM building_keys
    GROUP BY building_id
    HAVING COUNT(street_key) = COUNT(*) AND COUNT(DISTINCT street_key) = 1
),
normalized_matches AS (
    SELECT ba.building_id, wn.way_id, ST_Distance(ba.centroid, wn.geom) AS distance
    FROM building_keys ba
    JOIN single_street_buildings sb ON sb.building_id = ba.building_id
    JOIN unambiguous_way_keys uk ON uk.street_key = ba.street_key
    JOIN way_keys wn ON wn.street_key = ba.street_key
    WHERE ST_DWithin(ba.centroid, wn.geom, 1000)
      AND NOT EXISTS (SELECT 1 FROM exact_matches e WHERE e.building_id = ba.building_id)
),
candidates AS (
    SELECT * FROM exact_matches
    UNION ALL
    SELECT * FROM normalized_matches
),
ranked_matches AS (
    SELECT building_id, way_id,
        ROW_NUMBER() OVER (PARTITION BY building_id ORDER BY distance, way_id) AS choice
    FROM candidates
)
UPDATE {output_schema}.buildings AS b
SET address_street_id = w.way_id
FROM ranked_matches w
WHERE w.choice = 1
  AND b.id = w.building_id
  AND b.gemeindeschluessel = '{ags}'
  AND b.address_street_id IS DISTINCT FROM w.way_id;

DROP TABLE temp_street_keys;
DROP TABLE temp_building_addresses;
DROP TABLE temp_way_names;
