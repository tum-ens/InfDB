-- ============================================================
-- 00_initialization.sql
-- Creates the output schema and tables (if missing) and removes the
-- results of the current AGS only. Results of other municipalities
-- stay untouched, so several AGS can be processed one after another
-- or in parallel.
-- ============================================================

CREATE SCHEMA IF NOT EXISTS {output_schema};

-- Baublock geometry, metrics, land-use labels and keep/remove decision
CREATE TABLE IF NOT EXISTS {output_schema}.blocks (
    gemeindeschluessel    text    NOT NULL,
    block_id              integer NOT NULL,
    area_m2               double precision,
    perimeter_m           double precision,
    compactness           double precision,
    n_buildings           integer,
    flag_small            boolean,
    flag_sliver           boolean,
    area_wohnen_m2        double precision,
    area_gewerbe_m2       double precision,
    area_other_landuse_m2 double precision,
    area_heated_m2        double precision,
    dominant_landuse      text,
    dominant_group        text,
    keep                  boolean,
    removal_reason        text,
    geom                  geometry,
    PRIMARY KEY (gemeindeschluessel, block_id)
);
CREATE INDEX IF NOT EXISTS blocks_geom_idx ON {output_schema}.blocks USING gist (geom);

-- Heat demand indicators per kept block (WPG Anlage 2)
CREATE TABLE IF NOT EXISTS {output_schema}.blocks_heat (
    gemeindeschluessel     text    NOT NULL,
    block_id               integer NOT NULL,
    area_m2                double precision,
    area_heated_m2         double precision,
    dominant_landuse       text,
    dominant_group         text,
    n_buildings_heated     integer,
    n_sfh                  integer,
    n_th                   integer,
    n_mfh                  integer,
    n_ab                   integer,
    heat_mwh               double precision,
    heat_density_mwh_ha    double precision,
    dominant_building_type text,
    dominant_type_share    double precision,
    geom                   geometry,
    PRIMARY KEY (gemeindeschluessel, block_id)
);
CREATE INDEX IF NOT EXISTS blocks_heat_geom_idx ON {output_schema}.blocks_heat USING gist (geom);

-- Debug tables (all keyed by gemeindeschluessel)
CREATE TABLE IF NOT EXISTS {output_schema}.debug_line_stats (
    gemeindeschluessel text,
    klasse             text,
    objektart          text,
    used               text,
    n                  bigint,
    km                 numeric
);

CREATE TABLE IF NOT EXISTS {output_schema}.debug_input_lines (
    gemeindeschluessel text,
    line_id            bigint,
    src_id             text,
    klasse             text,
    objektart          text,
    used               text,
    geom               geometry
);

CREATE TABLE IF NOT EXISTS {output_schema}.debug_gap_closers (
    gemeindeschluessel text,
    line_id            bigint,
    target_id          bigint,
    gap_m              numeric,
    geom               geometry
);

CREATE TABLE IF NOT EXISTS {output_schema}.debug_bld_unassigned (
    gemeindeschluessel text,
    objectid           text,
    building_use       text,
    geom               geometry
);

CREATE TABLE IF NOT EXISTS {output_schema}.debug_bld_split (
    gemeindeschluessel text,
    objectid           text,
    n_blocks           bigint,
    block_ids          integer[],
    min_part_m2        numeric,
    geom               geometry
);

CREATE TABLE IF NOT EXISTS {output_schema}.debug_bld_no_block (
    gemeindeschluessel text,
    objectid           text,
    building_type      text,
    heat_kwh           double precision,
    geom               geometry
);

CREATE TABLE IF NOT EXISTS {output_schema}.summary (
    gemeindeschluessel text,
    ord                numeric,
    metric             text,
    value              numeric
);

-- Remove previous results of this AGS only
DELETE FROM {output_schema}.blocks               WHERE gemeindeschluessel = '{ags}';
DELETE FROM {output_schema}.blocks_heat          WHERE gemeindeschluessel = '{ags}';
DELETE FROM {output_schema}.debug_line_stats     WHERE gemeindeschluessel = '{ags}';
DELETE FROM {output_schema}.debug_input_lines    WHERE gemeindeschluessel = '{ags}';
DELETE FROM {output_schema}.debug_gap_closers    WHERE gemeindeschluessel = '{ags}';
DELETE FROM {output_schema}.debug_bld_unassigned WHERE gemeindeschluessel = '{ags}';
DELETE FROM {output_schema}.debug_bld_split      WHERE gemeindeschluessel = '{ags}';
DELETE FROM {output_schema}.debug_bld_no_block   WHERE gemeindeschluessel = '{ags}';
DELETE FROM {output_schema}.summary              WHERE gemeindeschluessel = '{ags}';
