"""Before/after index benchmark for the 3 queries in sql/05_benchmark_queries.sql.

    python sql/05_indexing_benchmark.py            # 1 warm-up + 5 measured runs per query
    python sql/05_indexing_benchmark.py --runs 9

Drops the secondary indexes defined in sql/05_indexes.sql, measures every query
with EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON), applies the indexes + ANALYZE,
re-measures, and prints a Before vs. After Markdown table (also saved to
reports/benchmark.md and reports/benchmark_results.json). The logic lives in
olist/benchmark.py so the tests and the dashboard reuse it.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from olist.benchmark import run_benchmark  # noqa: E402
from olist.db import wait_for_db  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=5, help="measured runs per query (median reported)")
    parser.add_argument("--warmup", type=int, default=1, help="discarded warm-up runs per query")
    args = parser.parse_args()
    wait_for_db()
    run_benchmark(runs=args.runs, warmup=args.warmup)
    return 0


if __name__ == "__main__":
    sys.exit(main())
