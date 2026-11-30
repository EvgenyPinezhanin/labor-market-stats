#!/usr/bin/env python3
"""Merge geojson/russia_regions.geojson (base) with the Crimea + new
territories and the city markers from geojson/hhru_map_ru.geojson.

Result ``geojson/russia_regions_full.geojson`` = the 83 base regions
+ 5 new-territory polygons + 23 city points (every hh.ru city marker except
Moscow and St Petersburg, which already exist as base polygons).

Simplification is done *topologically* (via the ``topojson`` library) so shared
region borders are simplified once and do not leave gaps/overlaps; tiny residual
slivers (e.g. where the hh.ru-sourced territories meet the base map) are filled
into the adjacent region.

Usage:
    python3 scripts/merge_geojson.py [--tolerance 0.02]
"""

from __future__ import annotations

import argparse
import json
import os
import sys

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS_DIR)

import topojson  # noqa: E402
from shapely.geometry import MultiPolygon, mapping, shape  # noqa: E402
from shapely.geometry.polygon import orient  # noqa: E402
from shapely.ops import unary_union  # noqa: E402

from analyze_stats import _line_to_polygon, normalize_region  # noqa: E402

GEOJSON_DIR = os.path.join(os.path.dirname(SCRIPTS_DIR), "geojson")
BASE_PATH = os.path.join(GEOJSON_DIR, "russia_regions.geojson")
HHRU_PATH = os.path.join(GEOJSON_DIR, "hhru_map_ru.geojson")
OUT_PATH = os.path.join(GEOJSON_DIR, "russia_regions_full.geojson")

SKIP_CITIES = {"Москва", "Санкт-Петербург"}
DEFAULT_TOLERANCE = 0.02  # degrees (~2.2 km) — plenty at country scale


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
    """Snap the new territories onto the base map's borders (base is reference).

    For each territory that touches the base, drop the overlap and fill the seam
    so the territory adopts the base's edge instead of leaving a gap/overlap.
    """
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


def _fill_holes(items):
    """Assign tiny gap-slivers (holes of the union) to the adjacent region."""
    union = unary_union([g for _, g in items])
    parts = union.geoms if union.geom_type == "MultiPolygon" else [union]
    from shapely.geometry import Polygon
    holes = [Polygon(ring) for part in parts for ring in part.interiors]
    for hole in holes:
        best, best_len = -1, 0.0
        for i, (_name, g) in enumerate(items):
            shared = g.boundary.intersection(hole.boundary).length
            if shared > best_len:
                best_len, best = shared, i
        if best >= 0:
            items[best][1] = unary_union([items[best][1], hole])
    return items


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Merge russia_regions + new territories + city markers.")
    parser.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE,
                        help="topological simplification tolerance in degrees (default 0.02)")
    args = parser.parse_args()

    with open(BASE_PATH, encoding="utf-8") as fh:
        base = json.load(fh)
    with open(HHRU_PATH, encoding="utf-8") as fh:
        hhru = json.load(fh)

    base_features, territories, cities = _collect(base, hhru)
    territories = _align_to_base(base_features, territories)
    poly_fc = {"type": "FeatureCollection",
               "features": base_features + territories}

    # Topology-preserving simplification: shared borders are simplified once.
    topo = topojson.Topology(poly_fc, prequantize=False)
    simplified = json.loads(topo.toposimplify(args.tolerance).to_geojson())

    items = []
    for f in simplified["features"]:
        if f["geometry"]["type"] not in ("Polygon", "MultiPolygon"):
            continue
        g = shape(f["geometry"])
        if not g.is_valid:
            g = g.buffer(0)
        if not g.is_empty:
            items.append([f["properties"]["name"], g])

    items = _fill_holes(items)

    # plotly fills a polygon only when its exterior ring is clockwise; topojson
    # emits RFC 7946 (counter-clockwise) rings, so re-orient before writing.
    def orient_geom(g):
        if g.geom_type == "Polygon":
            return orient(g, sign=-1)
        return MultiPolygon([orient(p, sign=-1) for p in g.geoms])

    features = [{"type": "Feature", "properties": {"name": name},
                 "geometry": mapping(orient_geom(g))} for name, g in items] + cities
    merged = {"type": "FeatureCollection", "features": features}
    with open(OUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(merged, fh, ensure_ascii=False)

    def n_points(geom):
        def rec(c):
            if c and isinstance(c[0], (int, float)):
                return 1
            return sum(rec(x) for x in c) if isinstance(c, (list, tuple)) else 0
        return rec((geom.get("geometry") or {}).get("coordinates"))

    total_points = sum(n_points(f) for f in features)
    print(f"tolerance:        {args.tolerance}°")
    print(f"polygons:         {len(items)}")
    print(f"city markers:     {len(cities)}")
    print(f"total features:   {len(features)}")
    print(f"total points:     {total_points:,}")
    print(f"size:             {os.path.getsize(OUT_PATH) / 1024:.0f} KB")
    print(f"written:          {OUT_PATH}")


if __name__ == "__main__":
    main()
