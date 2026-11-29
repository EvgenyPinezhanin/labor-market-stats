import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import analyze_stats
import common


def test_output_dir_default_is_repo_analysis():
    """--output-dir must default to the repo's analysis/ dir, not CWD."""
    parser = analyze_stats.build_parser()
    assert parser.get_default("output_dir") == str(common.ANALYSIS_DIR)
