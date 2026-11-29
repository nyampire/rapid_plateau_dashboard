#!/usr/bin/env python3
"""Load OSM place nodes (city / town / village) into dash_place_node.

The table feeds the dashboard's "open in Rapid" link: a municipality's place node
is a better landing point than the N03 interior point.

Input is a GeoJSON text sequence made from a Japan extract:

  osmium tags-filter -O -o place.osm.pbf japan-latest.osm.pbf n/place=city,town,village
  osmium export -O --add-unique-id=type_id --geometry-types=point -f geojsonseq -o place.geojsonseq place.osm.pbf

Each line may start with the RS character (\\x1e). Feature ids look like n12345
because of --add-unique-id=type_id. Only nodes with place=city|town|village and a
non-empty name are kept. The whole table is replaced in one transaction.

Usage:
  python3 load_place_nodes.py place.geojsonseq --postgres-url "$DATABASE_URL"
"""
import argparse
import json

import psycopg2
from psycopg2.extras import execute_values

PLACES = ("city", "town", "village")


def parse_place_features(lines):
    """Return (osm_id, place, name, lon, lat) for each usable place node."""
    rows = []
    for line in lines:
        line = line.strip().lstrip("\x1e").strip()
        if not line:
            continue
        feat = json.loads(line)
        fid = str(feat.get("id", ""))
        if not fid.startswith("n") or not fid[1:].isdigit():
            continue
        props = feat.get("properties") or {}
        place = props.get("place")
        name = (props.get("name") or "").strip()
        geom = feat.get("geometry") or {}
        if place not in PLACES or not name or geom.get("type") != "Point":
            continue
        lon, lat = geom["coordinates"][:2]
        rows.append((int(fid[1:]), place, name, lon, lat))
    return rows


def replace_place_nodes(cur, rows):
    """Replace the contents of dash_place_node with rows. The caller commits."""
    cur.execute("DELETE FROM dash_place_node;")
    if rows:
        execute_values(
            cur,
            "INSERT INTO dash_place_node (osm_id, place, name, geom) VALUES %s "
            "ON CONFLICT (osm_id) DO NOTHING",
            rows,
            template="(%s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326))",
        )
    cur.execute("SELECT count(*) FROM dash_place_node;")
    return cur.fetchone()[0]


def main():
    ap = argparse.ArgumentParser(description="Load OSM place nodes into dash_place_node.")
    ap.add_argument("source", help="GeoJSON text sequence from osmium export")
    ap.add_argument("--postgres-url", required=True)
    args = ap.parse_args()

    with open(args.source, encoding="utf-8") as f:
        rows = parse_place_features(f)
    print(f"parsed {len(rows)} place nodes")

    conn = psycopg2.connect(args.postgres_url)
    try:
        with conn, conn.cursor() as cur:
            n = replace_place_nodes(cur, rows)
        print(f"dash_place_node: {n} rows")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
