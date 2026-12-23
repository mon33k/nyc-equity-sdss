-- Shows which Lab 11 pieces already exist. Blank "found" = missing.
SELECT needed, to_regclass(needed) AS found
FROM (VALUES
  ('sdss_api.mv_nta_equity_base'),
  ('sdss_api.v_hunter_5min_isochrone'),
  ('routing.ways'),
  ('routing.ways_vertices_pgr'),
  ('routing.configuration')
) AS t(needed);

SELECT rolname AS read_only_user FROM pg_roles WHERE rolname = 'sdss_reader';
SELECT extname, extversion FROM pg_extension WHERE extname IN ('postgis', 'pgrouting');
