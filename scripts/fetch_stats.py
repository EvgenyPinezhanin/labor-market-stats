#!/usr/bin/env python3
"""Download the hh.ru career-stats JSON for one country from stats.hh.ru.

The endpoint returns a large JSON (tens of MB for RU), so the download is
streamed to disk, resumed with HTTP Range when the server supports it, and
verified by parsing the result before declaring success.

Usage:
    python fetch_stats.py --country ru --output data/stats_ru.json

Notes:
    * hh.ru sits behind DDoS-Guard. A burst of requests from one IP may get
      a 503 challenge; the script retries with exponential backoff and prints
      a hint. From a normal IP a single polite request usually works.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import requests

from common import default_stats_path, default_areas_path

COUNTRIES = {"ru": "RU", "kz": "KZ", "by": "BY"}
URL_TEMPLATE = "https://stats.hh.ru/api/v1/data/{code}"
AREAS_URL = "https://api.hh.ru/areas"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36 hh-stats/1.0"
)
CHUNK = 1 << 20  # 1 MiB


def _sleep(attempt: int, base: float = 5.0) -> None:
    delay = min(base * (2 ** (attempt - 1)), 120.0)
    print(f"  waiting {delay:.0f}s before retry...", file=sys.stderr)
    time.sleep(delay)


def _load_json(path: str):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _valid_json(path: str) -> bool:
    try:
        _load_json(path)
        return True
    except (OSError, json.JSONDecodeError):
        return False


def _is_ddos_guard(resp: requests.Response) -> bool:
    server = resp.headers.get("server", "").lower()
    return resp.status_code == 503 and "ddos-guard" in server


def download(country: str, output: str, retries: int = 8, timeout: int = 300) -> None:
    code = COUNTRIES[country.lower()]
    url = URL_TEMPLATE.format(code=code)
    out_dir = os.path.dirname(os.path.abspath(output))
    os.makedirs(out_dir, exist_ok=True)

    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        existing = os.path.getsize(output) if os.path.exists(output) else 0
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        mode = "wb"
        if existing:
            # Try to resume a partial download.
            headers["Range"] = f"bytes={existing}-"
            mode = "ab"
            print(f"[attempt {attempt}/{retries}] resuming from {existing} bytes")

        try:
            resp = requests.get(url, headers=headers, timeout=timeout, stream=True)
        except requests.RequestException as exc:
            last_err = exc
            print(f"[attempt {attempt}/{retries}] network error: {exc}", file=sys.stderr)
            _sleep(attempt)
            continue

        if resp.status_code == 416:
            # Range not satisfiable: either file is complete or server rejected it.
            if _valid_json(output):
                print(f"Already complete: {output} ({os.path.getsize(output)} bytes)")
                return
            os.remove(output)
            _sleep(attempt)
            continue

        if resp.status_code == 200:
            mode = "wb"  # server ignored Range -> restart cleanly
        elif resp.status_code == 206:
            pass  # resuming
        elif _is_ddos_guard(resp):
            last_err = RuntimeError("DDoS-Guard 503 challenge")
            print(
                f"[attempt {attempt}/{retries}] hh.ru DDoS-Guard challenge (503). "
                "Wait a few minutes or run from another IP.",
                file=sys.stderr,
            )
            _sleep(attempt, base=15.0)
            continue
        else:
            last_err = RuntimeError(f"HTTP {resp.status_code}")
            print(f"[attempt {attempt}/{retries}] HTTP {resp.status_code}", file=sys.stderr)
            _sleep(attempt)
            continue

        try:
            with open(output, mode) as fh:
                for chunk in resp.iter_content(chunk_size=CHUNK):
                    if chunk:
                        fh.write(chunk)
        except requests.RequestException as exc:
            last_err = exc
            print(
                f"[attempt {attempt}/{retries}] stream interrupted at "
                f"{os.path.getsize(output)} bytes: {exc}",
                file=sys.stderr,
            )
            _sleep(attempt)
            continue

        if _valid_json(output):
            data = _load_json(output)
            print(f"Saved {output}: {len(data)} regions, {os.path.getsize(output)} bytes")
            return

        last_err = RuntimeError("incomplete/invalid JSON")
        print(
            f"[attempt {attempt}/{retries}] file is not valid JSON yet "
            f"({os.path.getsize(output)} bytes), retrying...",
            file=sys.stderr,
        )
        _sleep(attempt)

    raise SystemExit(f"Failed to download '{country}' after {retries} attempts: {last_err}")


def download_areas(output: str) -> None:
    """Download the raw /areas dictionary (returns all countries) to ``output``."""
    out_dir = os.path.dirname(os.path.abspath(output))
    os.makedirs(out_dir, exist_ok=True)
    resp = requests.get(
        AREAS_URL,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=120,
    )
    resp.raise_for_status()
    with open(output, "w", encoding="utf-8") as fh:
        json.dump(resp.json(), fh, ensure_ascii=False)
    print(f"Saved areas: {output} ({os.path.getsize(output)} bytes)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Download hh.ru career-stats JSON.")
    parser.add_argument("--country", required=True, type=str.lower, choices=sorted(COUNTRIES),
                        help="ru, kz or by")
    parser.add_argument("--output", default=None,
                        help="output JSON path (default: data/stats_{country}_{today}.json)")
    parser.add_argument("--areas-output", default=None,
                        help="path to save the /areas dictionary (default: data/areas_{today}.json)")
    parser.add_argument("--retries", type=int, default=8)
    parser.add_argument("--timeout", type=int, default=300, help="per-read timeout, seconds")
    args = parser.parse_args()
    output = args.output or str(default_stats_path(args.country))
    areas_output = args.areas_output or str(default_areas_path())
    download(args.country, output, args.retries, args.timeout)
    download_areas(areas_output)


if __name__ == "__main__":
    main()
