"""
GTECH 732 Lab 12 — Lightweight Decoupled PostGIS/pgRouting Middleware (Flask)
Connects strictly as read-only role `sdss_reader` with bound parameters & try/finally hygiene.
"""
import os
import psycopg2
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DOCS_DIR = os.path.join(BASE_DIR, "docs")

app = Flask(__name__)
# Allow decoupled frontends (e.g., GitHub Pages or separate dev ports) to read /api/*
CORS(app, resources={r"/api/*": {"origins": "*"}})


def get_db_conn():
    """Open a fresh least-privilege PostgreSQL connection per request."""
    return psycopg2.connect(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.getenv("PGDATABASE", "nyc_sdss"),
        user=os.getenv("PGUSER", "sdss_reader"),
        # no password here: psycopg2 reads it from ~/.pgpass, so it never reaches GitHub
        options="-c statement_timeout=8000",
    )


# --- Serve the Single-Page Leaflet Dashboard Locally (Same-Origin) ---
@app.route("/", methods=["GET"])
def serve_index():
    return send_from_directory(DOCS_DIR, "index.html")


@app.route("/data/<path:filename>", methods=["GET"])
def serve_static_data(filename):
    return send_from_directory(os.path.join(DOCS_DIR, "data"), filename)


# --- Endpoint 1: Health & Mode Detection ---
@app.route("/api/health", methods=["GET"])
def api_health():
    conn = get_db_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_user, current_database();")
            db_user, db_name = cur.fetchone()
        return jsonify({"status": "ok", "mode": "live_flask", "user": db_user, "db": db_name}), 200
    except psycopg2.Error as exc:
        app.logger.error("Health check DB error: %s", exc)
        return jsonify({"status": "error", "error": "Database unavailable"}), 500
    finally:
        conn.close()


# --- Endpoint 2: Multi-Criteria NYC SDSS Scoring (WLC & Fuzzy-AND) ---
SCORE_SQL = """
SELECT jsonb_build_object(
    'type', 'FeatureCollection',
    'features', COALESCE(jsonb_agg(
        jsonb_build_object(
            'type', 'Feature',
            'geometry', ST_AsGeoJSON(geom_wgs84, 5)::jsonb,
            'properties', jsonb_build_object(
                'nta2020', nta2020,
                'neighborhood', neighborhood,
                'borough', borough,
                'stations_per_sqmi', stations_per_sqmi,
                'pct_ada_nearby', pct_ada_nearby,
                'pct_parkland', pct_parkland,
                'f_transit', f_transit,
                'f_ada', f_ada,
                'f_parks', f_parks,
                'sdss_score', sdss_score,
                'boro_rank', boro_rank
            )
        )
    ), '[]'::jsonb)
)
FROM sdss_api.fn_score_nyc_mcda(%s, %s, %s, %s, %s);
"""


@app.route("/api/score", methods=["GET"])
def api_score():
    method = request.args.get("method", "wlc").strip().lower()
    if method not in ("wlc", "fuzzy_and"):
        return jsonify({"error": "method must be 'wlc' or 'fuzzy_and'."}), 400

    try:
        w_t = float(request.args.get("w_transit", 0.34))
        w_a = float(request.args.get("w_ada", 0.33))
        w_p = float(request.args.get("w_parks", 0.33))
        min_s = float(request.args.get("min_score", 0.00))
    except ValueError:
        return jsonify({"error": "All weight and min_score parameters must be numeric."}), 400

    if any(w < 0.0 or w > 1.0 for w in (w_t, w_a, w_p)) or not (0.0 <= min_s <= 1.0):
        return jsonify({"error": "Weights and min_score must lie within [0.0, 1.0]."}), 400

    if method == "wlc" and abs((w_t + w_a + w_p) - 1.0) > 0.005:
        return jsonify({"error": f"WLC weights must sum to 1.0 (got {w_t + w_a + w_p:.4f})."}), 400

    conn = get_db_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(SCORE_SQL, (w_t, w_a, w_p, min_s, method))
            fc = cur.fetchone()[0]
        return jsonify(fc), 200
    except psycopg2.Error as exc:
        app.logger.error("Score query error: %s", exc)
        return jsonify({"error": "Spatial scoring query failed."}), 500
    finally:
        conn.close()


# --- Endpoint 3: 5-Minute Emergency Isochrone ---
@app.route("/api/isochrone", methods=["GET"])
def api_isochrone():
    conn = get_db_conn()
    try:
        with conn.cursor() as cur:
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
            feat = cur.fetchone()[0]
        return jsonify(feat), 200
    except psycopg2.Error as exc:
        app.logger.error("Isochrone query error: %s", exc)
        return jsonify({"error": "Isochrone query failed."}), 500
    finally:
        conn.close()


# --- Endpoint 4: Concurrent Vehicular pgRouting Detour API ---
ROUTE_SQL = """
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
                    'seq', seq,
                    'street', street_name,
                    'seg_sec', seg_sec,
                    'total_sec', total_sec
                )
            ) ORDER BY seq
        ), '[]'::jsonb)
    ) AS geojson
FROM sdss_api.fn_route_nyc(%s, %s, %s, %s, %s);
"""


@app.route("/api/route", methods=["GET"])
def api_route():
    try:
        lon1 = float(request.args.get("lon1", -73.9642))
        lat1 = float(request.args.get("lat1", 40.7681))
        lon2 = float(request.args.get("lon2", -73.9754))
        lat2 = float(request.args.get("lat2", 40.7518))
    except ValueError:
        return jsonify({"error": "Route coordinates must be numeric."}), 400

    # Geographic bounds guard for our Midtown / UES / Queensboro / LIC OSM graph
    for lon, lat in ((lon1, lat1), (lon2, lat2)):
        if not (-73.986 <= lon <= -73.937 and 40.744 <= lat <= 40.773):
            return jsonify({"error": "Coordinates fall outside the Midtown/UES/LIC street graph."}), 400

    # Safe boolean string parsing (NEVER use bool("false"), which is True!)
    close_lex = request.args.get("close_lex", "false").strip().lower() in ("true", "1", "yes")

    conn = get_db_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(ROUTE_SQL, (lon1, lat1, lon2, lat2, close_lex))
            segs, total_sec, streets, gj = cur.fetchone()
        return jsonify({
            "segments": int(segs),
            "total_sec": float(total_sec),
            "close_lex": close_lex,
            "streets": streets,
            "geojson": gj,
        }), 200
    except psycopg2.Error as exc:
        app.logger.error("Routing query error: %s", exc)
        return jsonify({"error": "Routing query failed."}), 500
    finally:
        conn.close()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
