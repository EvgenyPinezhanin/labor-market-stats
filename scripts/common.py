"""Shared paths, country mapping, dated-file selection and helpers.

Both ``fetch_stats.py`` and ``analyze_stats.py`` live in ``scripts/`` and
``import common`` from there. All data-relative paths are resolved from the
repository root, never from the current working directory.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
DATA_DIR = REPO_ROOT / "data"
GEOJSON_DIR = REPO_ROOT / "geojson"
ANALYSIS_DIR = REPO_ROOT / "analysis"

# country code -> folder name under analysis/
COUNTRY_FOLDER = {"ru": "Russia", "kz": "Kazakhstan", "by": "Belarus"}

_DATE_RE = re.compile(r"_(\d{4}-\d{2}-\d{2})\.json$")


def parse_date_from_name(name: str) -> date | None:
    """Return the YYYY-MM-DD embedded in a filename, or None if absent."""
    match = _DATE_RE.search(str(name))
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y-%m-%d").date()
    except ValueError:
        return None


def latest_dated_file(directory: Path, prefix: str) -> Path | None:
    """Newest ``{prefix}*YYYY-MM-DD.json`` in ``directory`` by embedded date.

    Undated files and files with an invalid date are ignored. Ties are broken
    by the lexicographically larger filename; None is returned when nothing
    matches.
    """
    directory = Path(directory)
    best: Path | None = None
    best_key: tuple[date, str] | None = None
    for path in directory.glob(f"{prefix}*.json"):
        parsed = parse_date_from_name(path.name)
        if parsed is None:
            continue
        key = (parsed, path.name)
        if best_key is None or key > best_key:
            best_key = key
            best = path
    return best


def default_stats_path(country: str) -> Path:
    """``data/stats_{country}_{today}.json`` — the fetcher's default target."""
    return DATA_DIR / f"stats_{country}_{date.today().isoformat()}.json"


def default_areas_path() -> Path:
    """``data/areas_{today}.json`` — country-agnostic (/areas returns all)."""
    return DATA_DIR / f"areas_{date.today().isoformat()}.json"


def load_stats_file(path: Path) -> dict:
    """Load a stats JSON, turning a truncated/invalid file into a clear error.

    ``fetch_stats.py`` streams into the final dated filename, so an aborted
    download can leave a truncated file behind; auto-pick must not surface that
    as a raw ``JSONDecodeError`` traceback.
    """
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(
            f"{path} is incomplete/invalid ({exc}); re-run fetch_stats.py"
        ) from exc


def flatten_areas(nodes, level=0, out=None) -> dict:
    """Flatten hh.ru's nested /areas tree into {id: {name, parent_id, level}}."""
    if out is None:
        out = {}
    for node in nodes:
        out[node["id"]] = {
            "name": node.get("name", node["id"]),
            "parent_id": node.get("parent_id"),
            "level": level,
        }
        flatten_areas(node.get("areas", []), level + 1, out)
    return out
