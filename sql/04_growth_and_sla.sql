-- =============================================================================
-- 04_growth_and_sla.sql — Growth (LAG + rolling windows) and delivery SLA impact
-- =============================================================================
-- Late delivery: delivered date (calendar day) > estimated delivery date.
-- Delivered orders without a delivery timestamp (a known Olist data gap) are
-- excluded from SLA metrics rather than guessed.
-- =============================================================================

-- name: monthly_revenue_growth
-- Calendar is generated so months with zero sales (Nov 2016 in Olist) still
-- appear and LAG() compares true consecutive months.
WITH monthly AS (
    SELECT DATE_TRUNC('month', o.order_purchase_timestamp)::date AS month,
           COUNT(DISTINCT o.order_id)                           AS orders,
           SUM(oi.price + oi.freight_value)                     AS revenue
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    WHERE o.order_status = 'delivered'
    GROUP BY 1
),
calendar AS (
    SELECT generate_series(MIN(month), MAX(month), INTERVAL '1 month')::date AS month
    FROM monthly
),
filled AS (
    SELECT c.month,
           COALESCE(m.orders, 0)  AS orders,
           COALESCE(m.revenue, 0) AS revenue
    FROM calendar c
    LEFT JOIN monthly m ON m.month = c.month
)
SELECT month,
       orders,
       revenue,
       LAG(revenue) OVER w                                                AS prev_month_revenue,
       ROUND(100.0 * (revenue - LAG(revenue) OVER w)
             / NULLIF(LAG(revenue) OVER w, 0), 2)                         AS mom_growth_pct,
       ROUND(AVG(revenue) OVER (w ROWS BETWEEN 2 PRECEDING AND CURRENT ROW), 2)
                                                                          AS rolling_3m_avg_revenue,
       ROUND(100.0 * (SUM(revenue) OVER (w ROWS BETWEEN 2 PRECEDING AND CURRENT ROW)
             - SUM(revenue) OVER (w ROWS BETWEEN 5 PRECEDING AND 3 PRECEDING))
             / NULLIF(SUM(revenue) OVER (w ROWS BETWEEN 5 PRECEDING AND 3 PRECEDING), 0), 2)
                                                                          AS rolling_3m_growth_pct,
       SUM(revenue) OVER (w ROWS UNBOUNDED PRECEDING)                     AS cumulative_revenue,
       ROUND(revenue / NULLIF(orders, 0), 2)                              AS avg_order_value
FROM filled
WINDOW w AS (ORDER BY month)
ORDER BY month;

-- name: state_late_delivery
WITH delivered AS (
    SELECT c.customer_state,
           o.order_id,
           (o.order_delivered_customer_date::date > o.order_estimated_delivery_date::date)       AS is_late,
           GREATEST(o.order_delivered_customer_date::date - o.order_estimated_delivery_date::date, 0)
                                                                                                  AS days_late,
           EXTRACT(EPOCH FROM (o.order_delivered_customer_date - o.order_purchase_timestamp)) / 86400.0
                                                                                                  AS delivery_days
    FROM orders o
    JOIN customers c ON c.customer_id = o.customer_id
    WHERE o.order_status = 'delivered'
      AND o.order_delivered_customer_date IS NOT NULL
),
by_state AS (
    SELECT customer_state,
           COUNT(*)                                          AS delivered_orders,
           COUNT(*) FILTER (WHERE is_late)                   AS late_orders,
           ROUND(AVG(delivery_days)::numeric, 1)             AS avg_delivery_days,
           ROUND(AVG(days_late) FILTER (WHERE is_late), 1)   AS avg_days_late_when_late
    FROM delivered
    GROUP BY customer_state
)
SELECT customer_state,
       delivered_orders,
       late_orders,
       ROUND(100.0 * late_orders / delivered_orders, 2)                         AS late_rate_pct,
       ROUND(100.0 * SUM(late_orders) OVER () / SUM(delivered_orders) OVER (), 2) AS national_late_rate_pct,
       ROUND(100.0 * late_orders / delivered_orders
             - 100.0 * SUM(late_orders) OVER () / SUM(delivered_orders) OVER (), 2) AS pp_vs_national,
       avg_delivery_days,
       avg_days_late_when_late,
       RANK() OVER (ORDER BY late_orders::numeric / delivered_orders DESC)      AS late_rank
FROM by_state
ORDER BY late_rate_pct DESC, customer_state;

-- name: review_impact_by_delivery
-- Average review score by lateness bucket and the drop versus on-time orders.
WITH review_per_order AS (
    SELECT order_id, AVG(review_score)::numeric AS score
    FROM order_reviews
    GROUP BY order_id
),
delivered AS (
    SELECT o.order_id,
           o.order_delivered_customer_date::date - o.order_estimated_delivery_date::date AS days_vs_estimate
    FROM orders o
    WHERE o.order_status = 'delivered'
      AND o.order_delivered_customer_date IS NOT NULL
),
bucketed AS (
    SELECT CASE WHEN d.days_vs_estimate <= 0 THEN 0
                WHEN d.days_vs_estimate <= 3 THEN 1
                WHEN d.days_vs_estimate <= 7 THEN 2
                ELSE 3 END AS bucket_order,
           r.score
    FROM delivered d
    JOIN review_per_order r ON r.order_id = d.order_id
)
SELECT bucket_order,
       CASE bucket_order WHEN 0 THEN 'On time' WHEN 1 THEN 'Late 1-3 days'
                         WHEN 2 THEN 'Late 4-7 days' ELSE 'Late 8+ days' END       AS delivery_bucket,
       COUNT(*)                                                                    AS reviewed_orders,
       ROUND(AVG(score), 3)                                                        AS avg_review_score,
       ROUND(100.0 * AVG((score <= 2)::int), 2)                                    AS pct_negative_reviews,
       ROUND(AVG(score) - MAX(AVG(score)) FILTER (WHERE bucket_order = 0) OVER (), 3)
                                                                                   AS score_drop_vs_on_time
FROM bucketed
GROUP BY bucket_order
ORDER BY bucket_order;

-- name: review_on_time_vs_late
WITH review_per_order AS (
    SELECT order_id, AVG(review_score)::numeric AS score
    FROM order_reviews
    GROUP BY order_id
),
labelled AS (
    SELECT CASE WHEN o.order_delivered_customer_date::date > o.order_estimated_delivery_date::date
                THEN 'Late' ELSE 'On time' END AS delivery_status,
           r.score
    FROM orders o
    JOIN review_per_order r ON r.order_id = o.order_id
    WHERE o.order_status = 'delivered'
      AND o.order_delivered_customer_date IS NOT NULL
)
SELECT delivery_status,
       COUNT(*)                                                                   AS reviewed_orders,
       ROUND(AVG(score), 3)                                                       AS avg_review_score,
       ROUND(AVG(score) - FIRST_VALUE(AVG(score)) OVER (ORDER BY delivery_status DESC), 3)
                                                                                  AS score_drop_vs_on_time
FROM labelled
GROUP BY delivery_status
ORDER BY delivery_status DESC;
