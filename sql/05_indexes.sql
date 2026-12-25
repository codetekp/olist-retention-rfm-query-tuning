-- =============================================================================
-- 05_indexes.sql — Targeted secondary indexes for the 3 benchmark workloads
-- =============================================================================
-- B-Tree leftmost-prefix rule: an index on (a, b) can serve predicates on
-- (a) or (a AND b) — but NOT (b) alone. Put EQUALITY columns first and the
-- RANGE column last, so the range scan happens inside one equality "slice".
--
-- Every index here is idempotent (IF NOT EXISTS). The benchmark script parses
-- the index names from this file to drop them for the "before" run.
-- =============================================================================

-- Q1 (seller scorecard): seller_id = ?  AND  shipping_limit_date BETWEEN ...
-- Equality column first, range column second; INCLUDE makes it covering, so the
-- order_items side is answered by an Index Only Scan (no heap visits).
CREATE INDEX IF NOT EXISTS idx_order_items_seller_shiplimit
    ON order_items (seller_id, shipping_limit_date)
    INCLUDE (order_id, price, freight_value);

-- Q1: reviews are looked up by order_id, but the PK of order_reviews is
-- review_id. PostgreSQL does NOT auto-index foreign keys, so add one.
CREATE INDEX IF NOT EXISTS idx_order_reviews_order_id
    ON order_reviews (order_id)
    INCLUDE (review_score);

-- Q2 (state/city SLA for one month): PARTIAL index — only rows matching
-- order_status = 'delivered' are stored. Any query whose WHERE implies that
-- predicate can use it; queries on other statuses cannot. INCLUDE columns let
-- the SLA columns be read straight from the index.
CREATE INDEX IF NOT EXISTS idx_orders_delivered_purchase_ts
    ON orders (order_purchase_timestamp)
    INCLUDE (customer_id, order_delivered_customer_date, order_estimated_delivery_date)
    WHERE order_status = 'delivered';

-- Q2: customer_state = ? (equality, leftmost) then customer_city (the GROUP BY
-- column) — rows come back already ordered by city inside the state. The
-- INCLUDEd customer_id (join key) makes it covering. An index on
-- (customer_city, customer_state) could NOT serve "WHERE customer_state = ?".
CREATE INDEX IF NOT EXISTS idx_customers_state_city
    ON customers (customer_state, customer_city)
    INCLUDE (customer_id);

-- Q3 (negative-review triage queue): review_score <= 2 AND creation date in the
-- last 30 days. A second PARTIAL index, this time with a SELECTIVE predicate:
-- only ~15% of reviews are 1-2 stars, so the index is a fraction of a full one
-- and the date range inside it touches only the current queue.
CREATE INDEX IF NOT EXISTS idx_order_reviews_negative_created
    ON order_reviews (review_creation_date)
    INCLUDE (order_id, review_score)
    WHERE review_score <= 2;

-- Note: order_items is joined by order_id in Q2/Q3 WITHOUT a new index — the
-- composite PRIMARY KEY (order_id, order_item_id) already serves it through its
-- leftmost column.

ANALYZE order_items;
ANALYZE order_reviews;
ANALYZE orders;
ANALYZE customers;
