#!/usr/bin/env python3
"""Analyze the hh.ru career-stats JSON: save per-country, per-region and
per-federal-district CSVs, and build interactive Plotly charts (including
choropleth maps).

The input is the file produced by ``fetch_stats.py`` from
``https://stats.hh.ru/api/v1/data/{RU|KZ|BY}``.

Data model recap (per region id):
    data[region_id][metric][profarea_id] = [
        ["", "2025", "2026"],
        [0, v2025_jan, v2026_jan],
        ...
        [11, v2025_dec, v2026_dec],
    ]
Relative metrics (vacancies, resumes, work formats, employment types) instead
look like:
    data[region_id][metric]["month"|"year"][profarea_id] = <same table shape>
where "month" is month-over-month % change and "year" is year-over-year %.

The country itself is stored under its own root id (RU=113, KZ=40, BY=16), so
the country total is read straight from that root instead of summing regions
(which would double count cities nested inside regions). Federal districts are
stored as aggregate ids 700xxx, mapped to names in FEDERAL_DISTRICTS.

Usage:
    python analyze_stats.py --input data/stats_ru.json --country ru --output-dir out
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys

import requests

from common import (
    ANALYSIS_DIR,
    COUNTRY_FOLDER,
    DATA_DIR,
    GEOJSON_DIR,
    flatten_areas,
    latest_dated_file,
    load_stats_file,
)

COUNTRY_ROOTS = {"ru": "113", "kz": "40", "by": "16"}
# currency symbol shown on the salary chart
COUNTRY_CURRENCY = {"ru": "₽", "kz": "₸", "by": "Br"}
# country code -> merged geojson asset (regions + city points)
COUNTRY_GEOJSON = {
    "ru": "russia.geojson",
    "kz": "kazakhstan.geojson",
    "by": "belarus.geojson",
}
AREAS_URL = "https://api.hh.ru/areas"
GEOJSON_URL = "https://raw.githubusercontent.com/codeforgermany/click_that_hood/main/public/data/russia.geojson"
HHRU_MAP_URL = "https://stats.hh.ru/geo/{country}/mapGeo.json"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) hh-stats-analyzer/1.0"

# absolute metric key -> short column name
ABS_METRICS = [
    ("numberVacancies", "vacancies"),
    ("numberResumes", "resumes"),
    ("hhindex", "hhindex"),
    ("averageExpected", "expected_salary"),
    ("averageCompensation", "offered_salary"),
    ("numberAcceptKidsVacancies", "accept_kids_vacancies"),
    ("numberVacanciesAh", "vacancies_ah"),
]
METRIC_ORDER = [short for _, short in ABS_METRICS]

# relative metric key -> short name; each yields <short>_mom and <short>_yoy
REL_METRICS = [
    ("vacancies", "vacancies"),
    ("resumes", "resumes"),
    ("wfOnSiteVacancies", "wf_onsite"),
    ("wfRemoteVacancies", "wf_remote"),
    ("wfHybridVacancies", "wf_hybrid"),
    ("wfFieldWorkVacancies", "wf_fieldwork"),
    ("efFullVacancies", "ef_full"),
    ("efPartTimeVacancies", "ef_parttime"),
    ("efProjectVacancies", "ef_project"),
    ("efSideJobVacancies", "ef_sidejob"),
    ("efFlyInflyOutVacancies", "ef_flyin"),
    ("acceptKidsVacancies", "accept_kids"),
]
REL_ORDER = [f"{short}_{suf}" for _, short in REL_METRICS for suf in ("mom", "yoy")]
ALL_METRIC_ORDER = METRIC_ORDER + REL_ORDER

# hh.ru federal district aggregate ids (not exposed by the API; derived by
# matching each aggregate against the sum of its member regions).
FEDERAL_DISTRICTS = {
    "700002": "Северо-Западный ФО",
    "700003": "Центральный ФО",
    "700004": "Сибирский ФО",
    "700005": "Дальневосточный ФО",
    "700006": "Уральский ФО",
    "700007": "Приволжский ФО",
    "700008": "Южный ФО",
    "700009": "Северо-Кавказский ФО",
}

PROFAREA_NAMES = {
    "all": "Все профобласти",
    "1": "Продажи, обслуживание клиентов",
    "2": "Розничная торговля",
    "3": "Финансы, бухгалтерия",
    "4": "Стратегия, инвестиции, консалтинг",
    "5": "Административный персонал",
    "6": "Маркетинг, реклама, PR",
    "7": "Производство, сервисное обслуживание",
    "8": "Добыча сырья",
    "9": "Сельское хозяйство",
    "10": "Транспорт, логистика, перевозки",
    "11": "Информационные технологии",
    "12": "Управление персоналом, тренинги",
    "13": "Юристы",
    "14": "Закупки",
    "15": "Безопасность",
    "16": "Домашний, обслуживающий персонал",
    "17": "Рабочий персонал",
    "18": "Строительство, недвижимость",
    "19": "Автомобильный бизнес",
    "20": "Туризм, гостиницы, рестораны",
    "21": "Спортивные клубы, фитнес, салоны красоты",
    "22": "Страхование",
    "23": "Медицина, фармацевтика",
    "24": "Искусство, развлечения, массмедиа",
    "25": "Наука, образование",
    "26": "Высший и средний менеджмент",
    "27": "Прочее (id 27)",
}


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def parse_series(table) -> dict[str, float]:
    """Convert one [header, [idx, v2025, v2026], ...] table into {YYYY-MM: value}."""
    series: dict[str, float] = {}
    if not isinstance(table, list) or len(table) < 2:
        return series
    for row in table[1:]:
        if not row:
            continue
        try:
            idx = int(row[0])
        except (TypeError, ValueError):
            continue
        month = idx + 1
        if len(row) > 1 and row[1] is not None:
            try:
                series[f"2025-{month:02d}"] = float(row[1])
            except (TypeError, ValueError):
                pass
        if len(row) > 2 and row[2] is not None:
            try:
                series[f"2026-{month:02d}"] = float(row[2])
            except (TypeError, ValueError):
                pass
    return series


def region_metrics(obj: dict, profarea: str = "all") -> dict[str, dict[str, float]]:
    """Return absolute + relative series for one region object (one profarea)."""
    out: dict[str, dict[str, float]] = {}
    for metric, short in ABS_METRICS:
        table = obj.get(metric, {}).get(profarea)
        if table:
            s = parse_series(table)
            if s:
                out[short] = s
    for metric, short in REL_METRICS:
        block = obj.get(metric)
        if not isinstance(block, dict):
            continue
        for kind, suf in (("month", "mom"), ("year", "yoy")):
            table = block.get(kind, {}).get(profarea)
            if table:
                s = parse_series(table)
                if s:
                    out[f"{short}_{suf}"] = s
    return out


def load_area_map(path: str | None) -> dict[str, dict]:
    """Load the /areas dictionary: from a raw JSON file, else fetch it live."""
    if path and os.path.exists(path):
        return flatten_areas(_read_json(path))
    print(f"/areas file not found (path={path}); fetching it live...", file=sys.stderr)
    resp = requests.get(AREAS_URL, headers={"User-Agent": USER_AGENT}, timeout=120)
    resp.raise_for_status()
    return flatten_areas(resp.json())


def _read_json(path: str):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)


def _fetch_json(url: str, timeout: int = 180):
    resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


def load_map_geojson(source, country, geojson_file, geojson_url, cache_path):
    """Return (geojson_dict, mode). Prefer local files, then cache, then network.

    source "hhru"    -> hh.ru's own map (regions are polygons, cities are points)
    source "geojson" -> an external GeoJSON (e.g. click_that_hood)
    """
    if source == "hhru":
        code = country.lower()
        local_default = os.path.join(GEOJSON_DIR, "sources", f"hhru_map_{code}.geojson")
        for cand in (cache_path, local_default):
            if cand and os.path.exists(cand):
                print(f"Map source: hhru (local {cand})")
                return _read_json(cand), "hhru"
        url = HHRU_MAP_URL.format(country=code)
        print(f"Map source: hhru (fetch {url})")
        geo = _fetch_json(url)
        _write_json(cache_path or local_default, geo)
        return geo, "hhru"

    # source == "geojson"
    if geojson_file:
        print(f"Map source: geojson (file {geojson_file})")
        return _read_json(geojson_file), "geojson"
    local_default = os.path.join(
        GEOJSON_DIR,
        COUNTRY_GEOJSON.get(country.lower(), "russia.geojson"),
    )
    local_fallback = os.path.join(GEOJSON_DIR, "sources", "russia_regions.geojson")
    if geojson_url:
        print(f"Map source: geojson (fetch {geojson_url})")
        geo = _fetch_json(geojson_url)
        _write_json(cache_path or local_default, geo)
        return geo, "geojson"
    for cand in (cache_path, local_default, local_fallback):
        if cand and os.path.exists(cand):
            print(f"Map source: geojson (local {cand})")
            return _read_json(cand), "geojson"
    print(f"Map source: geojson (fetch {GEOJSON_URL})")
    geo = _fetch_json(GEOJSON_URL)
    _write_json(cache_path or local_default, geo)
    return geo, "geojson"


def normalize_region(name: str) -> str:
    """Normalize a region name so hh.ru and GeoJSON spellings line up."""
    s = name.lower().replace("ё", "е")
    s = re.sub(r"[()]", " ", s)
    s = re.sub(r"[-–—]", " ", s)
    for word in ("республика", "респ", "область", "край", "автономный", "округ",
                 "автономная", "ао", "народная", "г.", "город"):
        s = s.replace(word, " ")
    s = re.sub(r"[^а-яa-z0-9 ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s in ("чувашия", "чувашская"):
        s = "чуваши"
    if "якутия" in s:
        s = "якутия"
    # typos present in hh.ru's own mapGeo.json
    s = s.replace("ненецчкий", "ненецкий")
    s = s.replace("калиниград", "калининград")
    return s


def write_csv(path: str, rows: list[dict], columns: list[str]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({c: row.get(c, "") for c in columns})


# --------------------------------------------------------------------------- #
# tables
# --------------------------------------------------------------------------- #
def build_wide_rows(metrics: dict[str, dict[str, float]], order: list[str]) -> list[dict]:
    dates = sorted({d for s in metrics.values() for d in s})
    rows = []
    for d in dates:
        row = {"date": d}
        for short in order:
            row[short] = metrics.get(short, {}).get(d)
        rows.append(row)
    return rows


def build_tables(entries: dict[str, dict[str, dict[str, float]]], meta, snapshot_date):
    """entries: {rid: {metric: series}}; meta(rid)->(name, level, parent, parent_name)."""
    latest_rows = []
    tidy_rows = []
    for rid, per_metric in entries.items():
        name, level, parent, parent_name = meta(rid)
        for short, series in per_metric.items():
            for d, v in series.items():
                tidy_rows.append(
                    {"region_id": rid, "name": name, "level": level,
                     "date": d, "metric": short, "value": v}
                )
        row = {"region_id": rid, "name": name, "level": level,
               "parent": parent, "parent_name": parent_name, "date": snapshot_date}
        for short in ALL_METRIC_ORDER:
            row[short] = per_metric.get(short, {}).get(snapshot_date)
        latest_rows.append(row)
    latest_rows.sort(key=lambda r: (r["vacancies"] is None, -(r["vacancies"] or 0)))
    return latest_rows, tidy_rows


# --------------------------------------------------------------------------- #
# charts
# --------------------------------------------------------------------------- #
def build_charts(country_abs, country_rel, region_rows, data, root,
                 statistics_dir, regions_dir, currency="₽"):
    try:
        import plotly.graph_objects as go
        from plotly.subplots import make_subplots
    except ImportError:
        print("plotly is not installed; skipping charts (pip install plotly)",
              file=sys.stderr)
        return

    dates = [r["date"] for r in country_abs]

    def _write_html(fig, path):
        fig.write_html(path, include_plotlyjs="cdn")

    def col(rows, name):
        return [r.get(name) for r in rows]

    # 1. vacancies vs resumes (dual axis)
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.add_trace(go.Scatter(x=dates, y=col(country_abs, "vacancies"), name="Вакансии",
                             mode="lines+markers"), secondary_y=False)
    fig.add_trace(go.Scatter(x=dates, y=col(country_abs, "resumes"), name="Резюме",
                             mode="lines+markers"), secondary_y=True)
    fig.update_layout(title="Вакансии и резюме по месяцам (страна)",
                      xaxis_title="Месяц", hovermode="x unified")
    fig.update_yaxes(title_text="Вакансии", secondary_y=False)
    fig.update_yaxes(title_text="Резюме", secondary_y=True)
    _write_html(fig, os.path.join(statistics_dir, "country_vacancies_resumes.html"))

    # 2. hh.index
    fig = go.Figure(go.Scatter(x=dates, y=col(country_abs, "hhindex"), name="hh.индекс",
                               mode="lines+markers"))
    fig.update_layout(title="hh.индекс (конкуренция) по месяцам",
                      xaxis_title="Месяц", yaxis_title="hh.индекс", hovermode="x unified")
    _write_html(fig, os.path.join(statistics_dir, "country_hhindex.html"))

    # 3. salaries (expected vs offered)
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=dates, y=col(country_abs, "offered_salary"),
                             name="Предлагаемая (вакансии)", mode="lines+markers"))
    fig.add_trace(go.Scatter(x=dates, y=col(country_abs, "expected_salary"),
                             name="Ожидаемая (резюме)", mode="lines+markers"))
    fig.update_layout(title=f"Медианные зарплаты по месяцам, {currency}",
                      xaxis_title="Месяц", yaxis_title=currency, hovermode="x unified")
    _write_html(fig, os.path.join(statistics_dir, "country_salary.html"))

    # 4. top regions by vacancies (top-level regions only)
    top = [r for r in region_rows if r.get("level") == 1 and r.get("vacancies")]
    top = sorted(top, key=lambda r: r["vacancies"], reverse=True)[:15]
    if top:
        fig = go.Figure(go.Bar(
            x=[r["vacancies"] for r in top][::-1],
            y=[r["name"] for r in top][::-1],
            orientation="h",
        ))
        fig.update_layout(title=f"Топ-15 регионов по вакансиям ({snapshot_label(country_abs)})",
                          xaxis_title="Вакансии", yaxis_title="")
        _write_html(fig, os.path.join(regions_dir, "top_regions_vacancies.html"))

    # 5. profarea structure for the country (latest month)
    obj = data.get(root, {})
    prof_vals = {}
    for pid in PROFAREA_NAMES:
        if pid == "all":
            continue
        table = obj.get("numberVacancies", {}).get(pid)
        if not table:
            continue
        s = parse_series(table)
        if s:
            prof_vals[pid] = s[max(s)]
    if prof_vals:
        items = sorted(prof_vals.items(), key=lambda kv: kv[1], reverse=True)[:15]
        fig = go.Figure(go.Bar(
            x=[v for _, v in items][::-1],
            y=[PROFAREA_NAMES.get(k, k) for k, _ in items][::-1],
            orientation="h",
        ))
        fig.update_layout(title=f"Вакансии по профобластям — страна ({snapshot_label(country_abs)})",
                          xaxis_title="Вакансии", yaxis_title="")
        _write_html(fig, os.path.join(statistics_dir, "profarea_structure.html"))

    # 6. vacancies / resumes YoY change
    rdates = [r["date"] for r in country_rel]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=rdates, y=col(country_rel, "vacancies_yoy"),
                             name="Вакансии, г/г", mode="lines+markers"))
    fig.add_trace(go.Scatter(x=rdates, y=col(country_rel, "resumes_yoy"),
                             name="Резюме, г/г", mode="lines+markers"))
    fig.update_layout(title="Динамика вакансий и резюме, год к году, %",
                      xaxis_title="Месяц", yaxis_title="%", hovermode="x unified")
    _write_html(fig, os.path.join(statistics_dir, "country_vacancies_resumes_yoy.html"))

    # 7. work format YoY change
    fig = go.Figure()
    for short, label in (("wf_onsite", "Офис"), ("wf_hybrid", "Гибрид"),
                         ("wf_remote", "Удалёнка"), ("wf_fieldwork", "Разъездная")):
        fig.add_trace(go.Scatter(x=rdates, y=col(country_rel, f"{short}_yoy"),
                                 name=label, mode="lines+markers"))
    fig.update_layout(title="Форматы работы, год к году, %",
                      xaxis_title="Месяц", yaxis_title="%", hovermode="x unified")
    _write_html(fig, os.path.join(statistics_dir, "country_workform_yoy.html"))

    # 8. employment type YoY change
    fig = go.Figure()
    for short, label in (("ef_full", "Полная"), ("ef_parttime", "Частичная"),
                         ("ef_project", "Проектная"), ("ef_sidejob", "Подработка"),
                         ("ef_flyin", "Вахта")):
        fig.add_trace(go.Scatter(x=rdates, y=col(country_rel, f"{short}_yoy"),
                                 name=label, mode="lines+markers"))
    fig.update_layout(title="Типы занятости, год к году, %",
                      xaxis_title="Месяц", yaxis_title="%", hovermode="x unified")
    _write_html(fig, os.path.join(statistics_dir, "country_employment_yoy.html"))


def _point_latlon(feature):
    geom = feature.get("geometry") or {}
    if geom.get("type") == "Point":
        lon, lat = geom["coordinates"][:2]
        return lat, lon
    return None


def _iter_lons(coords):
    if isinstance(coords, (list, tuple)):
        if coords and isinstance(coords[0], (int, float)):
            yield coords[0]
        else:
            for c in coords:
                yield from _iter_lons(c)


def _compute_lon_shift(features):
    """hh.ru map uses unwrapped longitudes (>180 for Chukotka). Shift them all
    into [-180, 180] so plotly does not wrap polygons across the whole map."""
    lons = []
    for f in features:
        lons.extend(_iter_lons((f.get("geometry") or {}).get("coordinates")))
    if not lons or max(lons) <= 180:
        return 0.0
    return -((min(lons) + max(lons)) / 2.0)


def _shift_coords(coords, shift):
    if isinstance(coords, (list, tuple)):
        if coords and isinstance(coords[0], (int, float)):
            return [coords[0] + shift, *coords[1:]]
        return [_shift_coords(c, shift) for c in coords]
    return coords


def _shift_feature(feature, shift):
    if not shift:
        return feature
    geom = dict(feature.get("geometry") or {})
    if "coordinates" in geom:
        geom["coordinates"] = _shift_coords(geom["coordinates"], shift)
    return {**feature, "geometry": geom}


def _signed_area(ring):
    a = 0.0
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        a += x1 * y2 - x2 * y1
    return a / 2.0


def _line_to_polygon(feature):
    """hh.ru stores region rings as closed LineStrings; turn them into Polygons.

    Plotly's choropleth only fills the interior when the outer ring is clockwise,
    and it fills the whole map for self-intersecting rings. Shapely handles both
    (buffer(0) repairs, orient(-1) makes the exterior clockwise); without shapely
    we fall back to a simple clockwise reversal.
    """
    geom = feature.get("geometry") or {}
    if geom.get("type") != "LineString":
        return feature
    coords = geom.get("coordinates") or []
    if len(coords) < 4:
        return feature
    ring = list(coords)
    if ring[0] != ring[-1]:
        ring.append(ring[0])  # close the ring
    props = feature.get("properties", {})

    try:
        from shapely.geometry import (
            Polygon as ShPolygon, MultiPolygon as ShMultiPolygon, mapping,
        )
        from shapely.geometry.polygon import orient

        sp = ShPolygon(ring)
        if not sp.is_valid:
            sp = sp.buffer(0)  # repair self-intersections
        if sp.is_empty:
            raise ValueError("empty geometry")
        if sp.geom_type == "Polygon":
            sp = orient(sp, sign=-1.0)  # exterior clockwise
        else:
            sp = ShMultiPolygon([orient(p, sign=-1.0) for p in sp.geoms])
        return {"type": "Feature", "properties": props, "geometry": mapping(sp)}
    except Exception:  # noqa: BLE001 - shapely missing or repair failed
        if _signed_area(ring) > 0:
            ring = ring[::-1]  # clockwise
        return {"type": "Feature", "properties": props,
                "geometry": {"type": "Polygon", "coordinates": [ring]}}


# hh.индекс: continuous gradient anchored at the category boundaries. Cold =
# worse, so a high index (employer's market) is dark purple, low is warm yellow.
HHI_ANCHORS = [0.0, 2.0, 4.0, 8.0, 12.0]
HHI_ANCHOR_COLORS = ["#fde725", "#b8de29", "#6ece58", "#35b779", "#31688e"]
HHI_TOP_COLOR = "#440154"
HHI_RANGES = [
    (0.0, 2.0, "острый дефицит соискателей"),
    (2.0, 4.0, "дефицит соискателей"),
    (4.0, 8.0, "умеренная конкуренция"),
    (8.0, 12.0, "высокая конкуренция (рынок работодателя)"),
    (12.0, float("inf"), "крайне высокая конкуренция"),
]


def hhindex_category(value: float) -> str:
    for _lo, hi, label in HHI_RANGES:
        if value < hi:
            return label
    return HHI_RANGES[-1][2]


def hhindex_scale(zmax: float):
    """Continuous colorscale anchored at the hh.index category boundaries."""
    zmax = max(zmax, 12.0)
    pts = [[0.0, HHI_ANCHOR_COLORS[0]]]
    for anchor, color in zip(HHI_ANCHORS[1:], HHI_ANCHOR_COLORS[1:]):
        if anchor < zmax:
            pts.append([anchor / zmax, color])
    pts.append([1.0, HHI_TOP_COLOR])
    return pts


def _key_of(props: dict, name_key: str = "name"):
    """Matching key: (country, normalized name). Country is optional so the
    same code serves single-country maps (country is None) and the combined map
    (country is the ru/kz/by code)."""
    nm = props.get(name_key)
    if not nm:
        return None
    return (props.get("country"), normalize_region(nm))


def build_maps(region_rows, out_path, geo, mode, title_suffix="",
               country_meta=None, title=None):
    """Build one combined choropleth map (all metrics + dropdown) into out_path.

    ``region_rows`` may span several countries (each row then carries a
    ``country`` key that matches the feature's ``properties.country``);
    ``country_meta`` adds per-country name labels and bold country outlines.

    Returns region names not shown as polygons.
    """
    try:
        import plotly.colors as pcolors
        import plotly.graph_objects as go
    except ImportError:
        print("plotly is not installed; skipping maps", file=sys.stderr)
        return []

    features = geo.get("features", [])
    marker_by_key = {}
    if mode == "hhru":
        # hh.ru map: regions are closed LineStrings (some longitudes > 180), cities
        # are Points. Convert rings to Polygons and shift longitudes into [-180, 180].
        lon_shift = _compute_lon_shift(features)
        line_feats = [_shift_feature(_line_to_polygon(f), lon_shift)
                      for f in features
                      if (f.get("properties") or {}).get("shape") == "Line"]
        for f in features:
            if (f.get("properties") or {}).get("shape") == "Marker":
                marker_by_key[_key_of(f["properties"])] = _shift_feature(f, lon_shift)
        plot_geo = {"type": "FeatureCollection", "features": line_feats}
    else:
        # Plain GeoJSON: split polygons (regions) from points (cities) so the
        # choropleth only receives polygons and city points become markers.
        poly_feats = [f for f in features
                      if (f.get("geometry") or {}).get("type") in ("Polygon", "MultiPolygon")]
        for f in features:
            if (f.get("geometry") or {}).get("type") == "Point":
                key = _key_of(f.get("properties") or {})
                if key:
                    marker_by_key[key] = f
        plot_geo = {"type": "FeatureCollection", "features": poly_feats}

    geo_by_key = {}
    for f in plot_geo["features"]:
        key = _key_of(f.get("properties") or {})
        if key:
            geo_by_key[key] = (f.get("properties") or {}).get("name")

    top = [r for r in region_rows if r.get("level") == 1]
    matched = []
    for r in top:
        gname = geo_by_key.get(_key_of(r))
        if gname:
            matched.append((r, gname))

    # Point markers: city regions (Москва/СПб, облцентры, города респ. значения)
    # are shown as markers when they have no polygon of their own.
    extras = []
    matched_keys = set()
    if marker_by_key:
        for r in region_rows:
            key = _key_of(r)
            if key in geo_by_key:
                continue  # already covered by a polygon
            feat = marker_by_key.get(key)
            if not feat:
                continue
            pt = _point_latlon(feat)
            if pt:
                extras.append((r, pt))
                matched_keys.add(key)

    # A marker colour runs through a colorscale array, which plotly cannot mix
    # with nulls; keep only cities that carry every map metric (on the IT map
    # this simply drops cities without IT data).
    _fields = ("hhindex", "resumes", "vacancies")
    extras = [(r, pt) for r, pt in extras
              if all(r.get(field) is not None for field in _fields)]

    # Regions shown neither as polygons nor as marker points.
    unmatched = [r["name"] for r in top
                 if _key_of(r) not in geo_by_key and _key_of(r) not in matched_keys]

    metrics = (
        ("hhindex", "Viridis_r", "hh.индекс"),
        ("resumes", "Blues", "Резюме"),
        ("vacancies", "YlOrRd", "Вакансии"),
    )

    def metric_scale(field, scale, label):
        poly_z = [r.get(field) for r, _ in matched]
        city_z = [r.get(field) for r, _ in extras]
        vals = [v for v in poly_z + city_z if v is not None]
        if field == "hhindex":
            # Continuous gradient anchored to the category thresholds; fixed
            # 0..max(12, data) domain so 12 and 20 stay distinct colours.
            zmin = 0.0
            zmax = max(12.0, max(vals)) if vals else 12.0
            colorscale = hhindex_scale(zmax)
            colorbar = dict(title=field, tickvals=[0, 2, 4, 8, 12],
                            ticktext=["0", "2", "4", "8", "≥12"])
        else:
            zmin = min(vals) if vals else None
            zmax = max(vals) if vals else None
            # Expand the named scale to an RGB array: plotly.js does not expand
            # a string colorscale when applied via restyle, which inverted it.
            colorscale = pcolors.get_colorscale(scale)
            colorbar = dict(title=field)

        def one(r):
            v = r.get(field)
            vs = "" if v is None else f"{v:g}"
            return f"<b>{r['name']}</b><br>{label}: {vs}"
        region_texts = [one(r) for r, _ in matched]
        city_texts = [one(r) for r, _ in extras]
        return (poly_z, city_z, zmin, zmax, colorscale, colorbar,
                region_texts, city_texts)

    field0, scale0, label0 = metrics[0]
    (poly_z0, city_z0, zmin0, zmax0, cs0, cb0,
     region_texts0, city_texts0) = metric_scale(field0, scale0, label0)

    # One choropleth trace (geojson embedded once) + one set of city markers.
    # Both use text+hoverinfo so the tooltip shows only the active metric.
    fig = go.Figure()
    if matched:
        fig.add_trace(go.Choropleth(
            geojson=plot_geo,
            locations=[gname for _, gname in matched],
            z=poly_z0,
            featureidkey="properties.name", colorscale=cs0,
            zmin=zmin0, zmax=zmax0, colorbar=cb0,
            text=region_texts0, hoverinfo="text",
        ))
    if extras:
        fig.add_trace(go.Scattergeo(
            lat=[pt[0] for _, pt in extras], lon=[pt[1] for _, pt in extras],
            text=city_texts0, hoverinfo="text", mode="markers",
            marker=dict(size=11, color=city_z0, colorscale=cs0,
                        cmin=zmin0, cmax=zmax0,
                        line=dict(width=1, color="black"), showscale=False),
            showlegend=False,
        ))

    if not fig.data:
        return sorted(set(unmatched))

    # Combined map only: bold country outlines and semi-transparent country
    # labels. Added after the two data traces, so the dropdown targets [0, 1]
    # still address the choropleth and the city markers.
    if country_meta:
        for meta in country_meta.values():
            rings = meta.get("outline") or []
            if not rings:
                continue
            lat: list = []
            lon: list = []
            for ring in rings:
                for la, lo in ring:
                    lat.append(la)
                    lon.append(lo)
                lat.append(None)
                lon.append(None)
            fig.add_trace(go.Scattergeo(
                lat=lat, lon=lon, mode="lines", hoverinfo="skip",
                line=dict(color="rgba(40,40,40,0.75)", width=2.5),
                showlegend=False,
            ))
        for meta in country_meta.values():
            anchor = meta.get("anchor")
            label = meta.get("label")
            if not anchor or not label:
                continue
            fig.add_trace(go.Scattergeo(
                lat=[anchor[0]], lon=[anchor[1]], mode="text",
                text=[label], hoverinfo="skip",
                textfont=dict(size=meta.get("size", 20),
                              color="rgba(20,20,20,0.65)",
                              family="Arial, sans-serif"),
                showlegend=False,
            ))

    has_markers = bool(extras)
    targets = [0, 1] if has_markers else [0]
    # Dropdown restyles both traces: the choropleth via z/colorscale, the markers
    # via marker.*, and the tooltips via text (distributed per trace index).
    buttons = []
    for field, scale, label in metrics:
        (poly_z, city_z, zmin, zmax, colorscale, colorbar,
         region_texts, city_texts) = metric_scale(field, scale, label)
        update = {
            "z": [poly_z],
            "colorscale": [colorscale],
            "zmin": [zmin],
            "zmax": [zmax],
            "colorbar": [colorbar],
            "text": [region_texts, city_texts] if has_markers else [region_texts],
        }
        if has_markers:
            update.update({
                "marker.color": [city_z],
                "marker.colorscale": [colorscale],
                "marker.cmin": [zmin],
                "marker.cmax": [zmax],
            })
        buttons.append(dict(label=label, method="restyle", args=[update, targets]))

    snap = snapshot_label(region_rows)
    fig.update_geos(fitbounds="locations", visible=False,
                    projection_type="natural earth")
    title_text = title or f"Карта регионов{title_suffix} ({snap})"
    fig.update_layout(
        title=dict(text=title_text,
                   x=0.5, xanchor="center"),
        updatemenus=[dict(buttons=buttons, direction="down", showactive=True,
                          x=0.0, y=1.15, xanchor="left", yanchor="top")],
        margin=dict(l=0, r=0, t=90, b=0),
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    fig.write_html(out_path, include_plotlyjs="cdn")

    return sorted(set(unmatched))


def snapshot_label(country_rows) -> str:
    dates = [r["date"] for r in country_rows if r.get("vacancies") is not None]
    return max(dates) if dates else ""


def _region_meta_fn(area_map):
    def region_meta(rid):
        info = area_map.get(rid, {})
        parent = info.get("parent_id")
        parent_name = area_map.get(parent, {}).get("name", "") if parent else ""
        return info.get("name", rid), info.get("level"), parent, parent_name
    return region_meta


def _district_meta_fn(rid):
    return FEDERAL_DISTRICTS.get(rid, rid), "district", "", ""


def collect_regions(data, root, area_map, snapshot_date):
    """Split a country's stats into regions/federal districts and build rows.

    Reused by ``main`` (per-country CSVs/maps) and by ``build_world_map.py``
    (the combined multi-country map), so both see exactly the same region set.
    """
    known = set(area_map)
    has_hierarchy = len(known) > 50
    regions: dict[str, dict[str, dict[str, float]]] = {}
    districts: dict[str, dict[str, dict[str, float]]] = {}
    skipped: list[str] = []
    for rid, obj in data.items():
        if rid == root:
            continue
        if rid in FEDERAL_DISTRICTS:
            districts[rid] = region_metrics(obj)
        elif has_hierarchy and rid not in known:
            skipped.append(rid)
        else:
            regions[rid] = region_metrics(obj)

    region_meta = _region_meta_fn(area_map)
    region_rows, region_tidy = build_tables(regions, region_meta, snapshot_date)
    district_rows, district_tidy = build_tables(districts, _district_meta_fn, snapshot_date)
    return {
        "regions": regions,
        "districts": districts,
        "skipped": skipped,
        "region_meta": region_meta,
        "region_rows": region_rows,
        "region_tidy": region_tidy,
        "district_rows": district_rows,
        "district_tidy": district_tidy,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Analyze hh.ru career-stats JSON.")
    parser.add_argument("--input", default=None,
                        help="JSON produced by fetch_stats.py "
                             "(default: newest data/stats_{country}_*.json)")
    parser.add_argument("--country", required=True, type=str.lower,
                        choices=sorted(COUNTRY_ROOTS), help="ru, kz or by")
    parser.add_argument("--output-dir", default=str(ANALYSIS_DIR),
                        help="base output directory (default: repo analysis/)")
    parser.add_argument("--areas", default=None,
                        help="raw /areas JSON (default: newest data/areas_*.json)")
    parser.add_argument("--map-source", choices=("hhru", "geojson"), default="geojson",
                        help="map source: 'geojson' (merged regions+cities, default) "
                             "or 'hhru' (stats.hh.ru map)")
    parser.add_argument("--geojson", default=None,
                        help="local GeoJSON file (for --map-source geojson)")
    parser.add_argument("--geojson-url", default=None,
                        help="GeoJSON URL to fetch (for --map-source geojson)")
    parser.add_argument("--geojson-cache", default=None,
                        help="optional path to cache the map GeoJSON")
    parser.add_argument("--no-maps", action="store_true", help="skip choropleth maps")
    return parser


def main() -> None:
    args = build_parser().parse_args()

    input_path = args.input or latest_dated_file(DATA_DIR, f"stats_{args.country}_")
    if input_path is None:
        raise SystemExit(
            f"No data/stats_{args.country}_*.json found; run "
            f"fetch_stats.py --country {args.country} first."
        )
    areas_path = args.areas or latest_dated_file(DATA_DIR, "areas_")

    data = load_stats_file(input_path)

    root = COUNTRY_ROOTS[args.country]
    out_root = os.path.join(args.output_dir, COUNTRY_FOLDER[args.country])
    statistics_dir = os.path.join(out_root, "statistics")
    districts_dir = os.path.join(out_root, "federal_districts")
    regions_dir = os.path.join(out_root, "regions")
    for d in (args.output_dir, statistics_dir, districts_dir, regions_dir):
        os.makedirs(d, exist_ok=True)

    try:
        area_map = load_area_map(str(areas_path) if areas_path else None)
    except Exception as exc:  # noqa: BLE001
        print(f"Could not load /areas ({exc}); using ids as names", file=sys.stderr)
        area_map = {}

    # ---- country ----
    country_metrics = region_metrics(data.get(root) or {})
    if not country_metrics:
        raise SystemExit(
            f"Country root '{root}' is not present in the input file. "
            "The file may be incomplete (truncated download)."
        )
    country_abs = build_wide_rows(country_metrics, METRIC_ORDER)
    country_rel = build_wide_rows(country_metrics, REL_ORDER)
    write_csv(os.path.join(statistics_dir, "country_timeseries.csv"),
              country_abs, ["date"] + METRIC_ORDER)
    write_csv(os.path.join(statistics_dir, "country_relative_timeseries.csv"),
              country_rel, ["date"] + REL_ORDER)

    snapshot_date = snapshot_label(country_abs)

    # ---- regions (known areas, excluding the country root) & federal districts ----
    collected = collect_regions(data, root, area_map, snapshot_date)
    regions = collected["regions"]
    districts = collected["districts"]
    skipped = collected["skipped"]
    region_meta = collected["region_meta"]
    region_rows = collected["region_rows"]
    region_tidy = collected["region_tidy"]
    district_rows = collected["district_rows"]
    district_tidy = collected["district_tidy"]

    write_csv(os.path.join(regions_dir, "regions_latest.csv"),
              region_rows,
              ["region_id", "name", "level", "parent", "parent_name", "date"] + ALL_METRIC_ORDER)
    write_csv(os.path.join(regions_dir, "regions_timeseries.csv"),
              region_tidy,
              ["region_id", "name", "level", "date", "metric", "value"])

    # ---- federal districts ----
    write_csv(os.path.join(districts_dir, "federal_districts_latest.csv"),
              district_rows,
              ["region_id", "name", "level", "date"] + ALL_METRIC_ORDER)
    write_csv(os.path.join(districts_dir, "federal_districts_timeseries.csv"),
              district_tidy,
              ["region_id", "name", "level", "date", "metric", "value"])

    # ---- charts ----
    build_charts(country_abs, country_rel, region_rows, data, root,
                 statistics_dir, regions_dir,
                 currency=COUNTRY_CURRENCY.get(args.country, "₽"))
    if not args.no_maps:
        try:
            geo, mode = load_map_geojson(args.map_source, args.country,
                                         args.geojson, args.geojson_url, args.geojson_cache)
            map_path = os.path.join(out_root, "map.html")
            unmatched = build_maps(region_rows, map_path, geo, mode)
            if unmatched:
                print(f"Regions not shown as polygons on the '{mode}' map: "
                      f"{', '.join(unmatched)}")

            # IT-only map (profarea 11) next to the full one.
            it_metrics = {rid: region_metrics(data[rid], "11") for rid in regions}
            it_rows, _ = build_tables(it_metrics, region_meta, snapshot_date)
            map_it_path = os.path.join(out_root, "map_it.html")
            build_maps(it_rows, map_it_path, geo, mode, title_suffix=" — ИТ")
        except Exception as exc:  # noqa: BLE001
            print(f"Could not build maps ({exc}); skipping", file=sys.stderr)

    print(f"Country rows: {len(country_abs)} | regions: {len(region_rows)} | "
          f"districts: {len(district_rows)} | tidy rows: {len(region_tidy) + len(district_tidy)}")
    if skipped:
        print(f"Skipped {len(skipped)} unknown entries: {', '.join(sorted(skipped))}")
    print(f"Snapshot date: {snapshot_date}")
    print(f"Written to: {os.path.abspath(out_root)}")


if __name__ == "__main__":
    main()
