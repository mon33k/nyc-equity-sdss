"""
GTECH 732 Lab 12 — PostGIS to GitHub Pages Static Build Bridge
Exports pruned 5-decimal GeoJSON snapshots from `nyc_sdss` as read-only `sdss_reader`.
"""
import json
import os
import psycopg2

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "docs", "data")
os.makedirs(DATA_DIR, exist_ok=True)

CORRIDORS = {
    "lex_south": (-73.9642, 40.7681, -73.9754, 40.7518),
    "lex_north": (-73.9754, 40.7518, -73.9642, 40.7681),
    "qboro_lic": (-73.9642, 40.7681, -73.9455, 40.7471),
}

conn = psycopg2.connect(
    host=os.getenv("PGHOST", "127.0.0.1"),
    port=int(os.getenv("PGPORT", "5432")),
    dbname=os.getenv("PGDATABASE", "nyc_sdss"),
    user=os.getenv("PGUSER", "sdss_reader"),
    # no password here: psycopg2 reads it from ~/.pgpass, so it never reaches GitHub
)

try:
    with conn.cursor() as cur:
        # 1. Export pruned base residential NTAs with standardized sub-criteria (f_transit, f_ada, f_parks)
        cur.execute("""
            SELECT jsonb_build_object(
                'type', 'FeatureCollection',
                'features', COALESCE(jsonb_agg(
                    jsonb_build_object(
                        'type', 'Feature',
                        'geometry', ST_AsGeoJSON(
                            ST_Multi(ST_Transform(ST_SimplifyPreserveTopology(geom, 40), 4326)), 5
                        )::jsonb,
                        'properties', jsonb_build_object(
                            'nta2020', nta2020,
                            'neighborhood', neighborhood,
                            'borough', borough,
                            'stations_per_sqmi', stations_per_sqmi,
                            'pct_ada_nearby', pct_ada_nearby,
                            'pct_parkland', pct_parkland,
                            'f_transit', ROUND(f_transit::numeric, 6),
                            'f_ada', ROUND(f_ada::numeric, 6),
                            'f_parks', ROUND(f_parks::numeric, 6)
                        )
                    )
                ), '[]'::jsonb)
            )
            FROM sdss_api.mv_nta_equity_base;
        """)
        nta_fc = cur.fetchone()[0]
        nta_out = os.path.join(DATA_DIR, "nyc_nta_base.geojson")
        with open(nta_out, "w", encoding="utf-8") as f:
            json.dump(nta_fc, f, separators=(",", ":"))

        # 2. Export 5-minute emergency isochrone
        cur.execute("""
            SELECT jsonb_build_object(
                'type', 'Feature',
                'geometry', ST_AsGeoJSON(geom, 5)::jsonb,
                'properties', jsonb_build_object(
                    'nodes', reachable_intersections,
                    'sq_mi', area_sq_mi
                )
            )
            FROM sdss_api.v_hunter_5min_isochrone;
        """)
        iso_feat = cur.fetchone()[0]
        iso_out = os.path.join(DATA_DIR, "isochrone_5min.geojson")
        with open(iso_out, "w", encoding="utf-8") as f:
            json.dump(iso_feat, f, separators=(",", ":"))

        # 3. Export pre-computed pgRouting scenarios (normal + Lexington closed for all 3 corridors)
        routes_bundle = {}
        for key, (lon1, lat1, lon2, lat2) in CORRIDORS.items():
            for close_lex in (False, True):
                cur.execute("""
                    SELECT
                        COUNT(*) AS segments,
                        COALESCE(MAX(total_sec), 0) AS total_sec,
                        COALESCE(ARRAY_AGG(DISTINCT street_name), ARRAY[]::TEXT[]) AS streets,
                        jsonb_build_object(
                            'type', 'FeatureCollection',
                            'features', COALESCE(jsonb_agg(
                                jsonb_build_object(
                                    'type', 'Feature',
                                    'geometry', ST_AsGeoJSON(geom, 5)::jsonb,
                                    'properties', jsonb_build_object(
                                        'seq', seq, 'street', street_name, 'total_sec', total_sec
                                    )
                                ) ORDER BY seq
                            ), '[]'::jsonb)
                        )
                    FROM sdss_api.fn_route_nyc(%s, %s, %s, %s, %s);
                """, (lon1, lat1, lon2, lat2, close_lex))
                segs, total_sec, streets, gj = cur.fetchone()
                routes_bundle[f"{key}_{str(close_lex).lower()}"] = {
                    "segments": int(segs),
                    "total_sec": float(total_sec),
                    "close_lex": close_lex,
                    "streets": streets,
                    "geojson": gj,
                }

        rt_out = os.path.join(DATA_DIR, "routes_scenarios.json")
        with open(rt_out, "w", encoding="utf-8") as f:
            json.dump(routes_bundle, f, separators=(",", ":"))
finally:
    conn.close()

for path in (nta_out, iso_out, rt_out):
    print(f"Exported {os.path.basename(path):24s} -> {os.path.getsize(path) / 1024:6.1f} KB")
