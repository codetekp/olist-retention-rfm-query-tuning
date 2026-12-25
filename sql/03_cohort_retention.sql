-- =============================================================================
-- 03_cohort_retention.sql — Monthly acquisition cohorts, Month 0 .. Month 12
-- =============================================================================
-- Cohort  = month of a REAL customer's (customer_unique_id) first purchase,
--           found with a window function:
--           MIN(DATE_TRUNC('month', order_purchase_timestamp))
--               OVER (PARTITION BY customer_unique_id)
-- Activity = any non-cancelled, available order (status NOT IN canceled/unavailable).
-- retention_pct(month k) = customers of the cohort active in month k / cohort size.
-- Month 0 is 100% by construction (tested).
-- =============================================================================

-- name: create_cohort_view
CREATE OR REPLACE VIEW analytics.cohort_retention AS
WITH customer_orders AS (
    SELECT c.customer_unique_id,
           DATE_TRUNC('month', o.order_purchase_timestamp) AS order_month,
           MIN(DATE_TRUNC('month', o.order_purchase_timestamp))
               OVER (PARTITION BY c.customer_unique_id)     AS cohort_month
    FROM orders o
    JOIN customers c ON c.customer_id = o.customer_id
    WHERE o.order_status NOT IN ('canceled', 'unavailable')
),
activity AS (
    SELECT DISTINCT
           customer_unique_id,
           cohort_month::date AS cohort_month,
           ((EXTRACT(YEAR  FROM order_month) - EXTRACT(YEAR  FROM cohort_month)) * 12
           + (EXTRACT(MONTH FROM order_month) - EXTRACT(MONTH FROM cohort_month)))::int AS month_number
    FROM customer_orders
),
cohort_size AS (
    SELECT cohort_month, COUNT(*) AS cohort_customers
    FROM activity
    WHERE month_number = 0
    GROUP BY cohort_month
)
SELECT a.cohort_month,
       s.cohort_customers,
       a.month_number,
       COUNT(*)                                             AS active_customers,
       ROUND(100.0 * COUNT(*) / s.cohort_customers, 2)      AS retention_pct
FROM activity a
JOIN cohort_size s ON s.cohort_month = a.cohort_month
WHERE a.month_number BETWEEN 0 AND 12
GROUP BY a.cohort_month, s.cohort_customers, a.month_number;

-- name: cohort_retention_long
SELECT cohort_month, cohort_customers, month_number, active_customers, retention_pct
FROM analytics.cohort_retention
ORDER BY cohort_month, month_number;

-- name: cohort_retention_matrix
-- Pivot (one row per cohort, columns m0..m12). NULL = month not yet observable
-- or no returning customer in that month.
SELECT cohort_month,
       cohort_customers,
       MAX(retention_pct) FILTER (WHERE month_number = 0)  AS m0,
       MAX(retention_pct) FILTER (WHERE month_number = 1)  AS m1,
       MAX(retention_pct) FILTER (WHERE month_number = 2)  AS m2,
       MAX(retention_pct) FILTER (WHERE month_number = 3)  AS m3,
       MAX(retention_pct) FILTER (WHERE month_number = 4)  AS m4,
       MAX(retention_pct) FILTER (WHERE month_number = 5)  AS m5,
       MAX(retention_pct) FILTER (WHERE month_number = 6)  AS m6,
       MAX(retention_pct) FILTER (WHERE month_number = 7)  AS m7,
       MAX(retention_pct) FILTER (WHERE month_number = 8)  AS m8,
       MAX(retention_pct) FILTER (WHERE month_number = 9)  AS m9,
       MAX(retention_pct) FILTER (WHERE month_number = 10) AS m10,
       MAX(retention_pct) FILTER (WHERE month_number = 11) AS m11,
       MAX(retention_pct) FILTER (WHERE month_number = 12) AS m12
FROM analytics.cohort_retention
GROUP BY cohort_month, cohort_customers
ORDER BY cohort_month;

-- name: cohort_average_curve
-- Size-weighted average retention per month offset, counting only cohorts that
-- were old enough to be observed at that offset (avoids right-censoring bias).
WITH last_month AS (
    SELECT DATE_TRUNC('month', MAX(order_purchase_timestamp))::date AS last_month FROM orders
),
cohorts AS (
    SELECT DISTINCT cohort_month, cohort_customers FROM analytics.cohort_retention
),
offsets AS (
    SELECT generate_series(0, 12) AS month_number
),
eligible AS (
    SELECT o.month_number, c.cohort_month, c.cohort_customers
    FROM offsets o
    CROSS JOIN cohorts c
    CROSS JOIN last_month l
    WHERE c.cohort_month + make_interval(months => o.month_number) <= l.last_month
)
SELECT e.month_number,
       COUNT(*)                                                   AS cohorts_observed,
       SUM(e.cohort_customers)                                    AS customers_observed,
       COALESCE(SUM(r.active_customers), 0)                       AS active_customers,
       ROUND(100.0 * COALESCE(SUM(r.active_customers), 0)
             / NULLIF(SUM(e.cohort_customers), 0), 3)             AS weighted_retention_pct
FROM eligible e
LEFT JOIN analytics.cohort_retention r
       ON r.cohort_month = e.cohort_month AND r.month_number = e.month_number
GROUP BY e.month_number
ORDER BY e.month_number;
