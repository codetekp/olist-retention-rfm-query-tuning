-- =============================================================================
-- 02_rfm_segmentation.sql — RFM scoring & segmentation per REAL customer
-- =============================================================================
-- Grain: customers.customer_unique_id (the human), NEVER customers.customer_id
-- (which Olist re-issues on every order and would make everyone a 1-order
-- buyer, collapsing Frequency to a constant).
--
-- Revenue definition (used everywhere, and reconciled in tests):
--   delivered revenue = SUM(order_items.price + order_items.freight_value)
--                       over orders with order_status = 'delivered'.
--
-- Scores: NTILE(5) over the customer base, 5 = best.
--   R: more recent last purchase      -> higher score
--   F: more delivered orders          -> higher score (ties broken by monetary,
--      because ~97% of Olist customers buy exactly once)
--   M: more delivered revenue         -> higher score
-- Each window has a unique final ORDER BY key so results are deterministic.
-- =============================================================================

-- name: create_rfm_view
CREATE OR REPLACE VIEW analytics.rfm_customer_scores AS
WITH delivered_orders AS (
    SELECT c.customer_unique_id,
           o.order_id,
           o.order_purchase_timestamp
    FROM orders o
    JOIN customers c ON c.customer_id = o.customer_id
    WHERE o.order_status = 'delivered'
),
order_revenue AS (
    SELECT oi.order_id,
           SUM(oi.price + oi.freight_value) AS order_revenue
    FROM order_items oi
    GROUP BY oi.order_id
),
snapshot AS (
    -- analysis "today" = day after the last purchase in the data set
    SELECT (MAX(order_purchase_timestamp) + INTERVAL '1 day')::date AS as_of_date
    FROM orders
),
customer_rfm AS (
    SELECT d.customer_unique_id,
           MAX(d.order_purchase_timestamp)              AS last_purchase_at,
           COUNT(DISTINCT d.order_id)                   AS frequency,
           COALESCE(SUM(r.order_revenue), 0)::numeric(14,2) AS monetary
    FROM delivered_orders d
    LEFT JOIN order_revenue r ON r.order_id = d.order_id
    GROUP BY d.customer_unique_id
),
scored AS (
    SELECT cr.customer_unique_id,
           cr.last_purchase_at,
           (s.as_of_date - cr.last_purchase_at::date)   AS recency_days,
           cr.frequency,
           cr.monetary,
           NTILE(5) OVER (ORDER BY cr.last_purchase_at ASC, cr.customer_unique_id)            AS r_score,
           NTILE(5) OVER (ORDER BY cr.frequency ASC, cr.monetary ASC, cr.customer_unique_id)  AS f_score,
           NTILE(5) OVER (ORDER BY cr.monetary ASC, cr.customer_unique_id)                    AS m_score
    FROM customer_rfm cr
    CROSS JOIN snapshot s
)
SELECT customer_unique_id,
       last_purchase_at,
       recency_days,
       frequency,
       monetary,
       r_score,
       f_score,
       m_score,
       (r_score::text || f_score::text || m_score::text) AS rfm_cell,
       CASE
           WHEN r_score >= 4 AND f_score >= 4 AND m_score >= 4 THEN 'Champions'
           WHEN r_score >= 3 AND f_score + m_score >= 7        THEN 'Loyal'
           WHEN r_score >= 3                                   THEN 'Potential'
           WHEN f_score + m_score >= 6                         THEN 'At-Risk'
           ELSE 'Hibernating'
       END AS segment
FROM scored;

-- name: rfm_segment_summary
-- One row per segment with share of customers and % of total delivered revenue.
SELECT segment,
       COUNT(*)                                                         AS customers,
       ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2)               AS pct_customers,
       SUM(monetary)                                                    AS revenue,
       ROUND(100.0 * SUM(monetary) / SUM(SUM(monetary)) OVER (), 2)     AS pct_revenue,
       ROUND(AVG(recency_days), 1)                                      AS avg_recency_days,
       ROUND(AVG(frequency), 3)                                         AS avg_frequency,
       ROUND(AVG(monetary), 2)                                          AS avg_monetary,
       ROUND(100.0 * AVG((frequency > 1)::int), 2)                      AS pct_repeat_buyers
FROM analytics.rfm_customer_scores
GROUP BY segment
ORDER BY CASE segment
             WHEN 'Champions'   THEN 1
             WHEN 'Loyal'       THEN 2
             WHEN 'Potential'   THEN 3
             WHEN 'At-Risk'     THEN 4
             WHEN 'Hibernating' THEN 5
         END;

-- name: rfm_score_grid
-- Recency x Frequency grid (customers and revenue per cell) for the heatmap.
SELECT r_score,
       f_score,
       COUNT(*)       AS customers,
       SUM(monetary)  AS revenue
FROM analytics.rfm_customer_scores
GROUP BY r_score, f_score
ORDER BY r_score, f_score;

-- name: rfm_total_delivered_revenue
-- Independent control total used to reconcile the segment sums.
SELECT SUM(oi.price + oi.freight_value) AS total_delivered_revenue
FROM orders o
JOIN order_items oi ON oi.order_id = o.order_id
WHERE o.order_status = 'delivered';

-- name: customer_identity_check
-- Shows why customer_unique_id (not customer_id) is the right RFM grain.
SELECT COUNT(DISTINCT c.customer_id)                         AS customer_ids,
       COUNT(DISTINCT c.customer_unique_id)                  AS unique_customers,
       ROUND(COUNT(DISTINCT o.order_id)::numeric
             / COUNT(DISTINCT c.customer_id), 4)             AS orders_per_customer_id,
       ROUND(COUNT(DISTINCT o.order_id)::numeric
             / COUNT(DISTINCT c.customer_unique_id), 4)      AS orders_per_unique_customer
FROM customers c
JOIN orders o ON o.customer_id = c.customer_id;
