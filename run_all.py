"""One command, full pipeline:

    python run_all.py                 # Docker up -> ETL -> analytics -> benchmark -> tests
    python run_all.py --data raw      # force real Kaggle CSVs from data/raw/
    python run_all.py --dashboard     # ...and then launch the Streamlit dashboard

--data auto (default) loads data/raw/ when all 9 Kaggle files are present,
otherwise generates the 100K-order synthetic dataset.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from olist.config import OLIST_FILES, RAW_DIR  # noqa: E402

PY = sys.executable


def banner(text: str) -> None:
    print("\n" + "=" * 100 + f"\n>>> {text}\n" + "=" * 100, flush=True)


def run(title: str, cmd: list[str], timings: list[tuple[str, float]]) -> None:
    banner(title)
    t0 = time.perf_counter()
    result = subprocess.run(cmd, cwd=ROOT)
    elapsed = time.perf_counter() - t0
    timings.append((title, elapsed))
    if result.returncode != 0:
        print(f"\n[run_all] step failed: {title} (exit {result.returncode})", file=sys.stderr)
        sys.exit(result.returncode)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", choices=["auto", "synthetic", "raw"], default="auto")
    parser.add_argument("--skip-docker", action="store_true", help="PostgreSQL is already running")
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--runs", type=int, default=5, help="measured benchmark runs per query")
    parser.add_argument("--dashboard", action="store_true", help="launch Streamlit at the end")
    args = parser.parse_args()

    source = args.data
    if source == "auto":
        source = "raw" if all((RAW_DIR / f).exists() for f in OLIST_FILES.values()) else "synthetic"

    timings: list[tuple[str, float]] = []
    t_all = time.perf_counter()
    if not args.skip_docker:
        run("1/5  Start PostgreSQL 18 (docker compose up -d --wait)",
            ["docker", "compose", "up", "-d", "--wait"], timings)
    etl_cmd = [PY, "-m", "etl.load_data"] + (["--synthetic"] if source == "synthetic" else [])
    run(f"2/5  ETL ({source})", etl_cmd, timings)
    run("3/5  Analytics: RFM, cohorts, growth & SLA", [PY, "-m", "olist.analytics"], timings)
    run("4/5  Index benchmark (EXPLAIN ANALYZE before/after)",
        [PY, "sql/05_indexing_benchmark.py", "--runs", str(args.runs)], timings)
    if not args.skip_tests:
        run("5/5  Test suite (pytest)", [PY, "-m", "pytest", "-q"], timings)

    banner("Pipeline complete")
    for title, secs in timings:
        print(f"  {secs:7.1f}s  {title}")
    print(f"  {time.perf_counter() - t_all:7.1f}s  TOTAL")
    print("\nReports: reports/   |   Dashboard: python -m streamlit run app.py")

    if args.dashboard:
        banner("Launching Streamlit dashboard (Ctrl+C to stop)")
        return subprocess.call([PY, "-m", "streamlit", "run", "app.py"], cwd=ROOT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
