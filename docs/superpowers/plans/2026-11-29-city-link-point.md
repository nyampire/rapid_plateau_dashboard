# 「Rapidで開く」のリンク先を市街地に寄せる 実装計画

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 都市の詳細の「Rapidで開く」と「OSMで開く」が、OSMのplaceノードか`plateau_coverage`の内側の点のうち、PLATEAUの建物のある点を開くようにする。

**Architecture:** placeノードは手元で取り出したGeoJSONSeqを新しい表`dash_place_node`に入れる。週次の集計の最後に新しいスクリプトが都市ごとに点を選び、`dash_city_master.link_point`に書く。APIは`link_point`を優先し、空なら今の`repr_point`を返す。

**Tech Stack:** Python 3、psycopg2、PostgreSQL＋PostGIS、FastAPI、pytest

**Spec:** `docs/superpowers/specs/2026-11-29-city-link-point-design.md`

## Global Constraints

- 「周り」は点を中心に緯度経度で±0.002度の四角形（`ST_Expand(pt, 0.002)`）。
- 数える建物は`plateau_buildings`のうち`building_part IS NULL`の行。
- placeノードの周りの建物が20件以上ならplaceノードを使う。
- そうでなければ、placeノードと`plateau_coverage`の内側の点（`ST_PointOnSurface`）のうち、周りの建物が多いほうを使う。同じ数ならplaceノード。片方しか無ければ、建物の数によらずその点を使う。
- どちらの候補も無ければ`link_point`はNULLにし、APIは`repr_point`を返す。
- placeノードの条件は、`place`が`city`、`town`、`village`のどれかで、`name`が`dash_city_master.city_name`と同じで、`boundary_geom`の内側にあること。`boundary_geom`がNULLの都市にはplaceノードの候補が無い。
- 1都市に複数のplaceノードがあれば、`city`、`town`、`village`の順に優先し、次に周りの建物が多いもの、次に`osm_id`の小さいものを使う。
- `repr_point`は変えない。N03の取り込み（`load_n03_boundaries.py`）も変えない。
- 区（`dash_ward_master`）のリンク先は変えない。画面のコード（`frontend/app.js`）とズームは変えない。
- 試験はCIではDBなしで走る。DBを使う試験は`db`の土台を使い、`DASH_TEST_DATABASE_URL`が無ければ飛ばされる。
- 公開の文書とコミットメッセージに、サーバのホスト名、内部のパス、管理者の操作の手順を書かない。
- コミットメッセージに`Co-Authored-By`の行を付けない。

## Review Focus

- 別の県に同じ名前の市がある（府中市が東京都と広島県にある）。行政界の外にある同名のplaceノードは候補にしない。Task 2の試験で確かめる。
- 入力に名前の無いplaceノードや、`place=hamlet`などの対象外のノードが混じる。取り込みで外す。Task 1の試験で確かめる。
- 候補が消えた都市（placeノードを入れ直して消えた、範囲が無くなった）。前の週の`link_point`を残さずNULLに戻す。Task 2の試験で確かめる。
- 部分立体の行が多い場所。部分立体を数えると市街地でない点が20件を超えうる。Task 2の試験で部分立体を数えないことを確かめる。
- `boundary_geom`がNULLの都市（竹芝地区、万博）。placeノードの候補を作らず、範囲の点を使う。Task 2の試験で確かめる。

---

### Task 1: placeノードの表と取り込み

**Files:**
- Modify: `sql/schema.sql`（`dash_city_master`の`repr_point`の近く、ファイルの末尾）
- Create: `ingest/load_place_nodes.py`
- Modify: `tests/conftest.py`（`_FIXTURE_TABLES`）
- Create: `tests/test_load_place_nodes.py`
- Modify: `README.md`（`ingest/`のファイルの一覧）

**Interfaces:**
- Produces: 表`dash_place_node(osm_id BIGINT PRIMARY KEY, place TEXT NOT NULL, name TEXT NOT NULL, geom GEOMETRY(Point, 4326) NOT NULL)`と、`geom`のGIST索引`dash_place_node_geom_idx`。
- Produces: 列`dash_city_master.link_point GEOMETRY(Point, 4326)`。`CREATE TABLE`に書き、既存の表のために`ALTER TABLE ... ADD COLUMN IF NOT EXISTS`も足す（`repr_point`と同じ書き方）。
- Produces: `parse_place_features(lines: Iterable[str]) -> list[tuple[int, str, str, float, float]]`。返す組は`(osm_id, place, name, lon, lat)`。
- Produces: `replace_place_nodes(cur, rows: list[tuple[int, str, str, float, float]]) -> int`。表の中身を入れ替え、入れた件数を返す。
- Produces: `python3 ingest/load_place_nodes.py <place.geojsonseq> --postgres-url URL`。1つのトランザクションで入れ替え、件数を表示する。

入力は次のコマンドの出力で、行の先頭に`\x1e`が付くことがある。
`id`は`--add-unique-id=type_id`により`n12345`の形になる。
このコマンドはスクリプトの先頭の説明に書く。

```bash
osmium tags-filter -O -o place.osm.pbf japan-latest.osm.pbf n/place=city,town,village
osmium export -O --add-unique-id=type_id --geometry-types=point -f geojsonseq -o place.geojsonseq place.osm.pbf
```

- [ ] **Step 1: 失敗する試験を書く**

```python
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
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `pytest tests/test_load_place_nodes.py -v`
Expected: `ModuleNotFoundError: No module named 'load_place_nodes'` で失敗する。

- [ ] **Step 3: スキーマと`ingest/load_place_nodes.py`を書く**

`tests/conftest.py`の`_FIXTURE_TABLES`に`"dash_place_node"`を足す。
`replace_place_nodes`は`DELETE`か`TRUNCATE`のあとに`INSERT`し、コミットは呼び出し側に任せる。
`README.md`の`ingest/`の一覧に1行足す。

- [ ] **Step 4: 試験が通ることを確かめる**

Run: `DASH_TEST_DATABASE_URL=<試験用のDB> pytest tests/test_load_place_nodes.py -v` と `pytest`
Expected: どちらもすべて通る（`DASH_TEST_DATABASE_URL`なしではDBの試験が飛ばされる）。

- [ ] **Step 5: コミット**

```bash
git add sql/schema.sql ingest/load_place_nodes.py tests/conftest.py tests/test_load_place_nodes.py README.md
git commit -m "feat: OSMのplaceノードを取り込む表とスクリプトを足す"
```

### Task 2: 都市ごとにリンク先の点を選ぶ

**Files:**
- Create: `ingest/choose_link_points.py`
- Modify: `run_batch.sh`（`compute_stats.py`の後に新しい段を足す）
- Create: `tests/test_choose_link_points.py`
- Modify: `README.md`（`ingest/`のファイルの一覧）

**Interfaces:**
- Consumes: Task 1の`dash_place_node`と`dash_city_master.link_point`。
- Produces: 定数`NEAR_DEG = 0.002`、`MIN_BUILDINGS = 20`。
- Produces: `update_link_points(cur) -> dict[str, int]`。すべての都市の`link_point`を1つの`UPDATE`で書き直し、`{"place": n, "coverage": n, "none": n}`の件数を返す。
- Produces: `python3 ingest/choose_link_points.py --postgres-url URL`。件数を表示してコミットする。
- Produces: `run_batch.sh`の`== Phase 6: link points ==`の段。

試験の都市は`BOUNDARY_SQL`（139〜139.1度、35〜35.1度）の行政界を持つ。
建物は`plateau_buildings`に小さな四角形で入れる。
試験の中で、建物をn件置く補助関数と、都市を1つ入れる補助関数を作ってよい。

- [ ] **Step 1: 失敗する試験を書く**

各試験は`update_link_points(cur)`を呼んだあと、`link_point`の座標（小数6桁に丸める）を比べる。

```python
def test_place_with_enough_buildings_wins(db): ...
    # placeノード(139.05,35.05)の周りに20件、範囲の点の周りに50件 → placeノード
def test_falls_back_to_coverage_when_place_sparse(db): ...
    # placeノードの周りに19件、範囲の点の周りに30件 → 範囲の点
def test_sparse_place_kept_when_coverage_not_better(db): ...
    # placeノードの周りに5件、範囲の点の周りに5件 → placeノード（同じ数）
def test_place_only_when_no_coverage(db): ...
    # plateau_coverageの行が無く、placeノードの周りに0件 → placeノード
def test_none_when_no_candidates_clears_old_value(db): ...
    # 前もってlink_pointに値を入れておく。placeノードも範囲も無い → link_pointはNULL、件数は{"none": 1}
def test_place_outside_boundary_ignored(db): ...
    # 同じ名前のplaceノードが行政界の外(140.5,36.5)だけにある → 範囲の点
def test_city_preferred_over_town_then_buildings(db): ...
    # town(建物30件)とcity(建物20件) → city。city同士なら建物の多いほう
def test_parts_not_counted(db): ...
    # placeノードの周りに建物10件と部分立体(building_part='yes')15件、範囲の点の周りに12件 → 範囲の点
def test_no_place_candidate_without_boundary(db): ...
    # boundary_geomがNULLの都市。名前の合うplaceノードがあっても → 範囲の点
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `DASH_TEST_DATABASE_URL=<試験用のDB> pytest tests/test_choose_link_points.py -v`
Expected: `ModuleNotFoundError: No module named 'choose_link_points'` で失敗する。

- [ ] **Step 3: `ingest/choose_link_points.py`を書き、`run_batch.sh`に段を足す**

SQLの組み立ては次のとおり。
都市ごとに、名前と行政界で合うplaceノードを周りの建物の数と一緒に並べ、優先の順で1件に絞る。
範囲の点は`plateau_coverage`の`ST_PointOnSurface(geom)`で、同じく周りの建物を数える。
選び方はGlobal Constraintsの順で、`dash_city_master`の全行を更新する（候補の無い行はNULL）。
建物の数え方は`b.geom && ST_Expand(pt, NEAR_DEG) AND ST_Intersects(b.geom, ST_Expand(pt, NEAR_DEG)) AND b.building_part IS NULL`。

- [ ] **Step 4: 試験が通ることを確かめる**

Run: `DASH_TEST_DATABASE_URL=<試験用のDB> pytest -v` と `pytest`
Expected: どちらもすべて通る。

- [ ] **Step 5: コミット**

```bash
git add ingest/choose_link_points.py run_batch.sh tests/test_choose_link_points.py README.md
git commit -m "feat: 都市ごとにリンク先の点を選び、週次の集計の最後で更新する"
```

### Task 3: APIがリンク先の点を返す

**Files:**
- Modify: `api/dashboard_api.py`（`CITY_COLS`とその上の説明）
- Modify: `frontend/gen_mock_data.py`（`CITIES`）
- Modify: `tests/test_dashboard_api.py`

**Interfaces:**
- Consumes: Task 1の`dash_city_master.link_point`。
- Produces: `/api/dashboard/cities`と`/api/dashboard/cities/{code}`の`repr_lat`と`repr_lon`が、`COALESCE(m.link_point, m.repr_point)`の座標になる。キーの名前は変えない。

- [ ] **Step 1: 失敗する試験を書く**

```python
def test_link_point_preferred_over_repr_point(client, db):
    with db.cursor() as cur:
        cur.execute("UPDATE dash_city_master SET link_point = ST_SetSRID(ST_MakePoint(139.012345, 35.054321), 4326) WHERE city_code = '11230'")
    c = client.get("/api/dashboard/cities/11230").json()
    assert float(c["repr_lat"]) == pytest.approx(35.054321)
    assert float(c["repr_lon"]) == pytest.approx(139.012345)
    # link_pointがNULLの都市は、今の代表点を返す（既存の試験の35.793210）
```

- [ ] **Step 2: 失敗することを確かめる**

Run: `DASH_TEST_DATABASE_URL=<試験用のDB> pytest tests/test_dashboard_api.py -v`
Expected: `repr_lat`が35.793210のままで失敗する。

- [ ] **Step 3: `CITY_COLS`と`gen_mock_data.py`の`CITIES`を`COALESCE(m.link_point, m.repr_point)`に変える**

`CITY_COLS`の上の説明を、選び方（placeノード、範囲の点、N03の点の順）に合わせて直す。
`WARDS_SQL`は変えない。

- [ ] **Step 4: 試験が通ることを確かめる**

Run: `DASH_TEST_DATABASE_URL=<試験用のDB> pytest -v` と `pytest`
Expected: どちらもすべて通る。

- [ ] **Step 5: コミット**

```bash
git add api/dashboard_api.py frontend/gen_mock_data.py tests/test_dashboard_api.py
git commit -m "feat: 都市のリンク先に、選んだ点を優先して返す"
```

## 計画の外で行うこと

反映（スキーマの適用、placeノードの取り込み、点の選択を1回動かすこと、APIの置き直しと再起動）は、マージのあとに利用者の承認を得て行う。
手順は設計書の「反映の手順」に従う。
取り出しのコマンドと反映の手順は、手元の運用の文書にも書く。
