"""Integration test for the read-only dashboard API endpoints (FastAPI TestClient)."""
import pytest

from conftest import BOUNDARY_SQL


@pytest.fixture
def client(db, db_url, monkeypatch):
    monkeypatch.setenv("DASH_DATABASE_URL", db_url)  # fetch_one_json reads this at call time
    import dashboard_api
    from fastapi.testclient import TestClient

    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO dash_city_master(city_code,city_name,prefecture,region,in_local_db,osm_import_status,repr_point,boundary_geom) VALUES "
            "('11230','新座市','埼玉県','関東',true,'done', ST_SetSRID(ST_MakePoint(139.565432,35.793210),4326), " + BOUNDARY_SQL + "),"
            "('13308','奥多摩町','東京都','関東',true,'not_started', NULL, " + BOUNDARY_SQL + ")")
        cur.execute(
            "INSERT INTO dash_city_stats(city_code,plateau_count,osm_count,intersecting_count,import_rate,computed_at) "
            "VALUES ('11230',58804,52864,52864,89.90, now())")
        cur.execute(
            "INSERT INTO dash_progress_history(computed_at,total_plateau,total_intersecting,overall_rate,"
            "cities_total,cities_in_db,cities_osm_done) VALUES (now(),100,52,52.0,306,144,25)")
        cur.execute(
            "INSERT INTO plateau_coverage(city_code,geom) VALUES "
            "('11230', ST_GeomFromText('POLYGON((139 35,139 35.1,139.1 35.1,139.1 35,139 35))',4326))")
    return TestClient(dashboard_api.app)


def test_summary(client):
    r = client.get("/api/dashboard/summary")
    assert r.status_code == 200
    j = r.json()
    # cities_total is computed live from dash_city_master (2 fixture rows),
    # not read from dash_progress_history.
    assert j["cities_total"] == 2
    assert j["cities_osm_done"] == 1
    assert j["overall_rate"] is not None


def test_regions(client):
    r = client.get("/api/dashboard/regions")
    assert r.status_code == 200
    assert any(x["region"] == "関東" for x in r.json())


def test_cities_list_and_single_and_404(client):
    r = client.get("/api/dashboard/cities")
    assert r.status_code == 200
    by_code = {c["city_code"]: c for c in r.json()}
    assert "11230" in by_code
    # repr_lat/lon come from ST_PointOnSurface in production; here we seed a
    # MakePoint so the values round-trip the API and reach the drawer URL.
    assert float(by_code["11230"]["repr_lat"]) == pytest.approx(35.793210)
    assert float(by_code["11230"]["repr_lon"]) == pytest.approx(139.565432)
    # repr_point IS NULL → frontend falls back to the name-search URL.
    assert by_code["13308"]["repr_lat"] is None
    assert by_code["13308"]["repr_lon"] is None

    r1 = client.get("/api/dashboard/cities/11230")
    assert r1.status_code == 200
    assert r1.json()["city_name"] == "新座市"
    assert float(r1.json()["repr_lat"]) == pytest.approx(35.793210)

    assert client.get("/api/dashboard/cities/00000").status_code == 404


def test_link_point_preferred_over_repr_point(client, db):
    # link_point（リンク先の点）があれば、repr_point（代表点）より優先して返す
    with db.cursor() as cur:
        cur.execute("UPDATE dash_city_master SET link_point = ST_SetSRID(ST_MakePoint(139.012345, 35.054321), 4326) WHERE city_code = '11230'")
    c = client.get("/api/dashboard/cities/11230").json()
    assert float(c["repr_lat"]) == pytest.approx(35.054321)
    assert float(c["repr_lon"]) == pytest.approx(139.012345)

    # 一覧でも同じ点になる。13308は link_point も repr_point も無いので、repr_lat は None のまま
    by_code = {x["city_code"]: x for x in client.get("/api/dashboard/cities").json()}
    assert float(by_code["11230"]["repr_lat"]) == pytest.approx(35.054321)
    assert by_code["13308"]["repr_lat"] is None

    # link_point を NULL に戻すと、repr_point（35.793210）を返す
    with db.cursor() as cur:
        cur.execute("UPDATE dash_city_master SET link_point = NULL WHERE city_code = '11230'")
    c = client.get("/api/dashboard/cities/11230").json()
    assert float(c["repr_lat"]) == pytest.approx(35.793210)


def test_geojson(client):
    r = client.get("/api/dashboard/cities.geojson")
    assert r.status_code == 200
    assert r.json()["type"] == "FeatureCollection"


def test_wards(client, db):
    # Seed a ward under 11230 (新座市 is not actually a designated city; we just
    # reuse the existing fixture's parent code to keep the test self-contained).
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO dash_ward_master(ward_code,parent_city_code,ward_name,repr_point) "
            "VALUES ('14101','11230','鶴見区', ST_SetSRID(ST_MakePoint(139.68,35.50),4326))")
        cur.execute(
            "INSERT INTO dash_ward_stats(ward_code,plateau_count,osm_count,intersecting_count,import_rate,computed_at) "
            "VALUES ('14101', 12345, 6000, 5000, 40.50, now())")
    r = client.get("/api/dashboard/wards")
    assert r.status_code == 200
    j = r.json()
    assert len(j) == 1
    w = j[0]
    assert w["ward_code"] == "14101"
    assert w["parent_city_code"] == "11230"
    assert w["ward_name"] == "鶴見区"
    assert float(w["repr_lat"]) == pytest.approx(35.50)
    assert float(w["repr_lon"]) == pytest.approx(139.68)
    assert w["plateau_count"] == 12345
    assert w["intersecting_count"] == 5000


def test_regions_includes_prior_week_and_month_rates(client, db):
    """/regions exposes prev_rate_1w (OFFSET 1) and prev_rate_1m (OFFSET 4)
    for the per-region delta display on the dashboard cards."""
    with db.cursor() as cur:
        cur.execute("TRUNCATE dash_progress_history;")
        # 5 weekly rows for 関東: oldest=40.0, then 42, 44, 46, latest=50.
        # 1 week ago = 46.0 (OFFSET 1); 4 weeks ago (= 1 month) = 40.0 (OFFSET 4).
        cur.execute(
            """
            INSERT INTO dash_progress_history
              (computed_at, region, total_plateau, total_intersecting, overall_rate,
               cities_total, cities_in_db, cities_osm_done) VALUES
              (now() - interval '28 days', '関東', 100, 40, 40.00, 1, 1, 0),
              (now() - interval '21 days', '関東', 100, 42, 42.00, 1, 1, 0),
              (now() - interval '14 days', '関東', 100, 44, 44.00, 1, 1, 0),
              (now() - interval '7 days',  '関東', 100, 46, 46.00, 1, 1, 0),
              (now(),                       '関東', 100, 50, 50.00, 1, 1, 0);
            """
        )

    rows = {r["region"]: r for r in client.get("/api/dashboard/regions").json()}
    kanto = rows["関東"]
    assert float(kanto["prev_rate_1w"]) == 46.00
    assert float(kanto["prev_rate_1m"]) == 40.00
    # Regions without enough history → NULL (frontend hides the delta).
    # 関東 has 5 rows so both fields are set; if we had only 3 rows, prev_rate_1m
    # would be NULL — confirmed by removing the oldest row.
    with db.cursor() as cur:
        cur.execute("DELETE FROM dash_progress_history WHERE computed_at < now() - interval '20 days';")
    kanto2 = {r["region"]: r for r in client.get("/api/dashboard/regions").json()}["関東"]
    assert kanto2["prev_rate_1m"] is None
    assert float(kanto2["prev_rate_1w"]) == 46.00


def test_regions_prev_rate_is_scoped_per_region(client, db):
    """Per-region prev_rate_1w/1m subqueries must be filtered to their own region.

    REGIONS_SQL builds prev_rate via
        (SELECT overall_rate FROM dash_progress_history
           WHERE region = m.region ORDER BY computed_at DESC OFFSET 1 LIMIT 1)
    If that WHERE clause regresses (or someone reuses the same subquery without
    the predicate), the OFFSET would scan history globally and a region with
    a newer snapshot would shadow another region's older one — making delta
    figures correlate with the wrong region.

    We seed two regions with distinct rates at the same two timestamps so the
    "leaked" answer would be different from the "scoped" answer.
    """
    with db.cursor() as cur:
        # /regions only emits rows whose region appears in dash_city_master, so
        # add a 中部 city alongside the fixture's 関東 cities.
        cur.execute(
            "INSERT INTO dash_city_master(city_code,city_name,prefecture,region,in_local_db,osm_import_status,boundary_geom) "
            "VALUES ('23100','名古屋市','愛知県','中部',true,'done', " + BOUNDARY_SQL + ")")
        cur.execute("TRUNCATE dash_progress_history;")
        cur.execute(
            """
            INSERT INTO dash_progress_history
              (computed_at, region, total_plateau, total_intersecting, overall_rate,
               cities_total, cities_in_db, cities_osm_done) VALUES
              (now() - interval '7 days', '関東', 100, 30, 30.00, 2, 2, 1),
              (now() - interval '7 days', '中部', 100, 80, 80.00, 1, 1, 1),
              (now(),                      '関東', 100, 50, 50.00, 2, 2, 1),
              (now(),                      '中部', 100, 90, 90.00, 1, 1, 1);
            """
        )

    rows = {r["region"]: r for r in client.get("/api/dashboard/regions").json()}
    # Without the WHERE region=… filter both prev_rate_1w values would converge
    # onto whichever region's now()-row ordering wins the tiebreak.
    assert float(rows["関東"]["prev_rate_1w"]) == 30.00, \
        "関東 prev_rate_1w must come from 関東 history, not 中部"
    assert float(rows["中部"]["prev_rate_1w"]) == 80.00, \
        "中部 prev_rate_1w must come from 中部 history, not 関東"


def test_progress_overall_default_and_region_filter(client, db):
    # Reset history so we own the entire timeline and assertions don't depend on
    # the client fixture's one-row seed.
    with db.cursor() as cur:
        cur.execute("TRUNCATE dash_progress_history;")
        cur.execute("""
            INSERT INTO dash_progress_history
              (computed_at, region, total_plateau, total_intersecting, overall_rate,
               cities_total, cities_in_db, cities_osm_done) VALUES
              (now() - interval '7 days', '関東',        500, 250, 50.00, 100, 80, 20),
              (now() - interval '7 days', '中部',        300, 120, 40.00,  50, 40, 10),
              (now() - interval '7 days', '__overall__', 800, 370, 46.25, 150, 120, 30),
              (now(),                      '関東',        500, 300, 60.00, 100, 80, 20),
              (now(),                      '中部',        300, 150, 50.00,  50, 40, 10),
              (now(),                      '__overall__', 800, 450, 56.25, 150, 120, 30);
        """)

    # Default region = '__overall__': returns the nationwide trend.
    j = client.get("/api/dashboard/progress").json()
    assert j["region"] == "__overall__"
    assert float(j["current_rate"]) == 56.25
    assert float(j["prev_rate"]) == 46.25
    assert len(j["trend"]) == 2

    # Region filter returns only that region's series, no overall leakage.
    j = client.get("/api/dashboard/progress?region=関東").json()
    assert j["region"] == "関東"
    assert float(j["current_rate"]) == 60.00
    assert float(j["prev_rate"]) == 50.00
    assert j["cities_total"] == 100
    assert len(j["trend"]) == 2
    rates = [float(t["rate"]) for t in j["trend"]]
    assert rates == [50.00, 60.00]  # ordered ASC by computed_at

    # Unknown region → 404.
    assert client.get("/api/dashboard/progress?region=does_not_exist").status_code == 404


def test_summary_still_reads_overall_after_region_split(client, db):
    """Sanity check: after issue #14, /summary must keep filtering history to
    region='__overall__' so per-region rows don't leak into the headline rate."""
    with db.cursor() as cur:
        # Newer per-region row with a wildly different rate — must NOT win.
        cur.execute("""
            INSERT INTO dash_progress_history
              (computed_at, region, total_plateau, total_intersecting, overall_rate,
               cities_total, cities_in_db, cities_osm_done)
            VALUES (now() + interval '1 second', '関東', 1, 1, 99.99, 1, 1, 1);
        """)
    j = client.get("/api/dashboard/summary").json()
    assert float(j["overall_rate"]) == 52.0  # the fixture's __overall__ row


def test_health(client):
    assert client.get("/health").json()["status"] == "ok"


@pytest.fixture
def client_done(db, db_url, monkeypatch):
    monkeypatch.setenv("DASH_DATABASE_URL", db_url)
    import dashboard_api
    from fastapi.testclient import TestClient

    rows = [
        ("11230", "関東", "done", "89.90", True),
        ("13229", "関東", "not_started", "97.20", True),
        ("13116", "関東", "in_progress", "90.00", True),
        ("23100", "中部", "done", None, True),
        ("13101", "関東", "done", "95.00", True),
        ("13308", "関東", "not_started", "25.20", True),
        ("13999", "関東", "not_started", "99.00", False),
    ]
    with db.cursor() as cur:
        for code, region, status, rate, has_boundary in rows:
            boundary = BOUNDARY_SQL if has_boundary else "NULL"
            cur.execute(
                "INSERT INTO dash_city_master(city_code,city_name,prefecture,region,in_local_db,osm_import_status,boundary_geom) "
                f"VALUES (%s,%s,'x',%s,true,%s,{boundary})",
                (code, "c" + code, region, status),
            )
            if rate is not None:
                cur.execute(
                    "INSERT INTO dash_city_stats(city_code,plateau_count,osm_count,intersecting_count,import_rate,computed_at) "
                    "VALUES (%s,100,50,50,%s, now())",
                    (code, rate),
                )
        cur.execute(
            "INSERT INTO dash_progress_history(computed_at,region,total_plateau,total_intersecting,overall_rate,"
            "cities_total,cities_in_db,cities_osm_done,cities_done) "
            "VALUES (now(),'__overall__',100,52,52.0,5,5,2,4)")
    return TestClient(dashboard_api.app)


def test_summary_counts_union_and_threshold(client_done):
    j = client_done.get("/api/dashboard/summary").json()
    assert j["cities_osm_done"] == 3      # 11230, 23100, 13101
    assert j["cities_done"] == 5          # + 13229, 13116. 13101 (wiki and rate) counts once. 13999 has no boundary
    assert j["rate_done_threshold"] == 90


def test_regions_split_done_and_osm_done(client_done):
    by = {r["region"]: r for r in client_done.get("/api/dashboard/regions").json()}
    assert (by["関東"]["cities_osm_done"], by["関東"]["cities_done"]) == (2, 4)
    assert (by["中部"]["cities_osm_done"], by["中部"]["cities_done"]) == (1, 1)


def test_cities_done_source(client_done):
    by = {c["city_code"]: c["done_source"] for c in client_done.get("/api/dashboard/cities").json()}
    assert by["11230"] == "wiki"
    assert by["13229"] == "rate"
    assert by["13116"] == "rate"
    assert by["23100"] == "wiki"
    assert by["13101"] == "wiki"          # wiki and rate both qualify: wiki wins
    assert by["13308"] is None
    assert client_done.get("/api/dashboard/cities/13229").json()["done_source"] == "rate"


def test_progress_returns_cities_done(client_done):
    assert client_done.get("/api/dashboard/progress").json()["cities_done"] == 4
