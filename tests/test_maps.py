import json
import sys
from pathlib import Path

import pytest
from shapely.geometry import Polygon, shape
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import analyze_stats  # noqa: E402
import build_world_map  # noqa: E402


def _signed_area(ring):
    a = 0.0
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        a += x1 * y2 - x2 * y1
    return a / 2.0


def _exterior_rings(geom):
    if geom["type"] == "Polygon":
        return [geom["coordinates"][0]]
    return [poly[0] for poly in geom["coordinates"]]


def _polygons(path):
    geo = json.loads(path.read_text(encoding="utf-8"))
    return [shape(f["geometry"]) for f in geo["features"]
            if f["geometry"]["type"] in ("Polygon", "MultiPolygon")]


def _holes(geoms):
    union = unary_union(geoms)
    parts = union.geoms if union.geom_type == "MultiPolygon" else [union]
    return sum(len(p.interiors) for p in parts)


def test_every_country_has_a_map_asset():
    assert set(analyze_stats.COUNTRY_GEOJSON) == {"ru", "kz", "by"}


@pytest.mark.parametrize("code", ["ru", "kz", "by"])
def test_country_geojson_asset_is_valid_hole_free_and_clockwise(code):
    path = ROOT / "geojson" / analyze_stats.COUNTRY_GEOJSON[code]
    assert path.exists(), f"missing map asset for {code}"
    geo = json.loads(path.read_text(encoding="utf-8"))
    polys = [f for f in geo["features"]
             if f["geometry"]["type"] in ("Polygon", "MultiPolygon")]
    assert polys, f"{code} map has no polygons"

    geoms = [shape(f["geometry"]) for f in polys]
    assert all(g.is_valid for g in geoms)
    assert _holes(geoms) == 0, f"{code} map has gap-holes"

    # plotly only fills clockwise exteriors
    for feature in polys:
        for ring in _exterior_rings(feature["geometry"]):
            assert _signed_area(ring) < 0, f"{code} has a counter-clockwise ring"


@pytest.mark.parametrize("code", ["kz", "by"])
def test_country_border_aligns_to_russia_without_seams(code):
    """No gaps between Russia and KZ/BY after the baked border alignment."""
    ru = _polygons(ROOT / "geojson" / analyze_stats.COUNTRY_GEOJSON["ru"])
    other = _polygons(ROOT / "geojson" / analyze_stats.COUNTRY_GEOJSON[code])
    assert _holes(ru + other) == 0, f"seam gap between Russia and {code}"


def test_key_of_is_country_scoped_and_normalizes_names():
    key = analyze_stats._key_of
    by = key({"name": "Минск", "country": "by"})
    ru = key({"name": "Минск", "country": "ru"})
    assert by == ("by", "минск")
    assert ru == ("ru", "минск")
    assert by != ru
    # 'ё' normalises to 'е', matching hh.ru's "Могилев" vs mapGeo's "Могилёв"
    assert key({"name": "Могилёв"}) == key({"name": "Могилев"})
    assert key({"name": ""}) is None


def test_country_outline_is_lat_lon_pairs():
    square = Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])
    rings = build_world_map._rings_from_geom(square)
    assert len(rings) == 1
    # shapely coords are (lon, lat); the helper must yield (lat, lon)
    assert rings[0][0] == (0.0, 0.0)
    assert rings[0][1] == (0.0, 1.0)
