import json

from load_place_nodes import parse_place_features, replace_place_nodes


def _f(id_, place, name, lon=139.05, lat=35.05):
    props = {"place": place}
    if name is not None:
        props["name"] = name
    return "\x1e" + json.dumps({"type": "Feature", "id": id_, "properties": props,
                                "geometry": {"type": "Point", "coordinates": [lon, lat]}})


def test_parse_keeps_city_town_village_with_name():
    rows = parse_place_features([_f("n1", "city", "宇城市", 130.68, 32.64), _f("n2", "town", "甲町"), _f("n3", "village", "乙村")])
    assert rows == [(1, "city", "宇城市", 130.68, 32.64), (2, "town", "甲町", 139.05, 35.05), (3, "village", "乙村", 139.05, 35.05)]


def test_parse_drops_nameless_and_other_places():
    assert parse_place_features([_f("n1", "city", None), _f("n2", "hamlet", "丙"), _f("n3", "suburb", "丁"), ""]) == []


def test_replace_place_nodes_replaces_contents(db):
    with db.cursor() as cur:
        assert replace_place_nodes(cur, [(1, "city", "甲市", 139.05, 35.05), (2, "town", "乙町", 139.06, 35.06)]) == 2
        assert replace_place_nodes(cur, [(3, "village", "丙村", 139.07, 35.07)]) == 1
        cur.execute("SELECT osm_id, place, name, ST_X(geom), ST_Y(geom) FROM dash_place_node")
        assert cur.fetchall() == [(3, "village", "丙村", 139.07, 35.07)]
