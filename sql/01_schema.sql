-- =============================================================================
-- 01_schema.sql — Normalized (3NF) schema for the Olist Brazilian E-Commerce data
-- =============================================================================
-- Idempotent: drops and recreates every object, so the ETL can rebuild from
-- scratch on every run. Only PRIMARY KEY / UNIQUE indexes are created here;
-- secondary (tuning) indexes live in 05_indexes.sql so the benchmark can
-- measure the database before and after them.
--
-- Identity model (kept exactly as Olist ships it):
--   * customers.customer_id        -> one row PER ORDER (orders.customer_id is UNIQUE, 1:1)
--   * customers.customer_unique_id -> the real, returning human being.
--   Any customer-level metric (RFM, retention, repeat rate) MUST group by
--   customer_unique_id; grouping by customer_id makes every customer look like
--   a one-time buyer.
-- =============================================================================

DROP SCHEMA IF EXISTS analytics CASCADE;

DROP TABLE IF EXISTS
    order_reviews,
    order_payments,
    order_items,
    orders,
    products,
    sellers,
    customers,
    geolocation,
    product_category_name_translation
CASCADE;

DROP DOMAIN IF EXISTS olist_id;

CREATE SCHEMA analytics;
COMMENT ON SCHEMA analytics IS 'Views built by sql/02_*.sql and sql/03_*.sql';

-- -----------------------------------------------------------------------------
-- Olist surrogate keys are 32-char lowercase hex (md5-style). One DOMAIN holds
-- the format rule for every key/foreign-key column, and COLLATE "C" makes key
-- comparisons plain byte comparisons: B-Tree probes, sorts and DISTINCT ON over
-- ids skip the locale-aware strcoll() of the database default (en_US.utf8),
-- which matters for joins on 100K+ rows. Hex ids have no linguistic order, so
-- nothing is lost.
-- -----------------------------------------------------------------------------
CREATE DOMAIN olist_id AS TEXT COLLATE "C"
    CONSTRAINT chk_olist_id_format CHECK (VALUE ~ '^[0-9a-f]{32}$');

-- -----------------------------------------------------------------------------
-- Product category dictionary (Portuguese -> English)
-- -----------------------------------------------------------------------------
CREATE TABLE product_category_name_translation (
    product_category_name         TEXT PRIMARY KEY,
    product_category_name_english TEXT NOT NULL,
    CONSTRAINT chk_category_name_not_blank
        CHECK (btrim(product_category_name) <> '' AND product_category_name = btrim(product_category_name)),
    CONSTRAINT chk_category_english_not_blank
        CHECK (btrim(product_category_name_english) <> '')
);

-- -----------------------------------------------------------------------------
-- Geolocation: one row per 5-digit zip-code prefix.
-- The raw Olist file has ~1M rows with many points per prefix; that violates
-- 2NF (lat/lng depend on the individual point, city/state on the prefix), so
-- the ETL collapses it to one centroid per prefix. Prefixes referenced by
-- customers/sellers but absent from the raw file are kept with NULL coordinates
-- so the foreign keys stay enforceable.
-- -----------------------------------------------------------------------------
CREATE TABLE geolocation (
    geolocation_zip_code_prefix CHAR(5)      PRIMARY KEY,
    geolocation_lat             NUMERIC(9,6),
    geolocation_lng             NUMERIC(9,6),
    geolocation_city            TEXT         NOT NULL,
    geolocation_state           CHAR(2)      NOT NULL,
    source_point_count          INTEGER      NOT NULL DEFAULT 0,
    CONSTRAINT chk_geo_zip_format   CHECK (geolocation_zip_code_prefix ~ '^[0-9]{5}$'),
    CONSTRAINT chk_geo_lat_brazil   CHECK (geolocation_lat BETWEEN -34.0 AND 5.5),
    CONSTRAINT chk_geo_lng_brazil   CHECK (geolocation_lng BETWEEN -74.0 AND -34.0),
    CONSTRAINT chk_geo_latlng_pair  CHECK ((geolocation_lat IS NULL) = (geolocation_lng IS NULL)),
    CONSTRAINT chk_geo_state_format CHECK (geolocation_state ~ '^[A-Z]{2}$'),
    CONSTRAINT chk_geo_city_not_blank CHECK (btrim(geolocation_city) <> ''),
    CONSTRAINT chk_geo_point_count  CHECK (source_point_count >= 0)
);

-- -----------------------------------------------------------------------------
-- Customers (per-order customer key + true human identity)
-- -----------------------------------------------------------------------------
CREATE TABLE customers (
    customer_id              olist_id PRIMARY KEY,
    customer_unique_id       olist_id NOT NULL,
    customer_zip_code_prefix CHAR(5)  NOT NULL
        REFERENCES geolocation (geolocation_zip_code_prefix),
    customer_city            TEXT     NOT NULL,
    customer_state           CHAR(2)  NOT NULL,
    CONSTRAINT chk_customer_state_format     CHECK (customer_state ~ '^[A-Z]{2}$'),
    CONSTRAINT chk_customer_city_not_blank   CHECK (btrim(customer_city) <> '')
);
COMMENT ON COLUMN customers.customer_id IS
    'Per-ORDER customer key. Olist issues a new customer_id for every order (orders.customer_id is UNIQUE).';
COMMENT ON COLUMN customers.customer_unique_id IS
    'The real human customer. Group by this column for RFM, cohorts and repeat-purchase analysis.';

-- -----------------------------------------------------------------------------
-- Sellers
-- -----------------------------------------------------------------------------
CREATE TABLE sellers (
    seller_id              olist_id PRIMARY KEY,
    seller_zip_code_prefix CHAR(5)  NOT NULL
        REFERENCES geolocation (geolocation_zip_code_prefix),
    seller_city            TEXT     NOT NULL,
    seller_state           CHAR(2)  NOT NULL,
    CONSTRAINT chk_seller_state_format   CHECK (seller_state ~ '^[A-Z]{2}$'),
    CONSTRAINT chk_seller_city_not_blank CHECK (btrim(seller_city) <> '')
);

-- -----------------------------------------------------------------------------
-- Products (column names fix Olist's "lenght" typo)
-- -----------------------------------------------------------------------------
CREATE TABLE products (
    product_id                 olist_id PRIMARY KEY,
    product_category_name      TEXT
        REFERENCES product_category_name_translation (product_category_name),
    product_name_length        SMALLINT,
    product_description_length INTEGER,
    product_photos_qty         SMALLINT,
    product_weight_g           INTEGER,
    product_length_cm          SMALLINT,
    product_height_cm          SMALLINT,
    product_width_cm           SMALLINT,
    CONSTRAINT chk_product_name_length        CHECK (product_name_length >= 0),
    CONSTRAINT chk_product_description_length CHECK (product_description_length >= 0),
    CONSTRAINT chk_product_photos_qty         CHECK (product_photos_qty >= 0),
    CONSTRAINT chk_product_weight_g           CHECK (product_weight_g >= 0),
    CONSTRAINT chk_product_dimensions
        CHECK (product_length_cm >= 0 AND product_height_cm >= 0 AND product_width_cm >= 0)
);

-- -----------------------------------------------------------------------------
-- Orders
-- -----------------------------------------------------------------------------
CREATE TABLE orders (
    order_id                      olist_id  PRIMARY KEY,
    customer_id                   olist_id  NOT NULL UNIQUE
        REFERENCES customers (customer_id),
    order_status                  TEXT      NOT NULL,
    order_purchase_timestamp      TIMESTAMP NOT NULL,
    order_approved_at             TIMESTAMP,
    order_delivered_carrier_date  TIMESTAMP,
    order_delivered_customer_date TIMESTAMP,
    order_estimated_delivery_date TIMESTAMP NOT NULL,
    CONSTRAINT chk_order_status CHECK (order_status IN (
        'created', 'approved', 'invoiced', 'processing',
        'shipped', 'delivered', 'unavailable', 'canceled')),
    CONSTRAINT chk_order_approved_after_purchase
        CHECK (order_approved_at IS NULL OR order_approved_at >= order_purchase_timestamp),
    CONSTRAINT chk_order_carrier_after_purchase
        CHECK (order_delivered_carrier_date IS NULL OR order_delivered_carrier_date >= order_purchase_timestamp),
    CONSTRAINT chk_order_delivered_after_purchase
        CHECK (order_delivered_customer_date IS NULL OR order_delivered_customer_date >= order_purchase_timestamp),
    CONSTRAINT chk_order_estimate_after_purchase
        CHECK (order_estimated_delivery_date >= date_trunc('day', order_purchase_timestamp))
);
COMMENT ON COLUMN orders.customer_id IS
    'Per-order customer key (1:1 with orders). Join to customers.customer_unique_id for the real person.';

-- -----------------------------------------------------------------------------
-- Order items (one row per unit line; order_item_id is 1..n within an order)
-- -----------------------------------------------------------------------------
CREATE TABLE order_items (
    order_id            olist_id      NOT NULL REFERENCES orders (order_id),
    order_item_id       SMALLINT      NOT NULL,
    product_id          olist_id      NOT NULL REFERENCES products (product_id),
    seller_id           olist_id      NOT NULL REFERENCES sellers (seller_id),
    shipping_limit_date TIMESTAMP     NOT NULL,
    price               NUMERIC(10,2) NOT NULL,
    freight_value       NUMERIC(10,2) NOT NULL,
    PRIMARY KEY (order_id, order_item_id),
    CONSTRAINT chk_order_item_id_positive CHECK (order_item_id >= 1),
    CONSTRAINT chk_price_non_negative     CHECK (price >= 0),
    CONSTRAINT chk_freight_non_negative   CHECK (freight_value >= 0)
);

-- -----------------------------------------------------------------------------
-- Order payments (an order can be paid with several instruments)
-- -----------------------------------------------------------------------------
CREATE TABLE order_payments (
    order_id             olist_id      NOT NULL REFERENCES orders (order_id),
    payment_sequential   SMALLINT      NOT NULL,
    payment_type         TEXT          NOT NULL,
    payment_installments SMALLINT      NOT NULL,
    payment_value        NUMERIC(10,2) NOT NULL,
    PRIMARY KEY (order_id, payment_sequential),
    CONSTRAINT chk_payment_sequential_positive CHECK (payment_sequential >= 1),
    CONSTRAINT chk_payment_type CHECK (payment_type IN (
        'credit_card', 'boleto', 'voucher', 'debit_card', 'not_defined')),
    CONSTRAINT chk_payment_installments CHECK (payment_installments >= 0),
    CONSTRAINT chk_payment_value_non_negative CHECK (payment_value >= 0)
);

-- -----------------------------------------------------------------------------
-- Order reviews (raw file contains duplicate review_id rows; ETL dedupes them
-- through a staging table with DISTINCT ON (review_id))
-- -----------------------------------------------------------------------------
CREATE TABLE order_reviews (
    review_id               olist_id  PRIMARY KEY,
    order_id                olist_id  NOT NULL REFERENCES orders (order_id),
    review_score            SMALLINT  NOT NULL,
    review_comment_title    TEXT,
    review_comment_message  TEXT,
    review_creation_date    TIMESTAMP NOT NULL,
    review_answer_timestamp TIMESTAMP,
    CONSTRAINT chk_review_score_range CHECK (review_score BETWEEN 1 AND 5),
    CONSTRAINT chk_review_title_not_blank   CHECK (btrim(review_comment_title) <> ''),
    CONSTRAINT chk_review_message_not_blank CHECK (btrim(review_comment_message) <> '')
);
