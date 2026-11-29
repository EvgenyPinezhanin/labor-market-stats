import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import common


def test_parse_date_from_name():
    assert common.parse_date_from_name("stats_ru_2026-11-29.json") == date(2026, 11, 29)
    assert common.parse_date_from_name("areas_2026-01-05.json") == date(2026, 1, 5)
    assert common.parse_date_from_name("stats_ru.json") is None
    assert common.parse_date_from_name("stats_ru_backup.json") is None


def test_latest_dated_file_picks_newest_with_prefix(tmp_path):
    (tmp_path / "stats_ru_2026-11-01.json").write_text("{}")
    (tmp_path / "stats_ru_2026-11-29.json").write_text("{}")
    (tmp_path / "stats_ru_2026-11-15.json").write_text("{}")
    (tmp_path / "stats_kz_2026-11-30.json").write_text("{}")  # other country, ignored
    (tmp_path / "README.txt").write_text("x")                   # undated, ignored
    assert common.latest_dated_file(tmp_path, "stats_ru_").name == "stats_ru_2026-11-29.json"


def test_latest_dated_file_returns_none_when_empty(tmp_path):
    assert common.latest_dated_file(tmp_path, "areas_") is None


def test_load_stats_file_raises_clean_error_on_truncated_json(tmp_path):
    bad = tmp_path / "stats_ru_2026-11-29.json"
    bad.write_text('{"truncated": ')  # simulates an aborted fetch
    with pytest.raises(SystemExit) as excinfo:
        common.load_stats_file(bad)
    message = str(excinfo.value)
    assert "incomplete" in message.lower()
    assert "fetch_stats" in message
