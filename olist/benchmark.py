"""Query-tuning benchmark: EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) before vs. after indexes.

Method
------
1. Derive query parameters from the loaded data (top seller, last full month, last 30 days of reviews).
2. Drop every secondary index named in sql/05_indexes.sql, ANALYZE -> "before".
3. Per query: 1 warm-up run (discarded) + 5 measured runs of
   EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON); report the median Execution Time,
   shared buffers hit/read of the median run, and every scan node in the plan.
4. Apply sql/05_indexes.sql (CREATE INDEX ... ; ANALYZE) -> re-run -> "after".
5. Print a Before vs. After Markdown table; save JSON + Markdown to reports/.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import statistics
from typing import Any, Iterator

import psycopg
from psycopg import sql

from olist.config import REPORTS_DIR
from olist.db import connect, server_version
from olist.sqlfiles import load_named_queries, read_sql

INDEX_FILE = "05_indexes.sql"
QUERY_FILE = "05_benchmark_queries.sql"
_INDEX_NAME = re.compile(r"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+(\w+)", re.IGNORECASE)
_TITLE = re.compile(r"^--\s*title:\s*(.+)$", re.MULTILINE)
INDEX_SCAN_TYPES = {"Index Scan", "Index Only Scan", "Bitmap Index Scan"}


# ---------------------------------------------------------------------------
# Queries, parameters and indexes
# ---------------------------------------------------------------------------
def benchmark_queries() -> dict[str, str]:
    return load_named_queries(QUERY_FILE)


def query_title(name: str) -> str:
    match = _TITLE.search(benchmark_queries()[name])
    return match.group(1).strip() if match else name


def secondary_index_names() -> list[str]:
    return _INDEX_NAME.findall(read_sql(INDEX_FILE))


def drop_secondary_indexes(conn: psycopg.Connection) -> None:
    for name in secondary_index_names():
        conn.execute(sql.SQL("DROP INDEX IF EXISTS {}").format(sql.Identifier(name)))
    for table in ("order_items", "order_reviews", "orders", "customers"):
        conn.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(table)))


def apply_indexes(conn: psycopg.Connection) -> None:
    conn.execute(read_sql(INDEX_FILE))


def existing_indexes(conn: psycopg.Connection) -> list[dict[str, str]]:
    rows = conn.execute("""
        SELECT indexname, tablename, indexdef,
               pg_size_pretty(pg_relation_size(format('%%I.%%I', schemaname, indexname)::regclass)) AS size
        FROM pg_indexes
        WHERE schemaname = 'public' AND indexname = ANY(%s)
        ORDER BY indexname""", (secondary_index_names(),)).fetchall()
    return [{"name": r[0], "table": r[1], "definition": r[2], "size": r[3]} for r in rows]


def derive_params(conn: psycopg.Connection) -> dict[str, Any]:
    seller_id, = conn.execute("""
        SELECT seller_id FROM order_items
        GROUP BY seller_id ORDER BY COUNT(*) DESC, seller_id LIMIT 1""").fetchone()
    last_ts, = conn.execute("SELECT MAX(order_purchase_timestamp) FROM orders").fetchone()
    last_review, = conn.execute("SELECT MAX(review_creation_date) FROM order_reviews").fetchone()
    last_day = last_ts.date()
    # Latest calendar month with "normal" volume (>= 50% of the median month):
    # real Olist data trails off to a handful of orders in Sep/Oct 2018.
    month_start, = conn.execute("""
        WITH m AS (
            SELECT DATE_TRUNC('month', order_purchase_timestamp)::date AS month, COUNT(*) AS n
            FROM orders GROUP BY 1)
        SELECT MAX(month) FROM m
        WHERE n >= 0.5 * (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY n) FROM m)""").fetchone()
    month_end = (month_start + dt.timedelta(days=32)).replace(day=1)
    review_end = last_review.date() + dt.timedelta(days=1)
    return {
        "seller_id": seller_id.strip(),
        "seller_window_start": last_day - dt.timedelta(days=90),
        "seller_window_end": last_day + dt.timedelta(days=30),   # shipping limit is after purchase
        "state": "RJ",
        "month_start": month_start,
        "month_end": month_end,
        "review_window_start": review_end - dt.timedelta(days=30),
        "review_window_end": review_end,
    }


def render(name: str, params: dict[str, Any]) -> sql.Composed:
    body = benchmark_queries()[name]
    return sql.SQL(body).format(**{k: sql.Literal(v) for k, v in params.items()})


# ---------------------------------------------------------------------------
# EXPLAIN parsing
# ---------------------------------------------------------------------------
def explain(conn: psycopg.Connection, name: str, params: dict[str, Any], analyze: bool = True) -> dict:
    opts = "ANALYZE, BUFFERS, FORMAT JSON" if analyze else "FORMAT JSON"
    stmt = sql.SQL("EXPLAIN ({}) ").format(sql.SQL(opts)) + render(name, params)
    doc = conn.execute(stmt).fetchone()[0]
    if isinstance(doc, str):
        doc = json.loads(doc)
    return doc[0]


def walk(node: dict) -> Iterator[dict]:
    yield node
    for child in node.get("Plans", []):
        yield from walk(child)


def scan_nodes(plan: dict) -> list[dict[str, str | None]]:
    return [{"node_type": n["Node Type"], "relation": n.get("Relation Name"), "index": n.get("Index Name")}
            for n in walk(plan["Plan"]) if "Scan" in n["Node Type"]]


def describe_scans(scans: list[dict]) -> str:
    seen: list[str] = []
    for s in scans:
        if s["node_type"] == "Bitmap Heap Scan":
            continue  # its Bitmap Index Scan child names the index
        label = f"{s['node_type']}({s['index'] or s['relation']})"
        if label not in seen:
            seen.append(label)
    return ", ".join(seen)


def uses_index(plan: dict, index_name: str) -> bool:
    return any(n["Node Type"] in INDEX_SCAN_TYPES and n.get("Index Name") == index_name
               for n in walk(plan["Plan"]))


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------
def measure(conn: psycopg.Connection, name: str, params: dict[str, Any],
            runs: int = 5, warmup: int = 1) -> dict:
    for _ in range(warmup):
        explain(conn, name, params)
    samples = []
    for _ in range(runs):
        plan = explain(conn, name, params)
        root = plan["Plan"]
        samples.append({
            "execution_ms": plan["Execution Time"],
            "planning_ms": plan["Planning Time"],
            "shared_hit": root.get("Shared Hit Blocks", 0),
            "shared_read": root.get("Shared Read Blocks", 0),
            "plan": plan,
        })
    times = [s["execution_ms"] for s in samples]
    median = statistics.median(times)
    rep = min(samples, key=lambda s: abs(s["execution_ms"] - median))
    scans = scan_nodes(rep["plan"])
    return {
        "median_ms": round(median, 3),
        "min_ms": round(min(times), 3),
        "max_ms": round(max(times), 3),
        "runs_ms": [round(t, 3) for t in times],
        "planning_median_ms": round(statistics.median(s["planning_ms"] for s in samples), 3),
        "shared_hit": rep["shared_hit"],
        "shared_read": rep["shared_read"],
        "rows": rep["plan"]["Plan"].get("Actual Rows"),
        "scans": scans,
        "scan_summary": describe_scans(scans),
        "top_node": rep["plan"]["Plan"]["Node Type"],
        "plan": rep["plan"],
    }


def run_benchmark(runs: int = 5, warmup: int = 1, save: bool = True, verbose: bool = True) -> dict:
    names = list(benchmark_queries())
    with connect(autocommit=True) as conn:
        params = derive_params(conn)
        if verbose:
            print("[bench] parameters:", {k: str(v) for k, v in params.items()})
        drop_secondary_indexes(conn)
        before = {}
        for n in names:
            before[n] = measure(conn, n, params, runs, warmup)
            if verbose:
                print(f"[bench] BEFORE {n:<26} median {before[n]['median_ms']:>9.3f} ms  {before[n]['scan_summary']}")
        apply_indexes(conn)
        after = {}
        for n in names:
            after[n] = measure(conn, n, params, runs, warmup)
            if verbose:
                print(f"[bench] AFTER  {n:<26} median {after[n]['median_ms']:>9.3f} ms  {after[n]['scan_summary']}")
        indexes = existing_indexes(conn)

    queries = []
    for n in names:
        b, a = before[n], after[n]
        queries.append({
            "id": n,
            "title": query_title(n),
            "sql": benchmark_queries()[n],
            "before": b,
            "after": a,
            "reduction_ms": round(b["median_ms"] - a["median_ms"], 3),
            "reduction_pct": round(100.0 * (b["median_ms"] - a["median_ms"]) / b["median_ms"], 2),
            "speedup": round(b["median_ms"] / a["median_ms"], 2) if a["median_ms"] > 0 else None,
        })
    result = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "postgres_version": server_version(),
        "method": f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON); {warmup} warm-up run discarded, "
                  f"median of {runs} measured runs",
        "params": {k: str(v) for k, v in params.items()},
        "indexes": indexes,
        "queries": queries,
    }
    markdown = to_markdown(result)
    if verbose:
        print()
        print(markdown)
    if save:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        (REPORTS_DIR / "benchmark_results.json").write_text(json.dumps(result, indent=2, default=str),
                                                            encoding="utf-8")
        (REPORTS_DIR / "benchmark.md").write_text(markdown + "\n", encoding="utf-8")
    return result


def to_markdown(result: dict) -> str:
    lines = [
        "| Query | Before (ms) | After (ms) | Reduction (ms) | Speedup | Buffers hit/read before | "
        "Buffers hit/read after | Plan before | Plan after |",
        "|---|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for q in result["queries"]:
        b, a = q["before"], q["after"]
        lines.append(
            f"| {q['title']} | {b['median_ms']:,.2f} | {a['median_ms']:,.2f} | {q['reduction_ms']:,.2f} | "
            f"**{q['speedup']:,.1f}x faster** | {b['shared_hit']:,}/{b['shared_read']:,} | "
            f"{a['shared_hit']:,}/{a['shared_read']:,} | {b['scan_summary']} | {a['scan_summary']} |")
    lines.append("")
    lines.append(f"_{result['method']}. PostgreSQL {result['postgres_version']}._")
    return "\n".join(lines)
