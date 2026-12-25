"""Resilient ETL: Olist CSVs -> cleaned pandas frames -> COPY into staging -> typed 3NF tables.

Usage
-----
    python -m etl.load_data --synthetic             # generate 100K synthetic orders, then load
    python -m etl.load_data                         # load real Kaggle CSVs from data/raw/
    python -m etl.load_data --data-dir path/to/csvs

Pipeline
--------
1. Rebuild the schema (sql/01_schema.sql).
2. For every file: decode robustly (UTF-8, UTF-8 BOM, CP1252/LATIN1 files and
   mixed-encoding lines), repair double-encoded mojibake, trim/collapse
   whitespace, normalise case/zip prefixes, coerce types (bad values -> NULL).
3. Bulk-load each cleaned frame into an UNLOGGED ``staging`` table with
   psycopg 3 ``COPY ... FROM STDIN``.
4. Move staging -> final tables in one transaction with set-based SQL:
   deduplication (``DISTINCT ON``, incl. order_reviews by review_id), FK-safe
   inserts (orphans rejected and counted), impossible timestamps nulled,
   dictionary back-fills (missing zip prefixes / category translations).
5. VACUUM (ANALYZE) and print/save an ETL validation summary.
"""
from __future__ import annotations

import argparse
import codecs
import io
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pandas as pd
from psycopg import sql
from tabulate import tabulate

from olist.config import OLIST_FILES, PROJECT_ROOT, RAW_DIR, REPORTS_DIR, SYNTHETIC_DIR
from olist.db import connect, wait_for_db
from olist.sqlfiles import read_sql

TS_FMT = "%Y-%m-%d %H:%M:%S"
COLUMN_RENAMES = {
    "products": {
        "product_name_lenght": "product_name_length",
        "product_description_lenght": "product_description_length",
    }
}


# ---------------------------------------------------------------------------
# Table specifications: which cleaning rule applies to which column
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TableSpec:
    columns: tuple[str, ...]
    ids: tuple[str, ...] = ()          # md5-style keys: trim + lowercase
    cities: tuple[str, ...] = ()       # trim, collapse spaces, fix mojibake, lowercase
    states: tuple[str, ...] = ()       # trim + uppercase
    zips: tuple[str, ...] = ()         # digits only, left-pad to 5
    codes: tuple[str, ...] = ()        # enum-like codes: trim + lowercase
    timestamps: tuple[str, ...] = ()
    ints: tuple[str, ...] = ()
    decimals: tuple[str, ...] = ()     # money, 2 dp
    floats: tuple[str, ...] = ()
    free_text: tuple[str, ...] = ()    # trim, fix mojibake, keep case


SPECS: dict[str, TableSpec] = {
    "product_category_name_translation": TableSpec(
        columns=("product_category_name", "product_category_name_english"),
        codes=("product_category_name", "product_category_name_english"),
    ),
    "geolocation": TableSpec(
        columns=("geolocation_zip_code_prefix", "geolocation_lat", "geolocation_lng",
                 "geolocation_city", "geolocation_state"),
        zips=("geolocation_zip_code_prefix",), floats=("geolocation_lat", "geolocation_lng"),
        cities=("geolocation_city",), states=("geolocation_state",),
    ),
    "customers": TableSpec(
        columns=("customer_id", "customer_unique_id", "customer_zip_code_prefix",
                 "customer_city", "customer_state"),
        ids=("customer_id", "customer_unique_id"), zips=("customer_zip_code_prefix",),
        cities=("customer_city",), states=("customer_state",),
    ),
    "sellers": TableSpec(
        columns=("seller_id", "seller_zip_code_prefix", "seller_city", "seller_state"),
        ids=("seller_id",), zips=("seller_zip_code_prefix",), cities=("seller_city",),
        states=("seller_state",),
    ),
    "products": TableSpec(
        columns=("product_id", "product_category_name", "product_name_length",
                 "product_description_length", "product_photos_qty", "product_weight_g",
                 "product_length_cm", "product_height_cm", "product_width_cm"),
        ids=("product_id",), codes=("product_category_name",),
        ints=("product_name_length", "product_description_length", "product_photos_qty",
              "product_weight_g", "product_length_cm", "product_height_cm", "product_width_cm"),
    ),
    "orders": TableSpec(
        columns=("order_id", "customer_id", "order_status", "order_purchase_timestamp",
                 "order_approved_at", "order_delivered_carrier_date",
                 "order_delivered_customer_date", "order_estimated_delivery_date"),
        ids=("order_id", "customer_id"), codes=("order_status",),
        timestamps=("order_purchase_timestamp", "order_approved_at", "order_delivered_carrier_date",
                    "order_delivered_customer_date", "order_estimated_delivery_date"),
    ),
    "order_items": TableSpec(
        columns=("order_id", "order_item_id", "product_id", "seller_id", "shipping_limit_date",
                 "price", "freight_value"),
        ids=("order_id", "product_id", "seller_id"), ints=("order_item_id",),
        timestamps=("shipping_limit_date",), decimals=("price", "freight_value"),
    ),
    "order_payments": TableSpec(
        columns=("order_id", "payment_sequential", "payment_type", "payment_installments",
                 "payment_value"),
        ids=("order_id",), codes=("payment_type",),
        ints=("payment_sequential", "payment_installments"), decimals=("payment_value",),
    ),
    "order_reviews": TableSpec(
        columns=("review_id", "order_id", "review_score", "review_comment_title",
                 "review_comment_message", "review_creation_date", "review_answer_timestamp"),
        ids=("review_id", "order_id"), ints=("review_score",),
        free_text=("review_comment_title", "review_comment_message"),
        timestamps=("review_creation_date", "review_answer_timestamp"),
    ),
}


@dataclass
class TableStats:
    table: str
    source_file: str
    encoding: str = "utf-8"
    source_rows: int = 0
    loaded_rows: int = 0
    duplicates_removed: int = 0
    rejected_rows: int = 0
    nulls_handled: int = 0
    invalid_values_nulled: int = 0
    whitespace_case_fixed: int = 0
    encoding_repairs: int = 0
    backfilled_rows: int = 0
    read_clean_s: float = 0.0
    copy_s: float = 0.0
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Decoding & cleaning
# ---------------------------------------------------------------------------
def decode_bytes(raw: bytes) -> tuple[str, str, int]:
    """Decode a CSV that may be UTF-8, UTF-8-with-BOM, CP1252/LATIN1 or a mix.

    Returns (text, detected encoding label, number of lines re-decoded).
    """
    label = "utf-8"
    if raw.startswith(codecs.BOM_UTF8):
        raw, label = raw[len(codecs.BOM_UTF8):], "utf-8-sig"
    try:
        return raw.decode("utf-8"), label, 0
    except UnicodeDecodeError:
        pass
    out, repaired, utf8_non_ascii = [], 0, 0
    for line in raw.split(b"\n"):
        try:
            text = line.decode("utf-8")
            if not text.isascii():
                utf8_non_ascii += 1
        except UnicodeDecodeError:
            repaired += 1
            try:
                text = line.decode("cp1252")
            except UnicodeDecodeError:
                text = line.decode("latin-1")
        out.append(text)
    label = "mixed utf-8 + latin1 lines" if utf8_non_ascii else "cp1252/latin1"
    return "\n".join(out), label, repaired


_LOWER_MOJIBAKE = re.compile("([ãâ])([\u0080-\u00bf])")


def fix_mojibake(value: str) -> str:
    """Repair UTF-8 text that was wrongly decoded as LATIN1/CP1252.

    Handles 'sÃ£o' -> 'são' and the lower-cased variant 'sã£o' -> 'são' (lead
    byte Ã lower-cased to ã, as produced by lowercasing pipelines). The current
    Kaggle file only has 3 rows whose lead byte was ASCII-folded ('sa£o paulo');
    those are unrecoverable and are outvoted by the per-zip mode() city.
    """
    if "Ã" not in value and "Â" not in value:
        if not _LOWER_MOJIBAKE.search(value):
            return value
        value_up = _LOWER_MOJIBAKE.sub(lambda m: m.group(1).upper() + m.group(2), value)
    else:
        value_up = value
    for enc in ("latin-1", "cp1252"):
        try:
            return value_up.encode(enc).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    return value


def _map_unique(s: pd.Series, fn) -> tuple[pd.Series, int]:
    uniques = s.dropna().unique()
    mapping = {u: fn(u) for u in uniques}
    changed_keys = {k for k, v in mapping.items() if k != v}
    if not changed_keys:
        return s, 0
    changed = int(s.isin(changed_keys).sum())
    return s.map(lambda v: mapping.get(v, v) if isinstance(v, str) else v), changed


def clean_frame(table: str, df: pd.DataFrame, st: TableStats) -> pd.DataFrame:
    spec = SPECS[table]
    df = df.rename(columns=COLUMN_RENAMES.get(table, {}))
    missing = [c for c in spec.columns if c not in df.columns]
    if missing:
        raise ValueError(f"{st.source_file}: missing expected columns {missing}")
    out = pd.DataFrame(index=df.index)
    for col in spec.columns:
        raw = df[col].astype(object)
        s = raw.str.strip()
        empty = s.isna() | (s == "")
        st.whitespace_case_fixed += int(((raw != s) & ~empty).sum())
        st.nulls_handled += int(empty.sum())
        s = s.mask(empty)

        if col in spec.ids or col in spec.codes:
            lowered = s.str.lower()
            if col in spec.codes:
                lowered = lowered.str.replace(r"\s+", "_" if table.startswith("product") else " ", regex=True)
            st.whitespace_case_fixed += int(((lowered != s) & s.notna()).sum())
            s = lowered
        elif col in spec.states:
            upper = s.str.upper()
            st.whitespace_case_fixed += int(((upper != s) & s.notna()).sum())
            s = upper
        elif col in spec.cities:
            s, fixed = _map_unique(s, fix_mojibake)
            st.encoding_repairs += fixed
            norm = s.str.replace(r"\s+", " ", regex=True).str.lower()
            st.whitespace_case_fixed += int(((norm != s) & s.notna()).sum())
            s = norm
        elif col in spec.free_text:
            s, fixed = _map_unique(s, fix_mojibake)
            st.encoding_repairs += fixed
        elif col in spec.zips:
            digits = s.str.replace(r"\D", "", regex=True)
            valid = digits.str.len().between(1, 5)
            st.invalid_values_nulled += int((s.notna() & ~valid).sum())
            s = digits.where(valid).str.zfill(5)
        elif col in spec.timestamps:
            parsed = pd.to_datetime(s, format="ISO8601", errors="coerce")
            st.invalid_values_nulled += int((s.notna() & parsed.isna()).sum())
            s = parsed.dt.strftime(TS_FMT)
        elif col in spec.ints:
            num = pd.to_numeric(s, errors="coerce")
            st.invalid_values_nulled += int((s.notna() & num.isna()).sum())
            s = num.round().astype("Int64")
        elif col in spec.decimals:
            num = pd.to_numeric(s, errors="coerce")
            st.invalid_values_nulled += int((s.notna() & num.isna()).sum())
            s = num.round(2)
        elif col in spec.floats:
            num = pd.to_numeric(s, errors="coerce")
            st.invalid_values_nulled += int((s.notna() & num.isna()).sum())
            s = num
        out[col] = s
    return out


def read_and_clean(table: str, path: Path) -> tuple[pd.DataFrame, TableStats]:
    st = TableStats(table=table, source_file=path.name)
    t0 = time.perf_counter()
    text, st.encoding, repaired = decode_bytes(path.read_bytes())
    st.encoding_repairs += repaired
    df = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False, na_filter=False)
    st.source_rows = len(df)
    df = clean_frame(table, df, st)
    st.read_clean_s = time.perf_counter() - t0
    return df, st


# ---------------------------------------------------------------------------
# Staging (COPY) and set-based transforms
# ---------------------------------------------------------------------------
def copy_to_staging(cur, table: str, df: pd.DataFrame) -> None:
    ident = sql.Identifier("staging", table)
    cur.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(ident))
    # COLLATE "C": byte-wise sorts for the DISTINCT ON / window de-duplication below.
    cols_ddl = sql.SQL(", ").join(sql.SQL('{} TEXT COLLATE "C"').format(sql.Identifier(c)) for c in df.columns)
    cur.execute(sql.SQL("CREATE UNLOGGED TABLE {} ({})").format(ident, cols_ddl))
    buf = io.StringIO()
    df.to_csv(buf, index=False, header=False, na_rep="", lineterminator="\n")
    payload = buf.getvalue()
    stmt = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT csv, NULL '')").format(
        ident, sql.SQL(", ").join(sql.Identifier(c) for c in df.columns))
    chunk = 8 * 1024 * 1024
    with cur.copy(stmt) as cp:
        for i in range(0, len(payload), chunk):
            cp.write(payload[i:i + chunk])


def _scalar(cur, query: str):
    cur.execute(query)
    return cur.fetchone()[0]


def _exec(cur, query: str) -> int:
    cur.execute(query)
    return cur.rowcount


def _key_stats(cur, table: str, key: str) -> tuple[int, int]:
    """(rows with a non-null key, distinct non-null keys) in a staging table."""
    cur.execute(f"SELECT COUNT(*) FILTER (WHERE ({key}) IS NOT NULL), COUNT(DISTINCT ({key})) "
                f"FROM staging.{table}")
    return cur.fetchone()


HEX32 = "'^[0-9a-f]{32}$'"


def transform(cur, stats: dict[str, TableStats]) -> None:
    def finish(table: str, key: str, inserted: int) -> None:
        st = stats[table]
        staged = _scalar(cur, f"SELECT COUNT(*) FROM staging.{table}")
        keyed, distinct = _key_stats(cur, table, key)
        st.duplicates_removed = keyed - distinct
        st.rejected_rows = staged - st.duplicates_removed - inserted
        st.loaded_rows = inserted + st.backfilled_rows

    # 1. category dictionary -------------------------------------------------
    n = _exec(cur, """
        INSERT INTO product_category_name_translation
        SELECT DISTINCT ON (product_category_name) product_category_name, product_category_name_english
        FROM staging.product_category_name_translation
        WHERE product_category_name IS NOT NULL AND product_category_name_english IS NOT NULL
        ORDER BY product_category_name""")
    stats["product_category_name_translation"].backfilled_rows = _exec(cur, """
        INSERT INTO product_category_name_translation (product_category_name, product_category_name_english)
        SELECT DISTINCT p.product_category_name, p.product_category_name
        FROM staging.products p
        WHERE p.product_category_name IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM product_category_name_translation t
                          WHERE t.product_category_name = p.product_category_name)""")
    finish("product_category_name_translation", "product_category_name", n)
    if stats["product_category_name_translation"].backfilled_rows:
        stats["product_category_name_translation"].notes.append(
            "categories used by products but missing from the translation file were back-filled")

    # 2. geolocation: collapse points to one centroid per zip prefix ----------
    geo = stats["geolocation"]
    cur.execute("""
        SELECT COUNT(*),
               COUNT(*) FILTER (WHERE geolocation_lat::float8 NOT BETWEEN -34.0 AND 5.5
                                   OR geolocation_lng::float8 NOT BETWEEN -74.0 AND -34.0)
        FROM staging.geolocation
        WHERE geolocation_lat IS NOT NULL AND geolocation_lng IS NOT NULL""")
    with_coords, outliers = cur.fetchone()
    n = _exec(cur, """
        INSERT INTO geolocation (geolocation_zip_code_prefix, geolocation_lat, geolocation_lng,
                                 geolocation_city, geolocation_state, source_point_count)
        SELECT zip,
               ROUND(AVG(lat)::numeric, 6), ROUND(AVG(lng)::numeric, 6),
               mode() WITHIN GROUP (ORDER BY city), mode() WITHIN GROUP (ORDER BY state),
               COUNT(*)
        FROM (SELECT geolocation_zip_code_prefix AS zip, geolocation_lat::float8 AS lat,
                     geolocation_lng::float8 AS lng, geolocation_city AS city, geolocation_state AS state
              FROM staging.geolocation
              WHERE geolocation_zip_code_prefix ~ '^[0-9]{5}$'
                AND geolocation_city IS NOT NULL AND geolocation_state ~ '^[A-Z]{2}$'
                AND geolocation_lat::float8 BETWEEN -34.0 AND 5.5
                AND geolocation_lng::float8 BETWEEN -74.0 AND -34.0) pts
        GROUP BY zip""")
    geo.backfilled_rows = _exec(cur, """
        INSERT INTO geolocation (geolocation_zip_code_prefix, geolocation_lat, geolocation_lng,
                                 geolocation_city, geolocation_state, source_point_count)
        SELECT zip, NULL, NULL, mode() WITHIN GROUP (ORDER BY city), mode() WITHIN GROUP (ORDER BY state), 0
        FROM (SELECT customer_zip_code_prefix AS zip, customer_city AS city, customer_state AS state
              FROM staging.customers
              UNION ALL
              SELECT seller_zip_code_prefix, seller_city, seller_state FROM staging.sellers) refs
        WHERE zip ~ '^[0-9]{5}$' AND city IS NOT NULL AND state ~ '^[A-Z]{2}$'
          AND NOT EXISTS (SELECT 1 FROM geolocation g WHERE g.geolocation_zip_code_prefix = refs.zip)
        GROUP BY zip""")
    staged = _scalar(cur, "SELECT COUNT(*) FROM staging.geolocation")
    geo.invalid_values_nulled += outliers
    geo.duplicates_removed = (with_coords - outliers) - n   # extra points per zip collapsed
    geo.rejected_rows = staged - geo.duplicates_removed - n
    geo.loaded_rows = n + geo.backfilled_rows
    geo.notes.append(f"{outliers} coordinates outside Brazil discarded; "
                     f"{geo.duplicates_removed:,} extra points collapsed into per-zip centroids; "
                     f"{geo.backfilled_rows} referenced zip prefixes back-filled with NULL coordinates")

    # 3. customers ---------------------------------------------------------------
    n = _exec(cur, f"""
        INSERT INTO customers
        SELECT DISTINCT ON (s.customer_id) s.customer_id, s.customer_unique_id,
               s.customer_zip_code_prefix, s.customer_city, s.customer_state
        FROM staging.customers s
        WHERE s.customer_id ~ {HEX32} AND s.customer_unique_id ~ {HEX32}
          AND s.customer_city IS NOT NULL AND s.customer_state ~ '^[A-Z]{{2}}$'
          AND EXISTS (SELECT 1 FROM geolocation g WHERE g.geolocation_zip_code_prefix = s.customer_zip_code_prefix)
        ORDER BY s.customer_id""")
    finish("customers", "customer_id", n)

    # 4. sellers -----------------------------------------------------------------
    n = _exec(cur, f"""
        INSERT INTO sellers
        SELECT DISTINCT ON (s.seller_id) s.seller_id, s.seller_zip_code_prefix, s.seller_city, s.seller_state
        FROM staging.sellers s
        WHERE s.seller_id ~ {HEX32} AND s.seller_city IS NOT NULL AND s.seller_state ~ '^[A-Z]{{2}}$'
          AND EXISTS (SELECT 1 FROM geolocation g WHERE g.geolocation_zip_code_prefix = s.seller_zip_code_prefix)
        ORDER BY s.seller_id""")
    finish("sellers", "seller_id", n)

    # 5. products ----------------------------------------------------------------
    def nonneg(col: str, typ: str) -> str:
        return f"CASE WHEN s.{col}::numeric >= 0 THEN s.{col}::{typ} END"

    n = _exec(cur, f"""
        INSERT INTO products
        SELECT DISTINCT ON (s.product_id) s.product_id, s.product_category_name,
               {nonneg('product_name_length', 'smallint')}, {nonneg('product_description_length', 'integer')},
               {nonneg('product_photos_qty', 'smallint')}, {nonneg('product_weight_g', 'integer')},
               {nonneg('product_length_cm', 'smallint')}, {nonneg('product_height_cm', 'smallint')},
               {nonneg('product_width_cm', 'smallint')}
        FROM staging.products s
        WHERE s.product_id ~ {HEX32}
        ORDER BY s.product_id""")
    finish("products", "product_id", n)

    # 6. orders: impossible timestamps -> NULL, orphans rejected ----------------
    orders = stats["orders"]
    cur.execute("""
        SELECT COUNT(*) FILTER (WHERE order_approved_at::timestamp < order_purchase_timestamp::timestamp),
               COUNT(*) FILTER (WHERE order_delivered_carrier_date::timestamp < order_purchase_timestamp::timestamp),
               COUNT(*) FILTER (WHERE order_delivered_customer_date::timestamp < order_purchase_timestamp::timestamp)
        FROM staging.orders""")
    bad_appr, bad_carrier, bad_deliv = cur.fetchone()
    n = _exec(cur, f"""
        INSERT INTO orders
        SELECT order_id, customer_id, order_status, purchase,
               CASE WHEN approved  >= purchase THEN approved  END,
               CASE WHEN carrier   >= purchase THEN carrier   END,
               CASE WHEN delivered >= purchase THEN delivered END,
               estimated
        FROM (
            SELECT s.order_id, s.customer_id, s.order_status,
                   s.order_purchase_timestamp::timestamp      AS purchase,
                   s.order_approved_at::timestamp             AS approved,
                   s.order_delivered_carrier_date::timestamp  AS carrier,
                   s.order_delivered_customer_date::timestamp AS delivered,
                   s.order_estimated_delivery_date::timestamp AS estimated,
                   ROW_NUMBER() OVER (PARTITION BY s.order_id ORDER BY s.order_purchase_timestamp)    AS rn_order,
                   ROW_NUMBER() OVER (PARTITION BY s.customer_id ORDER BY s.order_purchase_timestamp) AS rn_customer
            FROM staging.orders s
            WHERE s.order_id ~ {HEX32}
              AND s.order_status IN ('created','approved','invoiced','processing','shipped',
                                     'delivered','unavailable','canceled')
              AND s.order_purchase_timestamp IS NOT NULL
              AND s.order_estimated_delivery_date IS NOT NULL
              AND EXISTS (SELECT 1 FROM customers c WHERE c.customer_id = s.customer_id)
        ) x
        WHERE rn_order = 1 AND rn_customer = 1
          AND estimated >= date_trunc('day', purchase)""")
    finish("orders", "order_id", n)
    orders.invalid_values_nulled += bad_appr + bad_carrier + bad_deliv
    missing_delivered = _scalar(cur, """
        SELECT COUNT(*) FROM orders
        WHERE order_status = 'delivered' AND order_delivered_customer_date IS NULL""")
    orders.notes.append(
        f"impossible timestamps nulled: approved<purchase={bad_appr}, carrier<purchase={bad_carrier}, "
        f"delivered<purchase={bad_deliv}; delivered orders without a delivery timestamp kept as NULL "
        f"(excluded from SLA metrics): {missing_delivered}")

    # 7. order items ---------------------------------------------------------------
    n = _exec(cur, """
        INSERT INTO order_items
        SELECT DISTINCT ON (s.order_id, s.order_item_id::smallint)
               s.order_id, s.order_item_id::smallint, s.product_id, s.seller_id,
               s.shipping_limit_date::timestamp, s.price::numeric(10,2), s.freight_value::numeric(10,2)
        FROM staging.order_items s
        WHERE s.order_item_id::int >= 1
          AND s.shipping_limit_date IS NOT NULL
          AND s.price::numeric >= 0 AND s.freight_value::numeric >= 0
          AND EXISTS (SELECT 1 FROM orders   o WHERE o.order_id   = s.order_id)
          AND EXISTS (SELECT 1 FROM products p WHERE p.product_id = s.product_id)
          AND EXISTS (SELECT 1 FROM sellers  x WHERE x.seller_id  = s.seller_id)
        ORDER BY s.order_id, s.order_item_id::smallint""")
    finish("order_items", "order_id || '#' || order_item_id", n)

    # 8. payments ------------------------------------------------------------------
    n = _exec(cur, """
        INSERT INTO order_payments
        SELECT DISTINCT ON (s.order_id, s.payment_sequential::smallint)
               s.order_id, s.payment_sequential::smallint, s.payment_type,
               s.payment_installments::smallint, s.payment_value::numeric(10,2)
        FROM staging.order_payments s
        WHERE s.payment_sequential::int >= 1
          AND s.payment_type IN ('credit_card','boleto','voucher','debit_card','not_defined')
          AND s.payment_installments::int >= 0 AND s.payment_value::numeric >= 0
          AND EXISTS (SELECT 1 FROM orders o WHERE o.order_id = s.order_id)
        ORDER BY s.order_id, s.payment_sequential::smallint""")
    finish("order_payments", "order_id || '#' || payment_sequential", n)

    # 9. reviews: dedupe duplicate review_id with DISTINCT ON (keep latest answer) --
    n = _exec(cur, f"""
        INSERT INTO order_reviews
        SELECT DISTINCT ON (s.review_id)
               s.review_id, s.order_id, s.review_score::smallint,
               s.review_comment_title, s.review_comment_message,
               s.review_creation_date::timestamp, s.review_answer_timestamp::timestamp
        FROM staging.order_reviews s
        WHERE s.review_id ~ {HEX32}
          AND s.review_score::int BETWEEN 1 AND 5
          AND s.review_creation_date IS NOT NULL
          AND EXISTS (SELECT 1 FROM orders o WHERE o.order_id = s.order_id)
        ORDER BY s.review_id,
                 s.review_answer_timestamp::timestamp DESC NULLS LAST,
                 s.review_creation_date::timestamp DESC,
                 s.order_id""")
    finish("order_reviews", "review_id", n)
    stats["order_reviews"].notes.append(
        "duplicate review_id rows collapsed with DISTINCT ON (review_id), keeping the latest answer")


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def resolve_files(data_dir: Path) -> dict[str, Path]:
    files = {t: data_dir / f for t, f in OLIST_FILES.items()}
    missing = [p.name for p in files.values() if not p.exists()]
    if missing:
        raise FileNotFoundError(
            f"Missing Olist CSVs in {data_dir}: {', '.join(missing)}.\n"
            "Download the Kaggle 'Brazilian E-Commerce Public Dataset by Olist' into data/raw/, "
            "or run with --synthetic.")
    return files


def run_etl(data_dir: Path, source_label: str) -> dict:
    t_start = time.perf_counter()
    files = resolve_files(data_dir)
    wait_for_db()

    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(read_sql("01_schema.sql"))
            cur.execute("DROP SCHEMA IF EXISTS staging CASCADE; CREATE SCHEMA staging")

            stats: dict[str, TableStats] = {}
            for table, path in files.items():
                df, st = read_and_clean(table, path)
                t0 = time.perf_counter()
                copy_to_staging(cur, table, df)
                st.copy_s = time.perf_counter() - t0
                stats[table] = st
                print(f"[etl] staged {table:<36} {len(df):>9,} rows  "
                      f"(read+clean {st.read_clean_s:5.2f}s, COPY {st.copy_s:5.2f}s, encoding={st.encoding})")

            t0 = time.perf_counter()
            cur.execute("SET LOCAL work_mem = '256MB'")   # in-memory sorts for DISTINCT ON / windows
            transform(cur, stats)
            transform_s = time.perf_counter() - t0
        conn.commit()

    t0 = time.perf_counter()
    with connect(autocommit=True) as conn:
        conn.execute("VACUUM (ANALYZE)")
    vacuum_s = time.perf_counter() - t0
    total_s = time.perf_counter() - t_start

    summary = {
        "source": source_label,
        "data_dir": Path(os.path.relpath(data_dir, PROJECT_ROOT)).as_posix() if data_dir.resolve().is_relative_to(PROJECT_ROOT) else data_dir.name,
        "load_seconds": round(total_s, 2),
        "transform_seconds": round(transform_s, 2),
        "vacuum_analyze_seconds": round(vacuum_s, 2),
        "totals": {
            "source_rows": sum(s.source_rows for s in stats.values()),
            "loaded_rows": sum(s.loaded_rows for s in stats.values()),
            "duplicates_removed": sum(s.duplicates_removed for s in stats.values()),
            "rejected_rows": sum(s.rejected_rows for s in stats.values()),
            "nulls_handled": sum(s.nulls_handled + s.invalid_values_nulled for s in stats.values()),
            "whitespace_case_fixed": sum(s.whitespace_case_fixed for s in stats.values()),
            "encoding_repairs": sum(s.encoding_repairs for s in stats.values()),
        },
        "tables": {t: asdict(s) for t, s in stats.items()},
    }
    print_summary(summary)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    (REPORTS_DIR / "etl_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def print_summary(summary: dict) -> None:
    rows = []
    for t, s in summary["tables"].items():
        rows.append([t, s["source_rows"], s["loaded_rows"], s["duplicates_removed"], s["rejected_rows"],
                     s["nulls_handled"] + s["invalid_values_nulled"], s["whitespace_case_fixed"],
                     s["encoding_repairs"], s["backfilled_rows"]])
    tot = summary["totals"]
    rows.append(["TOTAL", tot["source_rows"], tot["loaded_rows"], tot["duplicates_removed"],
                 tot["rejected_rows"], tot["nulls_handled"], tot["whitespace_case_fixed"],
                 tot["encoding_repairs"], sum(s["backfilled_rows"] for s in summary["tables"].values())])
    print()
    print("=" * 30, f"ETL VALIDATION SUMMARY ({summary['source']})", "=" * 30)
    print(tabulate(rows, headers=["table", "source rows", "loaded", "dupes removed", "rejected",
                                  "nulls handled", "ws/case fixed", "encoding fixes", "back-filled"],
                   tablefmt="github", intfmt=","))
    for t, s in summary["tables"].items():
        for note in s["notes"]:
            print(f"  - {t}: {note}")
    print(f"\nLoad time: {summary['load_seconds']:.2f}s total "
          f"(transform {summary['transform_seconds']:.2f}s, VACUUM ANALYZE {summary['vacuum_analyze_seconds']:.2f}s)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--synthetic", action="store_true",
                        help="generate a 100K-order synthetic Olist dataset with dirty-data traps and load it")
    parser.add_argument("--data-dir", type=Path, default=None,
                        help="directory with the 9 Olist CSVs (default: data/raw, or data/synthetic with --synthetic)")
    parser.add_argument("--orders", type=int, default=100_000, help="synthetic orders to generate")
    parser.add_argument("--seed", type=int, default=42, help="synthetic random seed")
    parser.add_argument("--reuse", action="store_true",
                        help="with --synthetic: reuse existing files in data/synthetic instead of regenerating")
    args = parser.parse_args(argv)

    if args.synthetic:
        data_dir = args.data_dir or SYNTHETIC_DIR
        have_all = all((data_dir / f).exists() for f in OLIST_FILES.values())
        if not (args.reuse and have_all):
            from etl.synthetic import generate
            generate(data_dir, n_orders=args.orders, seed=args.seed)
        label = "synthetic"
    else:
        data_dir = args.data_dir or RAW_DIR
        label = "kaggle-olist"
    try:
        run_etl(data_dir, label)
    except FileNotFoundError as exc:
        print(f"[etl] {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
