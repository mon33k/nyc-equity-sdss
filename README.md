# NYC Multi-Stakeholder Equity & Mobility SDSS (GTECH 361)

#### Map web app that ranks NYC neighborhoods by subway access, wheelchair accessible stations and parks. It shows how closing Lexington Avenue changes a driving route.

- **Live dashboard:** https://mon33k.github.io/nyc-equity-sdss/
- **How it works:** This is a Leaflet map that runs in 2 different ways:
1. Locally it uses Flask (`app.py`) to get live scores and routes from PostGIS and pgRouting
2. On GitHub Pages using GeoJSON files exported with `export_static.py` and saved in the `/docs` folder so no need to build a db.