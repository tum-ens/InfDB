CREATE TABLE IF NOT EXISTS {output_schema}.buildings_5r1c
(
    building_objectid TEXT PRIMARY KEY,
    Htr_is DOUBLE PRECISION,
    Htr_ms DOUBLE PRECISION,
    Htr_w DOUBLE PRECISION,
    Htr_em DOUBLE PRECISION,
    Cm DOUBLE PRECISION,
    Am DOUBLE PRECISION,
    Atot DOUBLE PRECISION
);

INSERT INTO {output_schema}.buildings_5r1c (building_objectid,
                                            Htr_is,
                                            Htr_ms,
                                            Htr_w,
                                            Htr_em,
                                            Cm,
                                            Am,
                                            Atot)
SELECT building_objectid,
       Htr_is,
       Htr_ms,
       Htr_w,
       Htr_em,
       Cm,
       Am,
       Atot
FROM {output_schema}.temp_buildings_5r1c_{ags}
ON CONFLICT (building_objectid)
DO UPDATE SET Htr_is = EXCLUDED.Htr_is,
Htr_ms = EXCLUDED.Htr_ms,
Htr_w = EXCLUDED.Htr_w,
Htr_em = EXCLUDED.Htr_em,
Cm = EXCLUDED.Cm,
Am = EXCLUDED.Am,
Atot = EXCLUDED.Atot;

DROP table {output_schema}.temp_buildings_5r1c_{ags};