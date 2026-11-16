-- Foreign server variants on the target. Each variant imports the same two source tables
-- into its own schema f_<variant>.
--   def       postgres_fdw defaults (the setup on develop before server_options)
--   fetch     fetch_size 10000 only
--   gis       extensions 'postgis' only
--   gisfetch  both (the default of infdb_fdw_setup.py)
DO $$
DECLARE v record;
BEGIN
  FOR v IN SELECT * FROM (VALUES
     ('def',      ''),
     ('fetch',    ', fetch_size ''10000'''),
     ('gis',      ', extensions ''postgis'''),
     ('gisfetch', ', fetch_size ''10000'', extensions ''postgis''')) t(n, o)
  LOOP
    EXECUTE format('DROP SERVER IF EXISTS s_%s CASCADE', v.n);
    EXECUTE format('CREATE SERVER s_%s FOREIGN DATA WRAPPER postgres_fdw OPTIONS (host ''fdwb-src'', port ''5432'', dbname ''bench''%s)', v.n, v.o);
    EXECUTE format('CREATE USER MAPPING FOR CURRENT_USER SERVER s_%s OPTIONS (user ''postgres'', password ''bench'')', v.n);
    EXECUTE format('DROP SCHEMA IF EXISTS f_%s CASCADE; CREATE SCHEMA f_%s', v.n, v.n);
    EXECUTE format('IMPORT FOREIGN SCHEMA opendata LIMIT TO (building_view, bkg_vg5000_gem) FROM SERVER s_%s INTO f_%s', v.n, v.n);
  END LOOP;
END $$;
