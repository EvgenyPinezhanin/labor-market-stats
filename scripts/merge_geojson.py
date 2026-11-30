#!/usr/bin/env python3
"""Merge geojson/russia_regions.geojson (base) with the Crimea + new
territories and the city markers from geojson/hhru_map_ru.geojson.

Result ``geojson/russia_regions_full.geojson`` = the 83 base regions (as-is)
+ 5 new-territory polygons (LineString -> Polygon via analyze_stats helpers)
+ 23 city points (every hh.ru city marker except Moscow and St Petersburg,
which already exist as base polygons).

Usage:
    python3 scripts/merge_geojson.py
"""

from __future__ import annotations

import json
import os
import sys

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS_DIR)

from analyze_stats import _line_to_polygon, normalize_region  # noqa: E402

GEOJSON_DIR = os.path.join(os.path.dirname(SCRIPTS_DIR), "geojson")
BASE_PATH = os.path.join(GEOJSON_DIR, "russia_regions.geojson")
HHRU_PATH = os.path.join(GEOJSON_DIR, "hhru_map_ru.geojson")
OUT_PATH = os.path.join(GEOJSON_DIR, "russia_regions_full.geojson")

# Moscow and St Petersburg are already polygons in the base geojson.
SKIP_CITIES = {"Москва", "Санкт-Петербург"}


def main() -> None:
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
        shape = props.get("shape")
        name = props.get("name")
        if not name:
            continue
        if shape == "Line":
            # Any hh.ru region not already present in the base is a new one.
            if normalize_region(name) not in base_norm:
                converted = _line_to_polygon(feature)
                converted["properties"] = {"name": name}
                territories.append(converted)
        elif shape == "Marker" and name not in SKIP_CITIES:
            cities.append({
                "type": "Feature",
                "properties": {"name": name},
                "geometry": feature["geometry"],
            })

    merged = {
        "type": "FeatureCollection",
        "features": base_features + territories + cities,
    }
    with open(OUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(merged, fh, ensure_ascii=False)

    print(f"base regions:     {len(base_features)}")
    print(f"new territories:  {len(territories)} "
          f"({', '.join(t['properties']['name'] for t in territories)})")
    print(f"city markers:     {len(cities)}")
    print(f"total features:   {len(merged['features'])}")
    print(f"written:          {OUT_PATH}")


if __name__ == "__main__":
    main()
