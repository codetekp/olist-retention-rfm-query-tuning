# E-Commerce Retention, RFM & Query-Tuning Engine

A production-style SQL and database engineering project built on the **Olist Brazilian E-Commerce** data model:

- A strict **3NF PostgreSQL 18** schema
- A resilient **COPY-based ETL** that cleans deliberately dirty data
- **Advanced analytical SQL**: RFM, cohorts, `LAG` and rolling windows, delivery SLA
- A reproducible **EXPLAIN (ANALYZE, BUFFERS) index-tuning benchmark**
- A **pytest** suite and a 3-tab **Streamlit** dashboard

```powershell
python run_all.py          # Docker → ETL → analytics → benchmark → tests  (≈ 2-3 minutes)
```

---

## Architecture

```mermaid
flowchart LR
    subgraph Sources
        K["Kaggle Olist CSVs<br/>data/raw/"]
        S["Synthetic generator<br/>etl/synthetic.py<br/>100K orders + dirty-data traps"]
    end
    subgraph ETL["etl/load_data.py"]
        D["Robust decode<br/>UTF-8 / BOM / CP1252 / mixed lines<br/>mojibake repair"]
        C["pandas cleaning<br/>trim · case · zip pad · types"]
        P["psycopg COPY FROM STDIN<br/>UNLOGGED staging.*"]
        T["Set-based SQL<br/>DISTINCT ON dedupe · FK-safe inserts<br/>timestamp sanity · back-fills"]
    end
    subgraph PG["PostgreSQL 18 (Docker Compose)"]
        N["3NF schema<br/>sql/01_schema.sql<br/>PK · FK · CHECK · olist_id domain"]
        V["analytics views<br/>02 RFM · 03 cohorts"]
        I["tuning indexes<br/>sql/05_indexes.sql"]
    end
    subgraph Consumers
        A["olist/analytics.py<br/>02/03/04 named SQL → pandas"]
        B["sql/05_indexing_benchmark.py<br/>EXPLAIN ANALYZE before/after"]
        Q["tests/test_db.py<br/>73 pytest checks"]
        UI["app.py<br/>Streamlit: RFM · Cohorts+SLA · Query plans"]
    end
    K --> D
    S --> D --> C --> P --> T --> N
    N --> V --> A --> UI
    N --> I --> B --> UI
    N --> Q
    B --> R[("reports/<br/>benchmark.md · *.json · *.csv")]
    A --> R
```

| Path | What it does |
|---|---|
| [docker-compose.yml](docker-compose.yml) | `postgres:18`. The named volume is mounted at **`/var/lib/postgresql`** (the PG 18 image layout, not the old `/data` path). Includes a `pg_isready -h 127.0.0.1` TCP healthcheck. |
| [sql/01_schema.sql](sql/01_schema.sql) | The 9 Olist tables in 3NF: PKs, FKs, `NOT NULL`, `CHECK` constraints, and an `olist_id` domain (`TEXT COLLATE "C"` plus a hex-format check). |
| [etl/synthetic.py](etl/synthetic.py) | Deterministic generator (seed 42) for when the Kaggle files aren't available: 100,000 orders and 115,111 order items across all 9 tables, with 20 kinds of dirty-data traps. |
| [etl/load_data.py](etl/load_data.py) | Decode → clean → `COPY` to staging → dedupe and FK-safe insert → `VACUUM ANALYZE` → validation summary. |
| [sql/02_rfm_segmentation.sql](sql/02_rfm_segmentation.sql) | RFM per **`customer_unique_id`**: CTEs, `NTILE(5)`, `CASE` segments, % of revenue. |
| [sql/03_cohort_retention.sql](sql/03_cohort_retention.sql) | `MIN(DATE_TRUNC('month', …)) OVER (PARTITION BY customer_unique_id)` cohorts, an M0–M12 matrix, and a censoring-aware average curve. |
| [sql/04_growth_and_sla.sql](sql/04_growth_and_sla.sql) | `LAG()` MoM growth over a generated calendar, rolling 3-month windows, state late rates, review-score drop. |
| [sql/05_benchmark_queries.sql](sql/05_benchmark_queries.sql), [sql/05_indexes.sql](sql/05_indexes.sql), [sql/05_indexing_benchmark.py](sql/05_indexing_benchmark.py) | The query-tuning benchmark (logic in [olist/benchmark.py](olist/benchmark.py)). |
| [tests/test_db.py](tests/test_db.py) | 73 tests covering integrity, PKs, constraints, the RFM reconciliation, cohorts and index usage. |
| [app.py](app.py) | Streamlit dashboard. |
| [run_all.py](run_all.py), [Makefile](Makefile) | One-command pipeline. |

---

## Quick start

**Prerequisites:** Docker Desktop (running) and Python 3.11+.

```powershell
python -m venv .venv
```
```powershell
.venv\Scripts\python -m pip install -r requirements.txt
```
```powershell
.venv\Scripts\python run_all.py
```
```powershell
.venv\Scripts\python -m streamlit run app.py
```

- **Real data:** put the 9 Kaggle CSVs in `data/raw/` (see [data/raw/README.md](data/raw/README.md)). `run_all.py` uses them automatically. Otherwise it generates the synthetic dataset. You can force a source with `--data raw` or `--data synthetic`.
- **Individual steps:** `python -m etl.load_data --synthetic`, `python -m olist.analytics`, `python sql/05_indexing_benchmark.py`, `python -m pytest -q`.
- **Make:** `make all`, `make synthetic`, `make benchmark`, `make test`, `make dashboard`, `make reset` (on Windows without `make`, use `run_all.py`).
- **Connection:** `localhost:5433`, user, password and database all `olist`. These are local development credentials only. Override them in `.env` (see [.env.example](.env.example)).

---

## ETL validation summary: real Kaggle Olist data

| table | source rows | loaded | dupes removed | rejected | nulls handled | ws/case fixed | encoding fixes | back-filled |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| product_category_name_translation | 71 | 73 | 0 | 0 | 0 | 0 | 0 | 2 |
| geolocation | 1,000,163 | 19,173 | 981,111 | 42 | 42 | 12 | 0 | 163 |
| customers | 99,441 | 99,441 | 0 | 0 | 0 | 0 | 0 | 0 |
| sellers | 3,095 | 3,095 | 0 | 0 | 0 | 3 | 0 | 0 |
| products | 32,951 | 32,951 | 0 | 0 | 2,448 | 0 | 0 | 0 |
| orders | 99,441 | 99,441 | 0 | 0 | 5,074 | 0 | 0 | 0 |
| order_items | 112,650 | 112,650 | 0 | 0 | 0 | 0 | 0 | 0 |
| order_payments | 103,886 | 103,886 | 0 | 0 | 0 | 0 | 0 | 0 |
| order_reviews | 99,224 | **98,410** | **814** | 0 | 145,932 | 11,420 | 0 | 0 |

Load time: **67.9 s** for 1.55M source rows (read and clean, `COPY`, transform, `VACUUM ANALYZE`). What it found in the real data:
- **Duplicate reviews:** 814 duplicate `review_id` rows were collapsed with `DISTINCT ON (review_id)`, keeping the latest answer.
- **Geolocation:** 1,000,163 coordinate points became one centroid per zip prefix (19,010 prefixes). 42 points outside Brazil were discarded. 163 prefixes used by customers or sellers but missing from the file were added with `NULL` coordinates, so the foreign keys stay enforceable.
- **Impossible timestamps:** 166 orders had a carrier pickup date *before* the purchase date. That timestamp was nulled; the orders were kept.
- **Missing delivery dates:** 8 "delivered" orders have no delivery date. They're kept as `NULL` and excluded from SLA metrics.
- **Back-filled categories:** `pc_gamer` and `portateis_cozinha_e_preparadores_de_alimentos` appear in products but not in the translation file.
- **Whitespace:** 11,420 review comments had leading or trailing whitespace; whitespace-only comments became `NULL`.
- **Encoding:** the translation file's UTF-8 BOM was stripped. 3 geolocation city names have unrecoverable mojibake (`sa£o paulo`); the per-zip `mode()` city outvotes them.

**Synthetic mode** (`--synthetic`, seed 42) exercises more traps than the real data contains:
- 100,000 orders and 115,111 items.
- 1,000 duplicate reviews.
- 1,894 double-encoded cities repaired.
- A CP1252-encoded sellers file, plus 120 LATIN1 lines inside the UTF-8 reviews file.
- 180 IDs padded with spaces, which only join after trimming.
- 35 impossible timestamps and 360 missing delivery dates.

---

## Query-tuning benchmark: real Kaggle data (exact output)

Three heavy multi-table queries. Each joins several tables, filters on a date range and a status or state, and aggregates. Every query was measured with `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`: 1 warm-up run discarded, then the **median of 5** measured runs. The benchmark first drops every index in `sql/05_indexes.sql`, then runs the "before" pass, then creates the indexes and runs `ANALYZE` before the "after" pass.

| Query | Before (ms) | After (ms) | Reduction (ms) | Speedup | Buffers hit/read before | Buffers hit/read after | Plan before | Plan after |
|---|---:|---:|---:|---:|---:|---:|---|---|
| Q1 Seller weekly scorecard (top seller, last 90 days) | 28.03 | 3.52 | 24.51 | **8.0x faster** | 5,388/0 | 2,482/0 | Seq Scan(order_reviews), Seq Scan(order_items), Index Scan(orders_pkey) | Index Only Scan(idx_order_items_seller_shiplimit), Index Scan(orders_pkey), Index Only Scan(idx_order_reviews_order_id) |
| Q2 City-level delivery SLA for one state, last full month | 20.73 | 12.65 | 8.08 | **1.6x faster** | 6,160/0 | 4,832/0 | Seq Scan(customers), Seq Scan(orders), Index Scan(order_items_pkey) | Index Only Scan(idx_customers_state_city), Bitmap Index Scan(idx_orders_delivered_purchase_ts), Index Scan(order_items_pkey) |
| Q3 Negative-review triage queue (1-2 stars, last 30 days) by seller state | 17.17 | 11.15 | 6.02 | **1.5x faster** | 10,019/0 | 8,987/0 | Seq Scan(order_reviews), Index Scan(orders_pkey), Index Scan(order_items_pkey), Seq Scan(sellers) | Bitmap Index Scan(idx_order_reviews_negative_created), Index Scan(orders_pkey), Index Scan(order_items_pkey), Seq Scan(sellers) |

_EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON); 1 warm-up run discarded, median of 5 measured runs. PostgreSQL 18.7 (Debian 18.7-1.pgdg13+5). Docker Desktop on Windows 11, 8 vCPU. Parameters: top seller `6560211a…`, RJ for August 2018, reviews created 2018-08-02 to 2018-08-31._

The same queries on the synthetic dataset gave **2.4x / 1.4x / 7.7x**.

**Indexes** ([sql/05_indexes.sql](sql/05_indexes.sql)):

| Index | Type | Why |
|---|---|---|
| `order_items (seller_id, shipping_limit_date) INCLUDE (order_id, price, freight_value)` | Composite, covering | Equality column first, range column second (leftmost prefix). Gives an Index Only Scan. |
| `order_reviews (order_id) INCLUDE (review_score)` | FK index | Postgres doesn't auto-index foreign keys. |
| `customers (customer_state, customer_city) INCLUDE (customer_id)` | Composite, covering | State equality, then city (the `GROUP BY` column). |
| `orders (order_purchase_timestamp) INCLUDE (…) WHERE order_status = 'delivered'` | Partial | Matches the query's status predicate. |
| `order_reviews (review_creation_date) INCLUDE (order_id, review_score) WHERE review_score <= 2` | Partial, selective | Indexes only the 14.6% of reviews that are 1–2★. |

**Reading the numbers honestly:**
- **The removed scans differ by query.** Every "after" plan drops the sequential scans the indexes target. The one sequential scan left is on `sellers` in Q3: about 3K rows feeding a hash join, which is the planner's correct choice.
- **Q1 gains most (8.0x).** The real top seller's 90-day slice is a tiny, contiguous range of the composite index. Covering `INCLUDE` columns turn it into an Index Only Scan, and buffers drop from 5,388 to 2,482.
- **Q2 gains least (1.6x).** `delivered` matches about 97% of orders, so the partial index barely shrinks anything, and the query still has to join about 6K August orders to their customers and items.
- **Q3 depends on data distribution.** On synthetic data it was 7.7x. On real data it's 1.5x, because the real review history ends in August 2018. The "last 30 days" window therefore holds 8,556 reviews, 8.7% of all reviews, including 1,025 negative ones. The partial index removes the 98K-row scan, but the remaining cost is about 1K primary-key lookups into `orders` and `order_items`, which no index on `order_reviews` can remove. **Same index, same query, very different payoff. Always benchmark on production-shaped data.**
- **Why speedups are modest at this size:** at 100K rows each table is a few thousand pages and stays in `shared_buffers`, so a sequential scan is cheap. A sequential scan costs **O(n)** while an index lookup costs **O(log n)**, so the gap grows with data volume (`--synthetic --orders 1000000`).
- **The timings are real, not instrumentation noise.** `TIMING OFF` and client wall-clock checks gave the same ratios.
- **One tuning step applied before any index:** all 32-character hex keys use the `olist_id` domain with `COLLATE "C"`. B-Tree comparisons, sorts and `DISTINCT ON` then use `memcmp` instead of the `en_US.utf8` locale's `strcoll`.
- **Q3 was replaced during development.** The first version ("high-installment credit-card exposure", indexed on `order_payments (payment_type, payment_installments)`) only reached about 1.0–1.4x, because its bottleneck was PK lookups filtered by date in another table.

---

## Key business insights (real Olist data, Sept 2016 – Aug 2018)

1. **Retention is the growth lever.**
   - The 99,441 orders come from 96,096 real people: **1.035 orders per `customer_unique_id`**.
   - Only **3.0%** of customers with delivered orders bought more than once.
   - Size-weighted Month-1 cohort retention is **0.45%**, and Month 12 is **0.13%**.
   - Grouping by `customer_id` instead would report 0% repeat customers. Getting the identity grain right is the first analytics bug to catch on this dataset.
2. **Revenue is concentrated, and the biggest pool is slipping away.**
   - **Champions** are 16.2% of customers and bring **30.4%** of delivered revenue.
   - **At-Risk** customers (above-average spend, last purchase about 440 days ago) are 23.5% of customers and hold the **largest share, 34.5%**. They're the obvious win-back campaign target.
   - **Potential** customers (recent, low value: R$72.58 average spend) are the biggest group (35.2%) but bring only 15.5% of revenue.
3. **Late delivery destroys satisfaction.**
   - The national late rate is **6.8%**.
   - On-time orders average **4.29★**; late orders average **2.27★** (−2.02).
   - Orders 8+ days late average **1.70★**, and **79.3%** of their reviews are 1–2★.
4. **Logistics risk is regional.**
   - **AL (21.4%)**, **MA (17.4%)** and **SE (15.2%)** have the worst late rates, against **4.5% in SP** and **4.6% in MG**.
   - **RJ** is the second-largest market and runs **12.1% late** (1,495 late orders, nearly as many as SP's 1,820 from a third of the volume). That makes it the highest-impact state for carrier renegotiation.
5. **Growth is seasonal, then plateaus.**
   - Total delivered revenue is **R$15.42M**.
   - Black Friday pushed November 2017 to **+53.6% MoM**, followed by **−26.9%** in December.
   - Through 2018, revenue plateaued at about **R$1.0–1.13M per month**. The 3-month rolling average flattens from March 2018.
   - Sept and Oct 2018 contain only a handful of orders (the dataset cut-off), which is why the benchmark picks the latest month with normal volume (August 2018).

---

## Tests (73, all passing on both real and synthetic data)

Run with `python -m pytest -q`.

| Area | What's checked |
|---|---|
| Platform and schema | PostgreSQL ≥ 18, all 9 tables loaded at Olist scale, declared PKs |
| Integrity | Zero duplicate PKs; 9 FKs declared and validated; anti-join orphan checks |
| Constraints | `CHECK` rejects `review_score = 6` and `price = -1`; the domain rejects malformed IDs; the FK rejects orphan payments |
| Identity and ETL | `customer_id` is 1:1 with orders; `customer_unique_id` repeats; reviews deduplicated (and staging still holds the duplicates); no whitespace leaks |
| RFM | Grain is `customer_unique_id`; **sum of segment revenue == total delivered revenue, exact to the cent (`Decimal`)**; percentages sum to 100; quintiles are 1–5 |
| Cohorts and growth | **Month 0 == 100%** for every cohort; bounds; cohort sizes cover every active customer; `LAG` matches the previous month; cumulative revenue; late reviews score lower |
| Tuning | `EXPLAIN` JSON shows **Index Scan / Index Only Scan / Bitmap Index Scan** on the expected index for all 3 queries. Q1 is seq-scan-free. Dropping the index *inside a rolled-back transaction* reverts the plan to a Seq Scan. |

---

## Dashboard

`python -m streamlit run app.py` opens at http://localhost:8501 (local only, telemetry off; see `.streamlit/config.toml`).

1. **RFM Segments:** share of customers vs. share of revenue, a revenue donut, the segment table, an R×F heatmap, and the identity-grain comparison.
2. **Cohort Retention and Delivery SLA:**
   - Cohort heatmap with a cohort-size filter and an optional Month 0 column
   - Size-weighted retention curve
   - Review score by lateness
   - State late rates against the national average
   - Monthly revenue with rolling average and MoM growth
3. **Query Plan Before/After:** speedup tiles, a before/after bar chart, buffers, scan nodes and SQL for each query, the raw `EXPLAIN` JSON, the index list, and a **Re-run benchmark** button.

---

## Data credit

The real data is the [Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce), published on Kaggle under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/). The raw CSVs aren't included in this repository; the files in `reports/` are aggregated results derived from them.
