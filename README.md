# labor-market-stats

Collect and analyze labor-market statistics (vacancies, resumes, hh.index) and render them as CSVs and interactive Plotly charts/maps.

Supported countries: **Russia (`ru`)**, **Kazakhstan (`kz`)**, **Belarus (`by`)**.

## Requirements

```bash
pip install --user --break-system-packages requests plotly shapely topojson pytest
```

## Usage

```bash
# 1. Download the raw stats (and the shared /areas dictionary)
python3 scripts/fetch_stats.py --country ru   # -> data/stats_ru_YYYY-MM-DD.json
python3 scripts/fetch_stats.py --country kz
python3 scripts/fetch_stats.py --country by

# 2. Build the canonical map assets (regions + city points) under geojson/
#    (build ru first: it is the border reference for kz/by)
python3 scripts/merge_geojson.py --country ru   # -> geojson/russia.geojson
python3 scripts/merge_geojson.py --country kz   # -> geojson/kazakhstan.geojson (aligned to ru)
python3 scripts/merge_geojson.py --country by   # -> geojson/belarus.geojson (aligned to ru)

# 3. Per-country analysis: CSVs, charts and a map in analysis/<Country>/
python3 scripts/analyze_stats.py --country ru    # analysis/Russia/{statistics,federal_districts,regions,map.html,map_it.html}
python3 scripts/analyze_stats.py --country kz    # analysis/Kazakhstan/...
python3 scripts/analyze_stats.py --country by    # analysis/Belarus/...

# 4. Combined map (all three countries, with country labels/outlines)
python3 scripts/build_world_map.py               # analysis/world.html, analysis/world_it.html
```

`analyze_stats.py` auto-picks the newest `data/stats_<country>_*.json` and `data/areas_*.json`.
Maps use `geojson/<country>.geojson` (default `--map-source geojson`); raw sources live in `geojson/sources/`.

## Data sources

* Statistics: `https://stats.hh.ru/api/v1/data/{RU|KZ|BY}` (same schema for all three countries).
* Region areas: `https://api.hh.ru/areas`.
* Map geometry: Russia — [click_that_hood](https://github.com/codeforgermany/click_that_hood) base plus hh.ru's own map; Kazakhstan/Belarus — hh.ru `mapGeo.json` (`https://stats.hh.ru/geo/<code>/mapGeo.json`), which shares the stats' region names.
