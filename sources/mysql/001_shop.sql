-- Online shop and warehouse stock (MySQL 8.4). Fictional. Timestamps are UTC.
-- The platform reads this database from the binlog (row events), so nothing
-- here needs to know it is being replicated: no triggers, no extra columns.
--
-- Statements are separated by semicolons at the end of a line. $(SHOP_DB) is
-- the database name (shop; shop_test in the tests).

CREATE DATABASE IF NOT EXISTS `$(SHOP_DB)` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `$(SHOP_DB)`.customers (
  id         BIGINT AUTO_INCREMENT PRIMARY KEY,
  email      VARCHAR(120) NOT NULL UNIQUE,
  full_name  VARCHAR(120) NOT NULL,
  city       VARCHAR(60)  NOT NULL,
  created_at DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  updated_at DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3)
);

CREATE TABLE IF NOT EXISTS `$(SHOP_DB)`.orders (
  id           BIGINT AUTO_INCREMENT PRIMARY KEY,
  order_no     VARCHAR(30) NOT NULL UNIQUE,
  customer_id  BIGINT      NOT NULL,
  status       ENUM('pending', 'paid', 'shipped', 'delivered', 'cancelled', 'refunded') NOT NULL DEFAULT 'pending',
  shipping_fee INT         NOT NULL DEFAULT 0,
  total        BIGINT      NOT NULL,
  created_at   DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  paid_at      DATETIME(3) NULL,
  updated_at   DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  CONSTRAINT fk_orders_customer FOREIGN KEY (customer_id) REFERENCES `$(SHOP_DB)`.customers (id)
);

CREATE TABLE IF NOT EXISTS `$(SHOP_DB)`.order_items (
  order_id   BIGINT      NOT NULL,
  line_no    INT         NOT NULL,
  -- typed in by merchandisers; not always in the POS format (see the dbt staging model)
  sku        VARCHAR(30) NOT NULL,
  qty        INT         NOT NULL,
  unit_price BIGINT      NOT NULL,
  PRIMARY KEY (order_id, line_no),
  CONSTRAINT fk_items_order FOREIGN KEY (order_id) REFERENCES `$(SHOP_DB)`.orders (id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS `$(SHOP_DB)`.stock_levels (
  warehouse  VARCHAR(10) NOT NULL,
  sku        VARCHAR(30) NOT NULL,
  on_hand    INT         NOT NULL,
  updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (warehouse, sku)
);
