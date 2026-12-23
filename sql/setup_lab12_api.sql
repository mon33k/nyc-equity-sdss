-- 1. Ensure vehicular-only routing graph exists (excludes pedestrian sidewalks/footways)
DO $$
BEGIN
    IF to_regclass('routing.car_ways') IS NULL THEN
        CREATE TABLE routing.car_ways AS
        SELECT w.*
        FROM routing.ways AS w
        JOIN routing.configuration AS c ON w.tag_id = c.tag_id
        WHERE c.tag_value IN (
            'motorway', 'motorway_link', 'trunk', 'trunk_link',
            'primary', 'primary_link', 'secondary', 'secondary_link',
            'tertiary', 'tertiary_link', 'unclassified', 'residential', 'living_street'
        );

        CREATE TABLE routing.car_vertices AS
        SELECT v.*
        FROM routing.ways_vertices_pgr AS v
        WHERE v.id IN (
            SELECT source FROM routing.car_ways
            UNION
            SELECT target FROM routing.car_ways
        );

        CREATE INDEX idx_car_ways_geom  ON routing.car_ways     USING GIST (the_geom);
        CREATE INDEX idx_car_verts_geom ON routing.car_vertices USING GIST (the_geom);
    END IF;
END $$;

ANALYZE routing.car_ways;
ANALYZE routing.car_vertices;
GRANT USAGE ON SCHEMA routing TO sdss_reader;
GRANT SELECT ON routing.car_ways, routing.car_vertices TO sdss_reader;

-- 2. Ensure fn_route_nyc snaps to vehicular car_vertices & routes over car_ways
CREATE OR REPLACE FUNCTION sdss_api.fn_route_nyc(
    lon1 FLOAT8,
    lat1 FLOAT8,
    lon2 FLOAT8,
    lat2 FLOAT8,
    close_lexington BOOLEAN DEFAULT false
)
RETURNS TABLE (
    seq INT,
    street_name TEXT,
    seg_sec NUMERIC,
    total_sec NUMERIC,
    geom geometry(Geometry, 4326)
)
LANGUAGE plpgsql STABLE AS $$
DECLARE
    s_vid BIGINT;
    t_vid BIGINT;
    edges_sql TEXT;
BEGIN
    SELECT id INTO s_vid FROM routing.car_vertices
    ORDER BY the_geom <-> ST_SetSRID(ST_MakePoint(lon1, lat1), 4326) LIMIT 1;

    SELECT id INTO t_vid FROM routing.car_vertices
    ORDER BY the_geom <-> ST_SetSRID(ST_MakePoint(lon2, lat2), 4326) LIMIT 1;

    IF close_lexington THEN
        edges_sql := 'SELECT gid AS id, source, target,
                             CASE WHEN name ILIKE ''%Lexington%'' THEN -1 ELSE cost_s END AS cost,
                             CASE WHEN name ILIKE ''%Lexington%'' THEN -1 ELSE reverse_cost_s END AS reverse_cost
                      FROM routing.car_ways';
    ELSE
        edges_sql := 'SELECT gid AS id, source, target, cost_s AS cost, reverse_cost_s AS reverse_cost
                      FROM routing.car_ways';
    END IF;

    RETURN QUERY
    SELECT
        d.seq,
        COALESCE(w.name, 'Unnamed segment')::TEXT,
        ROUND(d.cost::numeric, 1),
        ROUND(d.agg_cost::numeric, 1),
        w.the_geom
    FROM pgr_dijkstra(edges_sql, s_vid, t_vid, directed := true) AS d
    JOIN routing.car_ways AS w ON d.edge = w.gid
    ORDER BY d.seq;
END;
$$;

-- 3. Multi-Method Parameterized MCDA Function (WLC + Non-Compensatory Fuzzy-AND)
CREATE OR REPLACE FUNCTION sdss_api.fn_score_nyc_mcda(
    w_transit NUMERIC DEFAULT 0.34,
    w_ada     NUMERIC DEFAULT 0.33,
    w_parks   NUMERIC DEFAULT 0.33,
    min_score NUMERIC DEFAULT 0.00,
    method    TEXT    DEFAULT 'wlc'
)
RETURNS TABLE (
    nta2020 TEXT,
    neighborhood TEXT,
    borough TEXT,
    stations_per_sqmi NUMERIC,
    pct_ada_nearby NUMERIC,
    pct_parkland NUMERIC,
    f_transit NUMERIC,
    f_ada NUMERIC,
    f_parks NUMERIC,
    sdss_score NUMERIC,
    boro_rank BIGINT,
    geom_wgs84 geometry(MultiPolygon, 4326)
)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    IF method NOT IN ('wlc', 'fuzzy_and') THEN
        RAISE EXCEPTION 'Invalid MCDA method: % (expected wlc or fuzzy_and)', method;
    END IF;

    IF method = 'wlc' AND ABS((w_transit + w_ada + w_parks) - 1.0) > 0.005 THEN
        RAISE EXCEPTION 'Stakeholder weights must sum to 1.0 (received %)', (w_transit + w_ada + w_parks);
    END IF;

    RETURN QUERY
    WITH scored AS (
        SELECT
            m.nta2020::TEXT,
            m.neighborhood::TEXT,
            m.borough::TEXT,
            m.stations_per_sqmi,
            m.pct_ada_nearby,
            m.pct_parkland,
            ROUND(m.f_transit::numeric, 4) AS ft,
            ROUND(m.f_ada::numeric, 4)     AS fa,
            ROUND(m.f_parks::numeric, 4)   AS fp,
            CASE
                WHEN method = 'fuzzy_and' THEN
                    ROUND(LEAST(m.f_transit, m.f_ada, m.f_parks)::numeric, 4)
                ELSE
                    ROUND((m.f_transit * w_transit + m.f_ada * w_ada + m.f_parks * w_parks)::numeric, 4)
            END AS score,
            ST_Multi(ST_Transform(ST_SimplifyPreserveTopology(m.geom, 40), 4326)) AS g4326
        FROM sdss_api.mv_nta_equity_base AS m
    )
    SELECT
        s.nta2020, s.neighborhood, s.borough,
        s.stations_per_sqmi, s.pct_ada_nearby, s.pct_parkland,
        s.ft, s.fa, s.fp,
        s.score,
        RANK() OVER (PARTITION BY s.borough ORDER BY s.score DESC) AS boro_rank,
        s.g4326
    FROM scored AS s
    WHERE s.score >= min_score
    ORDER BY s.score DESC, s.neighborhood ASC;
END;
$$;

GRANT USAGE ON SCHEMA sdss_api TO sdss_reader;
GRANT SELECT ON sdss_api.mv_nta_equity_base, sdss_api.v_hunter_5min_isochrone TO sdss_reader;
GRANT EXECUTE ON FUNCTION sdss_api.fn_score_nyc_mcda(NUMERIC, NUMERIC, NUMERIC, NUMERIC, TEXT) TO sdss_reader;
GRANT EXECUTE ON FUNCTION sdss_api.fn_route_nyc(FLOAT8, FLOAT8, FLOAT8, FLOAT8, BOOLEAN) TO sdss_reader;
