#!/usr/bin/env python3
"""Build the canonical map GeoJSON assets under ``geojson/``.

Two pipelines:

* ``--country ru`` (default) merges ``geojson/sources/russia_regions.geojson``
  (the click_that_hood base) with the Crimea + new territories and the city
  markers from ``geojson/sources/hhru_map_ru.geojson``.  Simplification is
  topological (via ``topojson``) so shared borders are simplified once and do
  not leave gaps/overlaps; the new territories are first aligned to the base.

* ``--country kz`` / ``--country by`` build the country map straight from
  hh.ru's own ``mapGeo.json`` (the same provider as the stats, so region names
  line up 1:1).  Region rings arrive as closed LineStrings and are turned into
  CW polygons; tiny gap-slivers between regions are filled into the adjacent
  region, then the national border is aligned to ``geojson/russia.geojson`` so
  the combined map has no seams (build ``ru`` first).

Both write ``geojson/<country>.geojson`` = region polygons + city points, with
every exterior ring oriented clockwise (plotly only fills CW rings).

Usage:
    python3 scripts/merge_geojson.py                 # Russia (reference)
    python3 scripts/merge_geojson.py --country kz    # Kazakhstan
    python3 scripts/merge_geojson.py --country by    # Belarus
"""

from __future__ import annotations

import argparse
import json
import os
import sys

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS_DIR)

import topojson  # noqa: E402
from shapely.geometry import MultiPolygon, Polygon, mapping, shape  # noqa: E402
from shapely.geometry.polygon import orient  # noqa: E402
from shapely.ops import unary_union  # noqa: E402

from analyze_stats import _line_to_polygon, normalize_region  # noqa: E402

GEOJSON_DIR = os.path.join(os.path.dirname(SCRIPTS_DIR), "geojson")
SOURCES_DIR = os.path.join(GEOJSON_DIR, "sources")

# Russia: click_that_hood base + hh.ru territories/cities.
BASE_PATH = os.path.join(SOURCES_DIR, "russia_regions.geojson")
HHRU_RU_PATH = os.path.join(SOURCES_DIR, "hhru_map_ru.geojson")
OUT_RU_PATH = os.path.join(GEOJSON_DIR, "russia.geojson")

# KZ/BY: built directly from hh.ru's mapGeo.json, then aligned to Russia's border.
COUNTRY_SOURCES = {
    "kz": (os.path.join(SOURCES_DIR, "hhru_map_kz.geojson"),
           os.path.join(GEOJSON_DIR, "kazakhstan.geojson")),
    "by": (os.path.join(SOURCES_DIR, "hhru_map_by.geojson"),
           os.path.join(GEOJSON_DIR, "belarus.geojson")),
}

SKIP_CITIES = {"Москва", "Санкт-Петербург"}
DEFAULT_TOLERANCE = 0.02  # degrees (~2.2 km) — plenty at country scale


# --------------------------------------------------------------------------- #
# shared helpers
# --------------------------------------------------------------------------- #
def _count_holes(items) -> int:
    union = unary_union([g for _, g in items])
    parts = union.geoms if union.geom_type == "MultiPolygon" else [union]
    return sum(len(part.interiors) for part in parts)


def _fill_holes(items):
    """Assign gap-slivers (holes of the union) to the adjacent region.

    A hole whose boundary does not exactly touch any region falls back to the
    nearest region by distance, so the union is left hole-free.
    """
    union = unary_union([g for _, g in items])
    parts = union.geoms if union.geom_type == "MultiPolygon" else [union]
    holes = [Polygon(ring) for part in parts for ring in part.interiors]
    for hole in holes:
        best, best_len = -1, 0.0
        for i, (_name, g) in enumerate(items):
            shared = g.boundary.intersection(hole.boundary).length
            if shared > best_len:
                best_len, best = shared, i
        if best < 0:  # boundary does not coincide with any region
            best = min(range(len(items)), key=lambda i: items[i][1].distance(hole))
        items[best][1] = unary_union([items[best][1], hole])
    return items


def _fill_holes_until_clean(items, max_passes: int = 6):
    for _ in range(max_passes):
        if _count_holes(items) == 0:
            break
        before = _count_holes(items)
        items = _fill_holes(items)
        if _count_holes(items) >= before:
            break
    return items


def _orient_geom(g):
    """plotly fills a polygon only when its exterior ring is clockwise."""
    if g.geom_type == "Polygon":
        return orient(g, sign=-1)
    return MultiPolygon([orient(p, sign=-1) for p in g.geoms])


def _drop_slivers(g, min_area: float = 1e-9):
    """Remove near-zero-area parts (welding artefacts of clip/fill).

    A degenerate part can carry a counter-clockwise exterior ring, which would
    make plotly fill the whole map; dropping it keeps every remaining ring a
    proper clockwise polygon.
    """
    if g.geom_type == "Polygon":
        return g if g.area >= min_area else None
    parts = [p for p in g.geoms if p.area >= min_area]
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else MultiPolygon(parts)


def _to_features(items):
    features = []
    for name, g in items:
        g = _drop_slivers(g)
        if g is None or g.is_empty:
            continue
        features.append({"type": "Feature", "properties": {"name": name},
                         "geometry": mapping(_orient_geom(g))})
    return features


def _write(features, out_path) -> None:
    merged = {"type": "FeatureCollection", "features": features}
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(merged, fh, ensure_ascii=False)


def _n_points(feature) -> int:
    def rec(c):
        if c and isinstance(c[0], (int, float)):
            return 1
        return sum(rec(x) for x in c) if isinstance(c, (list, tuple)) else 0
    return rec((feature.get("geometry") or {}).get("coordinates"))


# --------------------------------------------------------------------------- #
# Russia pipeline (click_that_hood base + hh.ru territories + cities)
# --------------------------------------------------------------------------- #
def _collect(base, hhru):
    """Return (repaired base polygon features, territories, city points)."""
    base_features = []
    for f in base["features"]:
        if f["geometry"]["type"] not in ("Polygon", "MultiPolygon"):
            continue
        g = shape(f["geometry"])
        if not g.is_valid:
            g = g.buffer(0)
        if g.is_empty:
            continue
        base_features.append({"type": "Feature",
                              "properties": {"name": f["properties"]["name"]},
                              "geometry": mapping(g)})
    base_norm = {normalize_region(f["properties"]["name"]) for f in base_features}

    territories, cities = [], []
    for f in hhru["features"]:
        props = f.get("properties") or {}
        shape_kind, name = props.get("shape"), props.get("name")
        if not name:
            continue
        if shape_kind == "Line":
            if normalize_region(name) not in base_norm:
                converted = _line_to_polygon(f)
                converted["properties"] = {"name": name}
                territories.append(converted)
        elif shape_kind == "Marker" and name not in SKIP_CITIES:
            cities.append({"type": "Feature", "properties": {"name": name},
                           "geometry": f["geometry"]})
    return base_features, territories, cities


def _align_to_base(base_features, territories, tol=0.05):
    """Snap the new territories onto the base map's borders (base is reference)."""
    base_union = unary_union([shape(f["geometry"]) for f in base_features])
    out = []
    for t in territories:
        g = shape(t["geometry"])
        adjacent = (g.intersection(base_union).area > 0
                    or g.buffer(tol).intersection(base_union).area > 0.01)
        if adjacent:
            cleaned = g.difference(base_union)
            gap = (g.buffer(tol).intersection(base_union.buffer(tol))
                   .difference(base_union).difference(g))
            g = cleaned.union(gap)
        out.append({"type": "Feature", "properties": t["properties"],
                    "geometry": mapping(g)})
    return out


def build_russia(tolerance: float) -> dict:
    with open(BASE_PATH, encoding="utf-8") as fh:
        base = json.load(fh)
    with open(HHRU_RU_PATH, encoding="utf-8") as fh:
        hhru = json.load(fh)

    base_features, territories, cities = _collect(base, hhru)
    territories = _align_to_base(base_features, territories)
    poly_fc = {"type": "FeatureCollection",
               "features": base_features + territories}

    # Topology-preserving simplification: shared borders are simplified once.
    topo = topojson.Topology(poly_fc, prequantize=False)
    simplified = json.loads(topo.toposimplify(tolerance).to_geojson())

    items = []
    for f in simplified["features"]:
        if f["geometry"]["type"] not in ("Polygon", "MultiPolygon"):
            continue
        g = shape(f["geometry"])
        if not g.is_valid:
            g = g.buffer(0)
        if not g.is_empty:
            items.append([f["properties"]["name"], g])

    items = _fill_holes_until_clean(items)
    features = _to_features(items) + cities
    _write(features, OUT_RU_PATH)
    return {"country": "ru", "out": OUT_RU_PATH, "features": features,
            "polygons": len(items), "cities": len(cities), "tolerance": tolerance}


# --------------------------------------------------------------------------- #
# KZ / BY pipeline (hh.ru mapGeo.json -> polygons + city points)
# --------------------------------------------------------------------------- #
def _load_reference_union():
    """Union of Russia's polygons — the border the KZ/BY maps snap to."""
    with open(OUT_RU_PATH, encoding="utf-8") as fh:
        ref = json.load(fh)
    geoms = [shape(f["geometry"]) for f in ref["features"]
             if f["geometry"]["type"] in ("Polygon", "MultiPolygon")]
    return unary_union(geoms)


def _align_to_reference(items, reference):
    """Adopt the reference country's border (the reference is not modified).

    Each region loses the part overlapping the reference, then the seam gaps
    (holes of the union of ``items + reference``) are filled into the nearest own
    region, so the country tiles exactly against the reference border.
    """
    clipped = []
    for name, g in items:
        g2 = g.difference(reference)
        if not g2.is_valid:
            g2 = g2.buffer(0)
        if not g2.is_empty:
            clipped.append([name, g2])
    items = clipped
    for _ in range(5):
        union = unary_union([g for _, g in items] + [reference])
        parts = union.geoms if union.geom_type == "MultiPolygon" else [union]
        holes = [Polygon(ring) for part in parts for ring in part.interiors]
        if not holes:
            break
        for hole in holes:
            best = min(range(len(items)), key=lambda i: items[i][1].distance(hole))
            items[best][1] = unary_union([items[best][1], hole])
    return items


def build_country(code: str) -> dict:
    src_path, out_path = COUNTRY_SOURCES[code]
    with open(src_path, encoding="utf-8") as fh:
        hhru = json.load(fh)

    items, cities = [], []
    for f in hhru["features"]:
        props = f.get("properties") or {}
        kind, name = props.get("shape"), props.get("name")
        if not name:
            continue
        if kind == "Line":
            converted = _line_to_polygon(f)
            g = shape(converted["geometry"])
            if not g.is_valid:
                g = g.buffer(0)
            if not g.is_empty:
                items.append([name, g])
        elif kind == "Marker":
            cities.append({"type": "Feature", "properties": {"name": name},
                           "geometry": f["geometry"]})

    items = _fill_holes_until_clean(items)
    # Snap the national border to Russia so the combined map has no seams.
    if os.path.exists(OUT_RU_PATH):
        items = _align_to_reference(items, _load_reference_union())
    elif os.path.exists(out_path):
        print("warning: russia.geojson not found; skipping border alignment",
              file=sys.stderr)
    features = _to_features(items) + cities
    _write(features, out_path)
    return {"country": code, "out": out_path, "features": features,
            "polygons": len(items), "cities": len(cities), "tolerance": None}


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build map GeoJSON (Russia base+territories, or KZ/BY from hh.ru).")
    parser.add_argument("--country", choices=("ru", "kz", "by"), default="ru",
                        help="which country map to build (default: ru)")
    parser.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE,
                        help="topological simplification tolerance in degrees, ru only "
                             "(default 0.02)")
    args = parser.parse_args()

    if args.country == "ru":
        result = build_russia(args.tolerance)
    else:
        result = build_country(args.country)

    features = result["features"]
    total_points = sum(_n_points(f) for f in features)
    print(f"country:          {result['country']}")
    if result["tolerance"] is not None:
        print(f"tolerance:        {result['tolerance']}°")
    print(f"polygons:         {result['polygons']}")
    print(f"city markers:     {result['cities']}")
    print(f"total features:   {len(features)}")
    print(f"total points:     {total_points:,}")
    print(f"size:             {os.path.getsize(result['out']) / 1024:.0f} KB")
    print(f"written:          {result['out']}")


if __name__ == "__main__":
    main()
