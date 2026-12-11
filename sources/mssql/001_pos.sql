-- Point-of-sale system of the stores (SQL Server). Fictional, but shaped like
-- the real thing: tills write local time without an offset, voids are
-- updates, and editing a receipt deletes and re-inserts its lines.
--
-- Every table carries a rowversion. SQL Server bumps it on each insert and
-- update from one database-wide counter, which is what the extractor reads
-- incrementally. Deletes leave no row behind, so triggers record them in
-- dbo.deleted_rows, which has a rowversion of its own from the same counter.
--
-- Batches are separated by lines containing only GO. $(POS_DB) is the
-- database name (pos; pos_test in the tests), as in sqlcmd variables.

IF DB_ID('$(POS_DB)') IS NULL CREATE DATABASE [$(POS_DB)];
GO
-- Readers see the last committed version instead of waiting on writers'
-- locks, so a long extraction never blocks the tills (and vice versa).
ALTER DATABASE [$(POS_DB)] SET READ_COMMITTED_SNAPSHOT ON WITH ROLLBACK IMMEDIATE;
GO
USE [$(POS_DB)];
GO
IF OBJECT_ID('dbo.stores') IS NULL
CREATE TABLE dbo.stores (
  store_id  int           NOT NULL PRIMARY KEY,
  code      varchar(10)   NOT NULL UNIQUE,
  name      nvarchar(100) NOT NULL,
  city      nvarchar(60)  NOT NULL,
  -- IANA zone of the store; sold_at below is local time in this zone
  tz        varchar(40)   NOT NULL,
  opened_on date          NOT NULL,
  rv        rowversion
);
GO
IF OBJECT_ID('dbo.products') IS NULL
CREATE TABLE dbo.products (
  product_id int           IDENTITY PRIMARY KEY,
  sku        varchar(20)   NOT NULL UNIQUE,
  name       nvarchar(120) NOT NULL,
  category   nvarchar(40)  NOT NULL,
  price      bigint        NOT NULL CHECK (price > 0),
  active     bit           NOT NULL DEFAULT 1,
  rv         rowversion
);
GO
IF OBJECT_ID('dbo.sales') IS NULL
CREATE TABLE dbo.sales (
  sale_id    bigint       IDENTITY PRIMARY KEY,
  store_id   int          NOT NULL REFERENCES dbo.stores,
  receipt_no varchar(30)  NOT NULL UNIQUE,
  cashier    nvarchar(60) NOT NULL,
  sold_at    datetime2(0) NOT NULL,
  status     varchar(10)  NOT NULL DEFAULT 'completed' CHECK (status IN ('completed', 'voided')),
  payment    varchar(10)  NOT NULL CHECK (payment IN ('cash', 'qris', 'card')),
  total      bigint       NOT NULL,
  rv         rowversion
);
GO
IF OBJECT_ID('dbo.sale_lines') IS NULL
CREATE TABLE dbo.sale_lines (
  sale_id    bigint NOT NULL REFERENCES dbo.sales,
  line_no    int    NOT NULL,
  product_id int    NOT NULL REFERENCES dbo.products,
  qty        int    NOT NULL CHECK (qty > 0),
  unit_price bigint NOT NULL,
  discount   bigint NOT NULL DEFAULT 0,
  rv         rowversion,
  PRIMARY KEY (sale_id, line_no)
);
GO
IF OBJECT_ID('dbo.deleted_rows') IS NULL
CREATE TABLE dbo.deleted_rows (
  id         bigint        IDENTITY PRIMARY KEY,
  table_name sysname       NOT NULL,
  pk         nvarchar(200) NOT NULL, -- JSON object of the key columns
  deleted_at datetime2(3)  NOT NULL DEFAULT SYSUTCDATETIME(),
  rv         rowversion
);
GO
-- The extractor scans "rv > checkpoint" on every table: keep that a seek.
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ix_stores_rv')
  CREATE INDEX ix_stores_rv ON dbo.stores (rv);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ix_products_rv')
  CREATE INDEX ix_products_rv ON dbo.products (rv);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ix_sales_rv')
  CREATE INDEX ix_sales_rv ON dbo.sales (rv);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ix_sale_lines_rv')
  CREATE INDEX ix_sale_lines_rv ON dbo.sale_lines (rv);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'ix_deleted_rows_rv')
  CREATE INDEX ix_deleted_rows_rv ON dbo.deleted_rows (rv);
GO
CREATE OR ALTER TRIGGER dbo.trg_sale_lines_deleted ON dbo.sale_lines AFTER DELETE AS
BEGIN
  SET NOCOUNT ON;
  INSERT dbo.deleted_rows (table_name, pk)
  SELECT 'sale_lines', CONCAT('{"sale_id":', d.sale_id, ',"line_no":', d.line_no, '}') FROM deleted d;
END;
GO
CREATE OR ALTER TRIGGER dbo.trg_sales_deleted ON dbo.sales AFTER DELETE AS
BEGIN
  SET NOCOUNT ON;
  INSERT dbo.deleted_rows (table_name, pk)
  SELECT 'sales', CONCAT('{"sale_id":', d.sale_id, '}') FROM deleted d;
END;
GO
CREATE OR ALTER TRIGGER dbo.trg_products_deleted ON dbo.products AFTER DELETE AS
BEGIN
  SET NOCOUNT ON;
  INSERT dbo.deleted_rows (table_name, pk)
  SELECT 'products', CONCAT('{"product_id":', d.product_id, '}') FROM deleted d;
END;
GO
