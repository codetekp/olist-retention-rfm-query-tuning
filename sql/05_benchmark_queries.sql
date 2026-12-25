-- =============================================================================
-- 05_benchmark_queries.sql — three realistic heavy queries for the index benchmark
-- =============================================================================
-- Placeholders in braces are filled with safely quoted literals
-- (psycopg.sql.Literal) by olist/benchmark.py. Parameters are derived from the
-- loaded data, so the same queries work on synthetic and real Olist data.
-- =============================================================================

-- name: q1_seller_scorecard
-- title: Q1 Seller weekly scorecard (top seller, last 90 days)
SELECT DATE_TRUNC('week', oi.shipping_limit_date)::date            AS week,
       COUNT(DISTINCT o.order_id)                                  AS delivered_orders,
       SUM(oi.price)                                               AS item_revenue,
       SUM(oi.freight_value)                                       AS freight,
       COUNT(DISTINCT o.order_id) FILTER (
           WHERE o.order_delivered_customer_date::date
               > o.order_estimated_delivery_date::date)            AS late_orders,
       ROUND(AVG(r.review_score), 2)                               AS avg_review_score
FROM order_items oi
JOIN orders o             ON o.order_id = oi.order_id
LEFT JOIN order_reviews r ON r.order_id = o.order_id
WHERE oi.seller_id = {seller_id}
  AND oi.shipping_limit_date >= {seller_window_start}
  AND oi.shipping_limit_date <  {seller_window_end}
  AND o.order_status = 'delivered'
GROUP BY 1
ORDER BY 1;

-- name: q2_state_city_sla
-- title: Q2 City-level delivery SLA for one state, last full month
SELECT c.customer_city,
       COUNT(DISTINCT o.order_id)                                  AS delivered_orders,
       COUNT(DISTINCT o.order_id) FILTER (
           WHERE o.order_delivered_customer_date::date
               > o.order_estimated_delivery_date::date)            AS late_orders,
       SUM(oi.price + oi.freight_value)                            AS revenue
FROM orders o
JOIN customers c    ON c.customer_id = o.customer_id
JOIN order_items oi ON oi.order_id = o.order_id
WHERE o.order_status = 'delivered'
  AND o.order_purchase_timestamp >= {month_start}
  AND o.order_purchase_timestamp <  {month_end}
  AND c.customer_state = {state}
GROUP BY c.customer_city
ORDER BY revenue DESC;

-- name: q3_negative_review_triage
-- title: Q3 Negative-review triage queue (1-2 stars, last 30 days) by seller state
SELECT s.seller_state,
       COUNT(DISTINCT r.review_id)                                 AS negative_reviews,
       COUNT(DISTINCT o.order_id) FILTER (
           WHERE o.order_delivered_customer_date IS NULL
              OR o.order_delivered_customer_date::date
               > o.order_estimated_delivery_date::date)            AS late_or_undelivered,
       ROUND(AVG(r.review_score), 2)                               AS avg_score,
       SUM(oi.price + oi.freight_value)                            AS revenue_at_risk
FROM order_reviews r
JOIN orders o       ON o.order_id = r.order_id
JOIN order_items oi ON oi.order_id = o.order_id
JOIN sellers s      ON s.seller_id = oi.seller_id
WHERE r.review_score <= 2
  AND r.review_creation_date >= {review_window_start}
  AND r.review_creation_date <  {review_window_end}
GROUP BY s.seller_state
ORDER BY negative_reviews DESC, s.seller_state;
