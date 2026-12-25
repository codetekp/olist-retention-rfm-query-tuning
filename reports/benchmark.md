| Query | Before (ms) | After (ms) | Reduction (ms) | Speedup | Buffers hit/read before | Buffers hit/read after | Plan before | Plan after |
|---|---:|---:|---:|---:|---:|---:|---|---|
| Q1 Seller weekly scorecard (top seller, last 90 days) | 28.03 | 3.52 | 24.51 | **8.0x faster** | 5,388/0 | 2,482/0 | Seq Scan(order_reviews), Seq Scan(order_items), Index Scan(orders_pkey) | Index Only Scan(idx_order_items_seller_shiplimit), Index Scan(orders_pkey), Index Only Scan(idx_order_reviews_order_id) |
| Q2 City-level delivery SLA for one state, last full month | 20.73 | 12.65 | 8.08 | **1.6x faster** | 6,160/0 | 4,832/0 | Seq Scan(customers), Seq Scan(orders), Index Scan(order_items_pkey) | Index Only Scan(idx_customers_state_city), Bitmap Index Scan(idx_orders_delivered_purchase_ts), Index Scan(order_items_pkey) |
| Q3 Negative-review triage queue (1-2 stars, last 30 days) by seller state | 17.17 | 11.15 | 6.02 | **1.5x faster** | 10,019/0 | 8,987/0 | Seq Scan(order_reviews), Index Scan(orders_pkey), Index Scan(order_items_pkey), Seq Scan(sellers) | Bitmap Index Scan(idx_order_reviews_negative_created), Index Scan(orders_pkey), Index Scan(order_items_pkey), Seq Scan(sellers) |

_EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON); 1 warm-up run discarded, median of 5 measured runs. PostgreSQL 18.7 (Debian 18.7-1.pgdg13+5)._
