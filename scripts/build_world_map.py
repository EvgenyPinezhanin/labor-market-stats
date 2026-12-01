#!/usr/bin/env python3
"""Build the combined multi-country map: ``analysis/world.html`` (+ world_it).

Reads the newest ``stats_{ru,kz,by}_*.json`` and the three merged geojson
assets, tags every feature/row with its ``country`` code, and renders one
choropleth + city markers with the shared metric dropdown.  Adds semi-
transparent country labels and bold country outlines so national borders read
more strongly than the thin regional ones.

Usage:
    python3 scripts/build_world_map.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPTS_DIR)

from shapely.geometry import shape  # noqa: E402
from shapely.ops import unary_union  # noqa: E402

from common import (  # noqa: E402
    ANALYSIS_DIR,
    DATA_DIR,
    GEOJSON_DIR,
    latest_dated_file,
    load_stats_file,
)
from analyze_stats import (  # noqa: E402
    COUNTRY_GEOJSON,
    COUNTRY_ROOTS,
    METRIC_ORDER,
    build_maps,
    build_tables,
    build_wide_rows,
    collect_regions,
    load_area_map,
    region_metrics,
    snapshot_label,
)

COUNTRIES = ("ru", "kz", "by")
COUNTRY_LABELS = {"ru": "Россия", "kz": "Казахстан", "by": "Беларусь"}
# Font sizes: Russia is by far the largest country, so its label is bigger.
COUNTRY_LABEL_SIZE = {"ru": 32, "kz": 22, "by": 20}


def _rings_from_geom(g):
    """Return country outline as a list of rings, each a list of (lat, lon)."""
    rings = []
    parts = g.geoms if g.geom_type == "MultiPolygon" else [g]
    for part in parts:
        for ring in [part.exterior, *part.interiors]:
            rings.append([(lat, lon) for lon, lat in ring.coords])
    return rings


def _load_country(code, area_map):
    """Load one country's newest stats and return its combined-map rows."""
    input_path = latest_dated_file(DATA_DIR, f"stats_{code}_")
    if input_path is None:
        raise SystemExit(
            f"No data/stats_{code}_*.json found; run fetch_stats.py --country {code} first."
        )
    data = load_stats_file(input_path)
    root = COUNTRY_ROOTS[code]
    if not data.get(root):
        raise SystemExit(f"Country root '{root}' missing in {input_path}.")

    country_metrics = region_metrics(data.get(root) or {})
    country_abs = build_wide_rows(country_metrics, METRIC_ORDER)
    snap = snapshot_label(country_abs)

    collected = collect_regions(data, root, area_map, snap)
    region_rows = collected["region_rows"]
    for row in region_rows:
        row["country"] = code

    it_metrics = {rid: region_metrics(data[rid], "11") for rid in collected["regions"]}
    it_rows, _ = build_tables(it_metrics, collected["region_meta"], snap)
    for row in it_rows:
        row["country"] = code

    print(f"  {code}: {input_path.name} — {len(region_rows)} regions "
          f"({sum(1 for r in region_rows if r.get('level') == 1)} level-1)")
    return {"region_rows": region_rows, "it_rows": it_rows, "snap": snap}


def _merge_geojson(country_meta):
    """Merge the per-country assets into one FeatureCollection, tagging country."""
    merged = []
    for code in COUNTRIES:
        path = os.path.join(GEOJSON_DIR, COUNTRY_GEOJSON[code])
        with open(path, encoding="utf-8") as fh:
            geo = json.load(fh)
        polys = []
        for feature in geo["features"]:
            props = dict(feature.get("properties") or {})
            props["country"] = code
            merged.append({"type": "Feature", "properties": props,
                           "geometry": feature["geometry"]})
            if feature["geometry"]["type"] in ("Polygon", "MultiPolygon"):
                polys.append(shape(feature["geometry"]))
        union = unary_union(polys)
        anchor = union.representative_point()
        country_meta[code] = {
            "label": COUNTRY_LABELS[code],
            "size": COUNTRY_LABEL_SIZE[code],
            "anchor": (anchor.y, anchor.x),
            "outline": _rings_from_geom(union),
        }
    return {"type": "FeatureCollection", "features": merged}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build the combined RU+KZ+BY labour-market map.")
    parser.add_argument("--output-dir", default=str(ANALYSIS_DIR),
                        help="base output directory (default: repo analysis/)")
    parser.add_argument("--no-it", action="store_true",
                        help="skip the IT-only combined map")
    args = parser.parse_args()

    areas_path = latest_dated_file(DATA_DIR, "areas_")
    if areas_path is None:
        raise SystemExit("No data/areas_*.json found; run fetch_stats.py first.")
    area_map = load_area_map(str(areas_path))

    all_rows, all_it, snaps = [], [], []
    for code in COUNTRIES:
        info = _load_country(code, area_map)
        all_rows.extend(info["region_rows"])
        all_it.extend(info["it_rows"])
        snaps.append(info["snap"])

    country_meta: dict = {}
    merged_geo = _merge_geojson(country_meta)

    snap = max((s for s in snaps if s), default="")
    os.makedirs(args.output_dir, exist_ok=True)

    world_path = os.path.join(args.output_dir, "world.html")
    unmatched = build_maps(
        all_rows, world_path, merged_geo, "geojson",
        country_meta=country_meta,
        title=f"Рынок труда: Россия, Казахстан, Беларусь — {snap}",
    )
    print(f"world map:   {world_path}")

    if not args.no_it:
        it_path = os.path.join(args.output_dir, "world_it.html")
        build_maps(
            all_it, it_path, merged_geo, "geojson",
            country_meta=country_meta,
            title=f"Рынок труда (ИТ): Россия, Казахстан, Беларусь — {snap}",
        )
        print(f"IT world map: {it_path}")

    if unmatched:
        print(f"Regions not shown as polygons: {', '.join(unmatched)}")
    print(f"Combined rows: {len(all_rows)} (countries: {', '.join(COUNTRIES)})")


if __name__ == "__main__":
    main()
