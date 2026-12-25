"""Database test-suite: 3NF integrity, PK uniqueness, RFM reconciliation, cohorts, index usage.

Requires a loaded database (`python run_all.py` or `python -m etl.load_data --synthetic`).
"""
from __future__ import annotations

from decimal import Decimal

import psycopg
import pytest
from psycopg import errors

from olist.benchmark import (INDEX_SCAN_TYPES, apply_indexes, derive_params, explain,
                             scan_nodes, secondary_index_names, uses_index)
from olist.sqlfiles import load_named_queries

TABLES = [
    "product_category_name_translation", "geolocation", "customers", "sellers", "products",
    "orders", "order_items", "order_payments", "order_reviews",
]

PRIMARY_KEYS = {
    "product_category_name_translation": ["product_category_name"],
    "geolocation": ["geolocation_zip_code_prefix"],
    "customers": ["customer_id"],
    "sellers": ["seller_id"],
    "products": ["product_id"],
    "orders": ["order_id"],
    "order_items": ["order_id", "order_item_id"],
    "order_payments": ["order_id", "payment_sequential"],
    "order_reviews": ["review_id"],
}

# (child table, child column, parent table, parent column)
FOREIGN_KEYS = [
    ("customers", "customer_zip_code_prefix", "geolocation", "geolocation_zip_code_prefix"),
    ("sellers", "seller_zip_code_prefix", "geolocation", "geolocation_zip_code_prefix"),
    ("products", "product_category_name", "product_category_name_translation", "product_category_name"),
    ("orders", "customer_id", "customers", "customer_id"),
    ("order_items", "order_id", "orders", "order_id"),
    ("order_items", "product_id", "products", "product_id"),
    ("order_items", "seller_id", "sellers", "seller_id"),
    ("order_payments", "order_id", "orders", "order_id"),
    ("order_reviews", "order_id", "orders", "order_id"),
]


def scalar(conn: psycopg.Connection, query: str, params=None):
    return conn.execute(query, params).fetchone()[0]


# ---------------------------------------------------------------------------
# Platform & schema
# ---------------------------------------------------------------------------
def test_running_on_postgresql_18(conn):
    assert int(scalar(conn, "SHOW server_version_num")) >= 180000


@pytest.mark.parametrize("table", TABLES)
def test_every_table_is_loaded(conn, table):
    assert scalar(conn, f"SELECT COUNT(*) FROM {table}") > 0


def test_olist_scale(conn):
    assert scalar(conn, "SELECT COUNT(*) FROM orders") >= 99_000
    assert scalar(conn, "SELECT COUNT(*) FROM order_items") >= 112_000


@pytest.mark.parametrize("table", TABLES)
def test_primary_key_declared(conn, table):
    cols = conn.execute("""
        SELECT array_agg(a.attname ORDER BY k.ord)
        FROM pg_constraint c
        CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord)
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
        WHERE c.conrelid = %s::regclass AND c.contype = 'p'""", (table,)).fetchone()[0]
    assert cols == PRIMARY_KEYS[table]


@pytest.mark.parametrize("table", TABLES)
def test_zero_duplicate_primary_keys(conn, table):
    cols = ", ".join(PRIMARY_KEYS[table])
    total, distinct = conn.execute(
        f"SELECT COUNT(*), COUNT(DISTINCT ({cols})) FROM {table}").fetchone()
    assert total == distinct


@pytest.mark.parametrize("child,col,parent,pcol", FOREIGN_KEYS)
def test_foreign_key_declared_and_validated(conn, child, col, parent, pcol):
    validated = conn.execute("""
        SELECT bool_and(c.convalidated)
        FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
        WHERE c.contype = 'f' AND c.conrelid = %s::regclass
          AND c.confrelid = %s::regclass AND a.attname = %s""", (child, parent, col)).fetchone()[0]
    assert validated is True, f"missing/unvalidated FK {child}.{col} -> {parent}.{pcol}"


@pytest.mark.parametrize("child,col,parent,pcol", FOREIGN_KEYS)
def test_referential_integrity_no_orphans(conn, child, col, parent, pcol):
    orphans = scalar(conn, f"""
        SELECT COUNT(*) FROM {child} c
        WHERE c.{col} IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM {parent} p WHERE p.{pcol} = c.{col})""")
    assert orphans == 0


def test_check_constraint_rejects_review_score_out_of_range(conn, tx):
    order_id = scalar(conn, "SELECT order_id FROM orders LIMIT 1")
    with pytest.raises(errors.CheckViolation):
        tx.execute("""INSERT INTO order_reviews (review_id, order_id, review_score, review_creation_date)
                      VALUES ('ffffffffffffffffffffffffffffffff', %s, 6, now())""", (order_id,))


def test_check_constraint_rejects_negative_price(conn, tx):
    order_id, product_id, seller_id = conn.execute(
        "SELECT order_id, product_id, seller_id FROM order_items LIMIT 1").fetchone()
    with pytest.raises(errors.CheckViolation):
        tx.execute("""INSERT INTO order_items VALUES (%s, 999, %s, %s, now(), -1.00, 0)""",
                   (order_id, product_id, seller_id))


def test_id_domain_rejects_malformed_keys(tx):
    with pytest.raises(errors.CheckViolation):
        tx.execute("SELECT 'NOT-A-HEX-ID'::olist_id")


def test_foreign_key_rejects_orphan_insert(tx):
    with pytest.raises(errors.ForeignKeyViolation):
        tx.execute("""INSERT INTO order_payments VALUES
                      ('00000000000000000000000000000000', 1, 'boleto', 1, 10.00)""")


# ---------------------------------------------------------------------------
# Identity model & ETL de-duplication
# ---------------------------------------------------------------------------
def test_customer_id_is_per_order(conn):
    orders, distinct_customer_ids = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT customer_id) FROM orders").fetchone()
    assert orders == distinct_customer_ids  # 1:1 — a new customer_id for every order


def test_customer_unique_id_identifies_returning_humans(conn):
    ids, humans = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT customer_unique_id) FROM customers").fetchone()
    assert humans < ids
    repeaters = scalar(conn, """
        SELECT COUNT(*) FROM (
            SELECT c.customer_unique_id FROM orders o JOIN customers c USING (customer_id)
            GROUP BY c.customer_unique_id HAVING COUNT(*) > 1) t""")
    assert repeaters > 0


def test_review_ids_deduplicated(conn):
    assert scalar(conn, "SELECT COUNT(*) - COUNT(DISTINCT review_id) FROM order_reviews") == 0
    staged_dupes = scalar(conn, """
        SELECT CASE WHEN to_regclass('staging.order_reviews') IS NULL THEN NULL
                    ELSE (SELECT COUNT(*) - COUNT(DISTINCT review_id) FROM staging.order_reviews) END""")
    if staged_dupes is not None:
        assert staged_dupes > 0, "raw reviews should contain duplicate review_id rows (Olist quirk)"


def test_no_whitespace_or_case_leaks(conn):
    assert scalar(conn, "SELECT COUNT(*) FROM customers WHERE customer_state <> upper(btrim(customer_state)) "
                        "OR customer_city <> btrim(customer_city)") == 0
    assert scalar(conn, "SELECT COUNT(*) FROM order_reviews WHERE btrim(review_comment_message) = ''") == 0


# ---------------------------------------------------------------------------
# RFM
# ---------------------------------------------------------------------------
RFM = load_named_queries("02_rfm_segmentation.sql")


def test_rfm_grain_is_customer_unique_id(conn):
    rows, distinct_humans = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT customer_unique_id) FROM analytics.rfm_customer_scores").fetchone()
    assert rows == distinct_humans
    expected = scalar(conn, """
        SELECT COUNT(DISTINCT c.customer_unique_id)
        FROM orders o JOIN customers c ON c.customer_id = o.customer_id
        WHERE o.order_status = 'delivered'""")
    assert rows == expected
    assert scalar(conn, "SELECT MAX(frequency) FROM analytics.rfm_customer_scores") > 1


def test_rfm_segment_revenue_reconciles_exactly(conn):
    segments = conn.execute(RFM["rfm_segment_summary"]).fetchall()
    segment_total = sum((row[3] for row in segments), Decimal("0"))
    control_total = conn.execute(RFM["rfm_total_delivered_revenue"]).fetchone()[0]
    assert isinstance(control_total, Decimal)
    assert segment_total == control_total  # exact, to the cent


def test_rfm_percentages_sum_to_100(conn):
    segments = conn.execute(RFM["rfm_segment_summary"]).fetchall()
    assert abs(sum(r[2] for r in segments) - 100) < Decimal("0.06")
    assert abs(sum(r[4] for r in segments) - 100) < Decimal("0.06")


def test_rfm_has_the_five_segments(conn):
    names = [r[0] for r in conn.execute(RFM["rfm_segment_summary"]).fetchall()]
    assert names == ["Champions", "Loyal", "Potential", "At-Risk", "Hibernating"]


def test_rfm_scores_are_quintiles(conn):
    r = conn.execute("""SELECT MIN(r_score), MAX(r_score), MIN(f_score), MAX(f_score), MIN(m_score), MAX(m_score)
                        FROM analytics.rfm_customer_scores""").fetchone()
    assert r == (1, 5, 1, 5, 1, 5)


# ---------------------------------------------------------------------------
# Cohorts, growth, SLA
# ---------------------------------------------------------------------------
COHORT = load_named_queries("03_cohort_retention.sql")
GROWTH = load_named_queries("04_growth_and_sla.sql")


def test_cohort_month_zero_is_100_percent(conn):
    rows = conn.execute("SELECT retention_pct FROM analytics.cohort_retention WHERE month_number = 0").fetchall()
    assert rows and all(r[0] == Decimal("100.00") for r in rows)


def test_cohort_retention_bounds_and_window(conn):
    lo, hi, mmin, mmax = conn.execute("""
        SELECT MIN(retention_pct), MAX(retention_pct), MIN(month_number), MAX(month_number)
        FROM analytics.cohort_retention""").fetchone()
    assert 0 <= lo and hi <= 100
    assert mmin == 0 and mmax <= 12


def test_cohort_sizes_cover_every_active_customer(conn):
    cohort_total = scalar(conn, "SELECT SUM(cohort_customers) FROM (SELECT DISTINCT cohort_month, "
                                "cohort_customers FROM analytics.cohort_retention) t")
    active = scalar(conn, """
        SELECT COUNT(DISTINCT c.customer_unique_id)
        FROM orders o JOIN customers c ON c.customer_id = o.customer_id
        WHERE o.order_status NOT IN ('canceled', 'unavailable')""")
    assert cohort_total == active


def test_cohort_matrix_m0_column(conn):
    for row in conn.execute(COHORT["cohort_retention_matrix"]).fetchall():
        assert row[2] == Decimal("100.00")


def test_mom_growth_uses_previous_month(conn):
    rows = conn.execute(GROWTH["monthly_revenue_growth"]).fetchall()
    assert rows[0][3] is None and rows[0][4] is None          # no previous month for the first row
    for prev, cur in zip(rows, rows[1:]):
        assert cur[3] == prev[2]                              # LAG(revenue)
    assert rows[-1][7] == sum(r[2] for r in rows)             # cumulative revenue


def test_late_deliveries_get_worse_reviews(conn):
    rows = {r[0]: r for r in conn.execute(GROWTH["review_on_time_vs_late"]).fetchall()}
    assert rows["Late"][2] < rows["On time"][2]
    assert rows["Late"][3] < 0


def test_state_late_rates_are_percentages(conn):
    for row in conn.execute(GROWTH["state_late_delivery"]).fetchall():
        assert 0 <= row[3] <= 100


# ---------------------------------------------------------------------------
# Query tuning: verified index usage via EXPLAIN JSON
# ---------------------------------------------------------------------------
EXPECTED_INDEX = {
    "q1_seller_scorecard": "idx_order_items_seller_shiplimit",
    "q2_state_city_sla": "idx_orders_delivered_purchase_ts",
    "q3_negative_review_triage": "idx_order_reviews_negative_created",
}


@pytest.fixture(scope="module")
def tuned(conn):
    apply_indexes(conn)  # idempotent: CREATE INDEX IF NOT EXISTS + ANALYZE
    return derive_params(conn)


def test_all_secondary_indexes_exist(conn, tuned):
    present = {r[0] for r in conn.execute(
        "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'").fetchall()}
    assert set(secondary_index_names()) <= present


@pytest.mark.parametrize("query,index", sorted(EXPECTED_INDEX.items()))
def test_query_uses_index_scan_after_tuning(conn, tuned, query, index):
    plan = explain(conn, query, tuned)  # EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
    assert uses_index(plan, index), [s for s in scan_nodes(plan)]
    node_types = {s["node_type"] for s in scan_nodes(plan) if s["index"] == index}
    assert node_types <= INDEX_SCAN_TYPES


def test_seller_scorecard_is_index_only_and_seq_scan_free(conn, tuned):
    scans = scan_nodes(explain(conn, "q1_seller_scorecard", tuned))
    assert {"node_type": "Index Only Scan", "relation": "order_items",
            "index": "idx_order_items_seller_shiplimit"} in scans
    assert not any(s["node_type"] == "Seq Scan" for s in scans)


def test_dropping_the_index_reverts_to_seq_scan(conn, tuned, tx):
    # DDL is transactional in PostgreSQL: drop inside a transaction, inspect, roll back.
    tx.execute("DROP INDEX idx_order_items_seller_shiplimit")
    plan = explain(tx, "q1_seller_scorecard", tuned, analyze=False)
    scans = scan_nodes(plan)
    assert any(s["node_type"] == "Seq Scan" and s["relation"] == "order_items" for s in scans)
    assert not uses_index(plan, "idx_order_items_seller_shiplimit")
