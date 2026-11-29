#!/usr/bin/env python3
"""Choose the landing point of the "open in Rapid" link for every city.

Writes dash_city_master.link_point. Candidates:
  - place node: a dash_place_node row (place = city / town / village) whose name equals
    city_name and which lies inside boundary_geom. Cities without boundary_geom have none.
    With several, prefer city > town > village, then more buildings nearby, then lower osm_id.
  - coverage point: ST_PointOnSurface of the city's plateau_coverage geometry.

"Nearby" is the box ST_Expand(point, NEAR_DEG); only plateau_buildings rows with
building_part IS NULL are counted.

Rule:
  - place node with at least MIN_BUILDINGS nearby buildings -> place node
  - otherwise, with both candidates -> the one with more nearby buildings (tie: place node)
  - only one candidate -> that one, whatever the building count
  - neither -> NULL (the API then falls back to repr_point)

Every row of dash_city_master is rewritten, so a city that lost its candidates goes
back to NULL.

Usage:
  python3 choose_link_points.py --postgres-url "$DATABASE_URL"
"""
import argparse

import psycopg2

NEAR_DEG = 0.002
MIN_BUILDINGS = 20

_SQL = """
WITH place_cand AS (
  SELECT DISTINCT ON (m.city_code) m.city_code, p.geom, n.cnt
  FROM dash_city_master m
  JOIN dash_place_node p
    ON p.name = m.city_name
   AND p.place IN ('city', 'town', 'village')
   AND ST_Intersects(m.boundary_geom, p.geom)
  CROSS JOIN LATERAL (
    SELECT count(*) AS cnt FROM plateau_buildings b
    WHERE b.building_part IS NULL
      AND b.geom && ST_Expand(p.geom, %(near)s)
      AND ST_Intersects(b.geom, ST_Expand(p.geom, %(near)s))
  ) n
  WHERE m.boundary_geom IS NOT NULL
  ORDER BY m.city_code,
           CASE p.place WHEN 'city' THEN 1 WHEN 'town' THEN 2 ELSE 3 END,
           n.cnt DESC, p.osm_id
),
cov_pt AS (
  SELECT c.city_code, ST_PointOnSurface(ST_Collect(c.geom)) AS geom
  FROM plateau_coverage c
  WHERE c.geom IS NOT NULL AND NOT ST_IsEmpty(c.geom)
  GROUP BY c.city_code
),
cov_cand AS (
  SELECT v.city_code, v.geom, n.cnt
  FROM cov_pt v
  CROSS JOIN LATERAL (
    SELECT count(*) AS cnt FROM plateau_buildings b
    WHERE b.building_part IS NULL
      AND b.geom && ST_Expand(v.geom, %(near)s)
      AND ST_Intersects(b.geom, ST_Expand(v.geom, %(near)s))
  ) n
),
chosen AS (
  SELECT m.city_code,
         CASE
           WHEN pl.geom IS NOT NULL AND pl.cnt >= %(min)s THEN 'place'
           WHEN pl.geom IS NULL AND cv.geom IS NULL THEN 'none'
           WHEN cv.geom IS NULL THEN 'place'
           WHEN pl.geom IS NULL THEN 'coverage'
           WHEN cv.cnt > pl.cnt THEN 'coverage'
           ELSE 'place'
         END AS src,
         pl.geom AS place_geom,
         cv.geom AS cov_geom
  FROM dash_city_master m
  LEFT JOIN place_cand pl ON pl.city_code = m.city_code
  LEFT JOIN cov_cand cv ON cv.city_code = m.city_code
)
UPDATE dash_city_master m
SET link_point = CASE c.src WHEN 'place' THEN c.place_geom WHEN 'coverage' THEN c.cov_geom END
FROM chosen c
WHERE c.city_code = m.city_code
RETURNING c.src;
"""


def update_link_points(cur):
    """Rewrite link_point for all cities. Returns counts by source. The caller commits."""
    cur.execute(_SQL, {"near": NEAR_DEG, "min": MIN_BUILDINGS})
    counts = {"place": 0, "coverage": 0, "none": 0}
    for (src,) in cur.fetchall():
        counts[src] += 1
    return counts


def main():
    ap = argparse.ArgumentParser(description="Choose dash_city_master.link_point for every city.")
    ap.add_argument("--postgres-url", required=True)
    args = ap.parse_args()

    conn = psycopg2.connect(args.postgres_url)
    try:
        with conn, conn.cursor() as cur:
            counts = update_link_points(cur)
        print(f"link_point: {counts}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
