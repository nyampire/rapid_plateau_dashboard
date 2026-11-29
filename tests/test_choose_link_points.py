from choose_link_points import update_link_points
from conftest import BOUNDARY_SQL
from load_place_nodes import replace_place_nodes

CODE = "11230"
NAME = "試験市"
PLACE = (139.05, 35.05)   # placeノードの標準の位置
COV = (139.08, 35.08)     # 範囲の点の位置（placeノードの周りと重ならない）


def _city(cur, code=CODE, name=NAME, boundary=True):
    cur.execute(
        "INSERT INTO dash_city_master(city_code, city_name, boundary_geom) "
        f"VALUES (%s, %s, {BOUNDARY_SQL if boundary else 'NULL'})", (code, name))


def _place(cur, osm_id, place, lon_lat, name=NAME):
    _replace_place_nodes_append(cur, [(osm_id, place, name, lon_lat[0], lon_lat[1])])


def _replace_place_nodes_append(cur, rows):
    cur.execute("SELECT osm_id, place, name, ST_X(geom), ST_Y(geom) FROM dash_place_node")
    replace_place_nodes(cur, cur.fetchall() + rows)


def _buildings(cur, lon_lat, n, part=None, code=CODE):
    lon, lat = lon_lat
    for i in range(n):
        x = lon + 0.0001 * (i % 10)
        y = lat + 0.0001 * (i // 10)
        cur.execute(
            "INSERT INTO plateau_buildings(city_code, building_part, geom) "
            "VALUES (%s, %s, ST_MakeEnvelope(%s, %s, %s, %s, 4326))",
            (code, part, x, y, x + 0.00005, y + 0.00005))


def _coverage_point(cur, lon_lat, code=CODE):
    """lon_lat を中心とする小さな四角形を範囲として入れる（内側の点はほぼ中心）。"""
    lon, lat = lon_lat
    cur.execute(
        "INSERT INTO plateau_coverage(city_code, geom) VALUES (%s, ST_MakeEnvelope(%s, %s, %s, %s, 4326))",
        (code, lon - 0.0005, lat - 0.0005, lon + 0.0005, lat + 0.0005))


def _link(cur, code=CODE):
    cur.execute("SELECT ST_X(link_point), ST_Y(link_point) FROM dash_city_master WHERE city_code=%s", (code,))
    x, y = cur.fetchone()
    return None if x is None else (round(x, 6), round(y, 6))


def _is(link, lon_lat, tol=0.0006):
    return link is not None and abs(link[0] - lon_lat[0]) < tol and abs(link[1] - lon_lat[1]) < tol


def test_place_with_enough_buildings_wins(db):
    with db.cursor() as cur:
        _city(cur)
        _place(cur, 1, "city", PLACE)
        _buildings(cur, PLACE, 20)
        _coverage_point(cur, COV)
        _buildings(cur, COV, 50)
        counts = update_link_points(cur)
        assert _link(cur) == PLACE
        assert counts == {"place": 1, "coverage": 0, "none": 0}


def test_falls_back_to_coverage_when_place_sparse(db):
    with db.cursor() as cur:
        _city(cur)
        _place(cur, 1, "city", PLACE)
        _buildings(cur, PLACE, 19)
        _coverage_point(cur, COV)
        _buildings(cur, COV, 30)
        counts = update_link_points(cur)
        assert _is(_link(cur), COV)
        assert counts == {"place": 0, "coverage": 1, "none": 0}


def test_sparse_place_kept_when_coverage_not_better(db):
    with db.cursor() as cur:
        _city(cur)
        _place(cur, 1, "city", PLACE)
        _buildings(cur, PLACE, 5)
        _coverage_point(cur, COV)
        _buildings(cur, COV, 5)
        update_link_points(cur)
        assert _link(cur) == PLACE


def test_place_only_when_no_coverage(db):
    with db.cursor() as cur:
        _city(cur)
        _place(cur, 1, "city", PLACE)
        counts = update_link_points(cur)
        assert _link(cur) == PLACE
        assert counts["place"] == 1


def test_coverage_only_when_no_place(db):
    with db.cursor() as cur:
        _city(cur)
        _coverage_point(cur, COV)
        counts = update_link_points(cur)
        assert _is(_link(cur), COV)
        assert counts == {"place": 0, "coverage": 1, "none": 0}


def test_none_when_no_candidates_clears_old_value(db):
    with db.cursor() as cur:
        _city(cur)
        cur.execute("UPDATE dash_city_master SET link_point = ST_SetSRID(ST_MakePoint(139.01, 35.01), 4326)")
        counts = update_link_points(cur)
        assert _link(cur) is None
        assert counts == {"place": 0, "coverage": 0, "none": 1}


def test_empty_coverage_geometry_gives_no_candidate(db):
    """空の範囲は POINT EMPTY を作らず、候補なしとして扱う（APIの COALESCE が効く）。"""
    with db.cursor() as cur:
        _city(cur)
        cur.execute(
            "INSERT INTO plateau_coverage(city_code, geom) "
            "VALUES (%s, ST_GeomFromText('POLYGON EMPTY', 4326))", (CODE,))
        counts = update_link_points(cur)
        assert _link(cur) is None
        cur.execute("SELECT link_point IS NULL FROM dash_city_master WHERE city_code=%s", (CODE,))
        assert cur.fetchone()[0] is True
        assert counts == {"place": 0, "coverage": 0, "none": 1}


def test_place_outside_boundary_ignored(db):
    with db.cursor() as cur:
        _city(cur)
        _place(cur, 1, "city", (140.5, 36.5))
        _coverage_point(cur, COV)
        update_link_points(cur)
        assert _is(_link(cur), COV)


def test_city_preferred_over_town_then_buildings(db):
    with db.cursor() as cur:
        _city(cur)
        a, b, c = (139.02, 35.02), (139.05, 35.05), (139.08, 35.08)
        _place(cur, 1, "town", a)
        _buildings(cur, a, 30)
        _place(cur, 2, "city", b)
        _buildings(cur, b, 20)
        update_link_points(cur)
        assert _link(cur) == b
        # city 同士なら建物の多いほう
        _place(cur, 3, "city", c)
        _buildings(cur, c, 25)
        update_link_points(cur)
        assert _link(cur) == c


def test_lower_osm_id_wins_on_tie(db):
    with db.cursor() as cur:
        _city(cur)
        a, b = (139.02, 35.02), (139.05, 35.05)
        _place(cur, 7, "city", b)
        _place(cur, 3, "city", a)
        update_link_points(cur)
        assert _link(cur) == a


def test_parts_not_counted(db):
    with db.cursor() as cur:
        _city(cur)
        _place(cur, 1, "city", PLACE)
        _buildings(cur, PLACE, 10)
        _buildings(cur, PLACE, 15, part="yes")
        _coverage_point(cur, COV)
        _buildings(cur, COV, 12)
        update_link_points(cur)
        assert _is(_link(cur), COV)


def test_no_place_candidate_without_boundary(db):
    with db.cursor() as cur:
        _city(cur, boundary=False)
        _place(cur, 1, "city", PLACE)
        _coverage_point(cur, COV)
        update_link_points(cur)
        assert _is(_link(cur), COV)


def test_same_name_city_elsewhere_ignored(db):
    """同じ名前の市が2つあっても、行政界で決まる。"""
    with db.cursor() as cur:
        _city(cur)
        _city(cur, code="34209", name=NAME, boundary=False)
        _place(cur, 1, "city", PLACE)
        update_link_points(cur)
        assert _link(cur) == PLACE
        assert _link(cur, "34209") is None
