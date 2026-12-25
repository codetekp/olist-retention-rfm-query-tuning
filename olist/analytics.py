"""Run the analytical SQL (sql/02-04) and return pandas DataFrames.

    python -m olist.analytics      # print every report and save CSVs to reports/
"""
from __future__ import annotations

import sys

import pandas as pd
from sqlalchemy import Engine, text

from olist.config import REPORTS_DIR
from olist.db import get_engine
from olist.sqlfiles import load_named_queries

RFM_FILE = "02_rfm_segmentation.sql"
COHORT_FILE = "03_cohort_retention.sql"
GROWTH_FILE = "04_growth_and_sla.sql"
VIEW_FILES = (RFM_FILE, COHORT_FILE)


def ensure_views(engine: Engine | None = None) -> None:
    """(Re)create the analytics.* views defined in the `create_*` blocks."""
    engine = engine or get_engine()
    with engine.begin() as conn:
        for fname in VIEW_FILES:
            for name, body in load_named_queries(fname).items():
                if name.startswith("create_"):
                    conn.execute(text(body))


def run_named(fname: str, name: str, engine: Engine | None = None) -> pd.DataFrame:
    engine = engine or get_engine()
    query = load_named_queries(fname)[name]
    with engine.connect() as conn:
        return pd.read_sql(text(query), conn, coerce_float=True)


# --- RFM ---------------------------------------------------------------------
def rfm_segment_summary(engine: Engine | None = None) -> pd.DataFrame:
    return run_named(RFM_FILE, "rfm_segment_summary", engine)


def rfm_score_grid(engine: Engine | None = None) -> pd.DataFrame:
    return run_named(RFM_FILE, "rfm_score_grid", engine)


def customer_identity_check(engine: Engine | None = None) -> pd.DataFrame:
    return run_named(RFM_FILE, "customer_identity_check", engine)


# --- Cohorts -----------------------------------------------------------------
def cohort_retention_matrix(engine: Engine | None = None) -> pd.DataFrame:
    return run_named(COHORT_FILE, "cohort_retention_matrix", engine)


def cohort_retention_long(engine: Engine | None = None) -> pd.DataFrame:
    return run_named(COHORT_FILE, "cohort_retention_long", engine)


def cohort_average_curve(engine: Engine | None = None) -> pd.DataFrame:
    return run_named(COHORT_FILE, "cohort_average_curve", engine)


# --- Growth & SLA ------------------------------------------------------------
def monthly_revenue_growth(engine: Engine | None = None) -> pd.DataFrame:
    return run_named(GROWTH_FILE, "monthly_revenue_growth", engine)


def state_late_delivery(engine: Engine | None = None) -> pd.DataFrame:
    return run_named(GROWTH_FILE, "state_late_delivery", engine)


def review_impact_by_delivery(engine: Engine | None = None) -> pd.DataFrame:
    return run_named(GROWTH_FILE, "review_impact_by_delivery", engine)


def review_on_time_vs_late(engine: Engine | None = None) -> pd.DataFrame:
    return run_named(GROWTH_FILE, "review_on_time_vs_late", engine)


def kpis(engine: Engine | None = None) -> dict:
    engine = engine or get_engine()
    with engine.connect() as conn:
        row = conn.execute(text("""
            SELECT
              (SELECT COUNT(*) FROM orders)                                        AS orders,
              (SELECT COUNT(*) FROM orders WHERE order_status = 'delivered')       AS delivered_orders,
              (SELECT COUNT(DISTINCT customer_unique_id) FROM customers)           AS unique_customers,
              (SELECT SUM(oi.price + oi.freight_value) FROM order_items oi
                 JOIN orders o ON o.order_id = oi.order_id
                WHERE o.order_status = 'delivered')                                AS delivered_revenue,
              (SELECT ROUND(100.0 * AVG((n > 1)::int), 2) FROM (
                   SELECT c.customer_unique_id, COUNT(*) AS n
                   FROM orders o JOIN customers c ON c.customer_id = o.customer_id
                   WHERE o.order_status = 'delivered'
                   GROUP BY c.customer_unique_id) t)                               AS repeat_customer_pct,
              (SELECT ROUND(AVG(review_score)::numeric, 3) FROM order_reviews)     AS avg_review_score
        """)).mappings().one()
    return {k: (float(v) if v is not None and not isinstance(v, int) else v) for k, v in row.items()}


REPORTS = {
    "rfm_segment_summary": rfm_segment_summary,
    "customer_identity_check": customer_identity_check,
    "cohort_retention_matrix": cohort_retention_matrix,
    "cohort_average_curve": cohort_average_curve,
    "monthly_revenue_growth": monthly_revenue_growth,
    "state_late_delivery": state_late_delivery,
    "review_impact_by_delivery": review_impact_by_delivery,
    "review_on_time_vs_late": review_on_time_vs_late,
}


def main() -> int:
    engine = get_engine()
    ensure_views(engine)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    pd.set_option("display.width", 200)
    print("KPIs:", kpis(engine))
    for name, fn in REPORTS.items():
        df = fn(engine)
        df.to_csv(REPORTS_DIR / f"{name}.csv", index=False)
        print(f"\n### {name}  ({len(df)} rows)")
        shown = df if len(df) <= 30 else pd.concat([df.head(12), df.tail(12)])
        print(shown.to_markdown(index=False, floatfmt=",.2f"))
    print(f"\nSaved {len(REPORTS)} CSV reports to {REPORTS_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
