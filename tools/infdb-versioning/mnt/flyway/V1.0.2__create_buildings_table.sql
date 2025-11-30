CREATE TABLE IF NOT EXISTS basedata.buildings
(
    id                bigint PRIMARY KEY,
    feature_id        integer,
    objectid          text UNIQUE NOT NULL,
    height            double precision,
    floor_area        double precision,
    floor_number      int,
    building_use      text NOT NULL,
    building_use_id   text NOT NULL,
    building_type     text,
    occupants         int,
    households        int,
    construction_year text,
    postcode          int,
    address_street_id bigint,
    street            text,
    house_number      text,
    geom              geometry(MultiPolygon, 25832),
    centroid          geometry(Point, 25832)
);

CREATE INDEX IF NOT EXISTS building_geom_idx ON basedata.buildings USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_building_type_check ON basedata.buildings (id, building_type, building_use);
