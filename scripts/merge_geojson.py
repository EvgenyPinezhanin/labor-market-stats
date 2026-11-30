#!/usr/bin/env python3
"""Merge geojson/russia_regions.geojson (base) with the Crimea + new
territories and the city markers from geojson/hhru_map_ru.geojson.

Result ``geojson/russia_regions_full.geojson`` = the 83 base regions (as-is)
+ 5 new-territory polygons (LineString -> Polygon via analyze_stats helpers)
+ 23 city points (every hh.ru city marker except Moscow and St Petersburg,
which already exist as base polygons).

Polygons are simplified (Douglas-Peucker) so the choropleth HTML stays light;
the base ``russia_regions.geojson`` remains the full-detail source.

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

from shapely.geometry import mapping, shape  # noqa: E402

from analyze_stats import _line_to_polygon, normalize_region  # noqa: E402

GEOJSON_DIR = os.path.join(os.path.dirname(SCRIPTS_DIR), "geojson")
BASE_PATH = os.path.join(GEOJSON_DIR, "russia_regions.geojson")
HHRU_PATH = os.path.join(GEOJSON_DIR, "hhru_map_ru.geojson")
OUT_PATH = os.path.join(GEOJSON_DIR, "russia_regions_full.geojson")

# Moscow and St Petersburg are already polygons in the base geojson.
SKIP_CITIES = {"Москва", "Санкт-Петербург"}
DEFAULT_TOLERANCE = 0.02  # degrees (~2.2 km) — plenty at country scale


def simplify_feature(feature, tolerance):
    """Simplify a polygon feature; points are returned untouched.

    Self-intersecting (invalid) base polygons are repaired with buffer(0) first
    so adjacent regions don't overlap or leave slivers at high zoom.
    """
    geom = feature.get("geometry") or {}
    if geom.get("type") not in ("Polygon", "MultiPolygon"):
        return feature
    poly = shape(geom)
    if not poly.is_valid:
        poly = poly.buffer(0)
    if poly.is_empty:
        return feature
    poly = poly.simplify(tolerance, preserve_topology=True)
    if poly.is_empty:
        return feature
    return {**feature, "geometry": mapping(poly)}


def count_points(feature) -> int:
    def rec(coords) -> int:
        if coords and isinstance(coords[0], (int, float)):
            return 1
        return sum(rec(c) for c in coords) if isinstance(coords, (list, tuple)) else 0
    return rec((feature.get("geometry") or {}).get("coordinates"))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Merge russia_regions + new territories + city markers.")
    parser.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE,
                        help="polygon simplification tolerance in degrees (default 0.02)")
    args = parser.parse_args()

    with open(BASE_PATH, encoding="utf-8") as fh:
        base = json.load(fh)
    with open(HHRU_PATH, encoding="utf-8") as fh:
        hhru = json.load(fh)

    base_features = list(base["features"])
    base_norm = {normalize_region(f["properties"]["name"]) for f in base_features}

    territories = []
    cities = []
    for feature in hhru["features"]:
        props = feature.get("properties") or {}
        shape_kind = props.get("shape")
        name = props.get("name")
        if not name:
            continue
        if shape_kind == "Line":
            # Any hh.ru region not already present in the base is a new one.
            if normalize_region(name) not in base_norm:
                converted = _line_to_polygon(feature)
                converted["properties"] = {"name": name}
                territories.append(simplify_feature(converted, args.tolerance))
        elif shape_kind == "Marker" and name not in SKIP_CITIES:
            cities.append({
                "type": "Feature",
                "properties": {"name": name},
                "geometry": feature["geometry"],
            })

    base_features = [simplify_feature(f, args.tolerance) for f in base_features]
    all_features = base_features + territories + cities

    merged = {"type": "FeatureCollection", "features": all_features}
    with open(OUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(merged, fh, ensure_ascii=False)

    total_points = sum(count_points(f) for f in all_features)
    size_kb = os.path.getsize(OUT_PATH) / 1024
    print(f"tolerance:        {args.tolerance}°")
    print(f"base regions:     {len(base_features)}")
    print(f"new territories:  {len(territories)} "
          f"({', '.join(t['properties']['name'] for t in territories)})")
    print(f"city markers:     {len(cities)}")
    print(f"total features:   {len(all_features)}")
    print(f"total points:     {total_points:,}")
    print(f"size:             {size_kb:.0f} KB")
    print(f"written:          {OUT_PATH}")


if __name__ == "__main__":
    main()
