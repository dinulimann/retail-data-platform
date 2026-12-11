"""Writes the Grafana dashboards as JSON. Run after editing: python monitoring/grafana/build_dashboards.py"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).parent / "dashboards"
PROM = {"type": "prometheus", "uid": "prometheus"}
DW = {"type": "grafana-postgresql-datasource", "uid": "warehouse"}


class Layout:
    def __init__(self):
        self.panels, self.y, self.x, self.row_h, self.id = [], 0, 0, 0, 0

    def add(self, panel: dict, w: int, h: int) -> None:
        if self.x + w > 24:
            self.x, self.y = 0, self.y + self.row_h
            self.row_h = 0
        self.id += 1
        panel.update(id=self.id, gridPos={"x": self.x, "y": self.y, "w": w, "h": h})
        self.panels.append(panel)
        self.x += w
        self.row_h = max(self.row_h, h)

    def row(self, title: str) -> None:
        if self.x:
            self.x, self.y = 0, self.y + self.row_h
        self.id += 1
        self.panels.append(
            {
                "type": "row",
                "title": title,
                "id": self.id,
                "collapsed": False,
                "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1},
                "panels": [],
            }
        )
        self.y += 1
        self.row_h = 0


def prom(expr: str, legend: str = "", instant: bool = False) -> dict:
    return {
        "datasource": PROM,
        "expr": expr,
        "legendFormat": legend,
        "refId": "A",
        "instant": instant,
        "range": not instant,
    }


def sql(query: str, fmt: str = "table") -> dict:
    return {"datasource": DW, "rawSql": query, "format": fmt, "refId": "A", "editorMode": "code", "rawQuery": True}


def stat(title, target, unit="none", thresholds=None, desc="", mappings=None, color_mode="background"):
    steps = thresholds or [{"color": "green", "value": None}]
    return {
        "type": "stat",
        "title": title,
        "description": desc,
        "datasource": target["datasource"],
        "targets": [target],
        "fieldConfig": {
            "defaults": {"unit": unit, "thresholds": {"mode": "absolute", "steps": steps}, "mappings": mappings or []},
            "overrides": [],
        },
        "options": {
            "colorMode": color_mode,
            "graphMode": "none",
            "reduceOptions": {"calcs": ["lastNotNull"]},
            "textMode": "value_and_name",
        },
    }


def series(title, targets, unit="none", desc="", stack=False, draw="line"):
    return {
        "type": "timeseries",
        "title": title,
        "description": desc,
        "datasource": targets[0]["datasource"],
        "targets": [dict(t, refId=chr(65 + i)) for i, t in enumerate(targets)],
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "custom": {
                    "drawStyle": draw,
                    "fillOpacity": 60 if draw == "bars" else 10,
                    "lineWidth": 2,
                    "showPoints": "never",
                    "stacking": {"mode": "normal" if stack else "none"},
                },
            },
            "overrides": [],
        },
        "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}},
    }


def table(title, target, desc="", overrides=None):
    return {
        "type": "table",
        "title": title,
        "description": desc,
        "datasource": target["datasource"],
        "targets": [target],
        "fieldConfig": {"defaults": {}, "overrides": overrides or []},
        "options": {"showHeader": True, "cellHeight": "sm"},
    }


def IDR(column: str) -> dict:  # noqa: N802 - reads like a unit
    return {"matcher": {"id": "byName", "options": column}, "properties": [{"id": "unit", "value": "currencyIDR"}]}


def bars(title, target, unit="none", desc=""):
    return {
        "type": "barchart",
        "title": title,
        "description": desc,
        "datasource": target["datasource"],
        "targets": [target],
        "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
        "options": {"orientation": "horizontal", "showValue": "auto", "legend": {"showLegend": False}},
    }


def dashboard(uid, title, panels, refresh="10s", time_from="now-1h", desc=""):
    return {
        "uid": uid,
        "title": title,
        "description": desc,
        "tags": ["lumbung"],
        "timezone": "browser",
        "schemaVersion": 41,
        "version": 1,
        "refresh": refresh,
        "time": {"from": time_from, "to": "now"},
        "panels": panels,
        "templating": {"list": []},
        "annotations": {"list": []},
        "editable": False,
    }


RED_AT = lambda v: [{"color": "green", "value": None}, {"color": "red", "value": v}]  # noqa: E731
UP = [{"type": "value", "options": {"0": {"text": "DOWN", "color": "red"}, "1": {"text": "UP", "color": "green"}}}]


def pipeline() -> dict:
    L = Layout()
    L.row("Is the warehouse up to date?")
    L.add(
        stat(
            "Source",
            prom("rdp_source_up", "{{source}}", True),
            mappings=UP,
            thresholds=[{"color": "red", "value": None}, {"color": "green", "value": 1}],
        ),
        4,
        4,
    )
    L.add(
        stat(
            "Since last sync",
            prom("time() - rdp_last_success_timestamp_seconds", "{{source}}", True),
            "s",
            [{"color": "green", "value": None}, {"color": "orange", "value": 60}, {"color": "red", "value": 120}],
            "PipelineStalled fires above 120 s.",
        ),
        5,
        4,
    )
    L.add(
        stat(
            "Marts age",
            prom("time() - rdp_dbt_last_success_timestamp_seconds", "marts", True),
            "s",
            [{"color": "green", "value": None}, {"color": "orange", "value": 300}, {"color": "red", "value": 900}],
            "Time since dbt last built successfully.",
        ),
        4,
        4,
    )
    L.add(
        stat(
            "Mismatched rows",
            prom("sum(rdp_reconcile_mismatched_rows) or vector(0)", "confirmed", True),
            thresholds=RED_AT(1),
            desc="Rows that still differ after repeated syncs. Should be 0.",
        ),
        4,
        4,
    )
    L.add(
        stat(
            "Alerts firing",
            prom('count(ALERTS{alertstate="firing"}) or vector(0)', "firing", True),
            thresholds=RED_AT(1),
        ),
        3,
        4,
    )
    L.add(
        stat(
            "dbt failed",
            prom("sum by (resource_type) (rdp_dbt_failed_nodes)", "{{resource_type}}s", True),
            thresholds=RED_AT(1),
        ),
        4,
        4,
    )

    L.row("Throughput and lag")
    L.add(
        series(
            "Rows read per second", [prom("sum by (source) (rate(rdp_rows_read_total[1m]))", "{{source}}")], "rows/s"
        ),
        8,
        8,
    )
    L.add(
        series(
            "Sync duration, p95",
            [
                prom(
                    "histogram_quantile(0.95, sum by (source, le) (rate(rdp_sync_duration_seconds_bucket[5m])))",
                    "{{source}}",
                )
            ],
            "s",
        ),
        8,
        8,
    )
    L.add(
        series(
            "Sync failures",
            [prom('sum by (source) (increase(rdp_sync_runs_total{status="failed"}[1m]))', "{{source}}")],
            draw="bars",
        ),
        8,
        8,
    )
    L.add(series("POS backlog (committed, not landed)", [prom("rdp_backlog_rows", "{{table}}")], stack=True), 8, 8)
    L.add(series("Shop CDC lag", [prom("rdp_cdc_lag_bytes", "binlog bytes behind")], "bytes"), 8, 8)
    L.add(
        series(
            "Data freshness",
            [
                prom("time() - rdp_last_success_timestamp_seconds", "{{source}} sync"),
                prom("time() - rdp_dbt_last_success_timestamp_seconds", "marts"),
            ],
            "s",
        ),
        8,
        8,
    )

    L.row("Source health")
    L.add(
        series(
            "Oldest open POS write transaction",
            [prom("rdp_mssql_oldest_transaction_seconds", "seconds open")],
            "s",
            "Anything open longer than a sync holds extraction back (MIN_ACTIVE_ROWVERSION).",
        ),
        8,
        8,
    )
    L.add(series("POS deadlocks", [prom("increase(rdp_mssql_deadlocks[5m])", "per 5 min")], draw="bars"), 8, 8)
    L.add(series("dbt build", [prom("rdp_dbt_build_duration_seconds", "duration")], "s"), 8, 8)

    L.row("Incidents")
    L.add(
        series(
            "Confirmed mismatches by table",
            [prom("sum by (table) (rdp_reconcile_mismatched_rows)", "{{table}}")],
            draw="bars",
        ),
        10,
        9,
    )
    L.add(
        table(
            "Alert timeline (ops.alerts)",
            sql(
                """select starts_at as "started", alertname as "alert", severity, status,
                  coalesce(labels->>'source', labels->>'table', '') as "where",
                  case when status = 'resolved' then ends_at - starts_at end as "lasted",
                  annotations->>'summary' as summary
             from ops.alerts order by starts_at desc limit 50"""
            ),
            "Every alert Alertmanager delivered, recorded by the alert sink.",
        ),
        14,
        9,
    )
    return dashboard(
        "lumbung-pipeline",
        "Lumbung · Pipeline operations",
        L.panels,
        desc="Is the warehouse complete, correct and fresh? Alerts link to runbooks in docs/runbooks.",
    )


def sales() -> dict:
    L = Layout()
    today = "(now() at time zone 'Asia/Jakarta')::date"
    L.row("Today")
    for title, where in [
        ("Revenue today, all channels", ""),
        ("In stores", "and channel = 'store'"),
        ("Online", "and channel = 'online'"),
    ]:
        L.add(
            stat(
                title,
                sql(
                    f"select coalesce(sum(revenue), 0) as revenue from marts.fct_daily_sales "
                    f"where business_date = {today} {where}"
                ),
                "currencyIDR",
                color_mode="value",
            ),
            6,
            4,
        )
    L.add(
        stat(
            "Low-stock SKUs",
            sql("select count(*) as low from marts.fct_stock where is_low"),
            thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}],
            color_mode="value",
        ),
        6,
        4,
    )

    L.row("Trend")
    L.add(
        series(
            "Daily revenue by channel (complete days)",
            [
                sql(
                    f"""select business_date::timestamp as time, channel, sum(revenue) as revenue
             from marts.fct_daily_sales
            where $__timeFilter(business_date::timestamp) and business_date < {today}  -- today is partial
            group by 1, 2 order by 1""",
                    "time_series",
                )
            ],
            "currencyIDR",
            stack=True,
            draw="bars",
        ),
        16,
        9,
    )
    L.add(
        bars(
            "Revenue by category, last 7 days",
            sql(
                f"""select category, sum(revenue) as revenue from marts.fct_daily_sales
             where business_date > {today} - 7 group by 1 order by 2 desc"""
            ),
            "currencyIDR",
        ),
        8,
        9,
    )

    L.row("Stores and stock")
    L.add(
        bars(
            "Revenue by store, last 7 days (local business date)",
            sql(
                f"""select s.store_name || ' (' || s.store_code || ')' as store, sum(d.revenue) as revenue
              from marts.fct_daily_sales d join marts.dim_store s using (store_code)
             where d.business_date > {today} - 7 group by 1 order by 2 desc"""
            ),
            "currencyIDR",
        ),
        12,
        10,
    )
    L.add(
        table(
            "Stock running out first",
            sql(
                """select warehouse, sku, product_name as product, on_hand as "on hand",
                  days_of_cover as "days of cover", case when is_low then 'LOW' else '' end as flag
             from marts.fct_stock order by days_of_cover nulls last, on_hand limit 50"""
            ),
            "Ordered by days of cover at the last 14 days' online pace. LOW = under 20 units.",
        ),
        12,
        10,
    )
    L.add(
        table(
            "Refunds and voids, last 7 days",
            sql(
                f"""select business_date::text as date, store_code as store, sum(refunded) as refunded,
                   sum(voided_receipts) as "voided receipts"
              from marts.fct_daily_sales where business_date > {today} - 7
             group by 1, 2 having sum(refunded) > 0 or sum(voided_receipts) > 0 order by 1 desc, 3 desc"""
            ),
            overrides=[IDR("refunded")],
        ),
        12,
        9,
    )
    L.add(
        table(
            "Price changes (type 2 history)",
            sql(
                """select to_char(changed_at at time zone 'Asia/Jakarta', 'YYYY-MM-DD HH24:MI') as "changed at (WIB)",
                  sku, product, previous_price as "was", price as "now"
             from (select h.valid_from as changed_at, p.sku, p.product_name as product, h.price,
                          lag(h.price) over (partition by h.product_id order by h.valid_from) as previous_price
                     from marts.dim_product_price_history h join marts.dim_product p using (product_id)) x
            where previous_price is not null  -- a product's first version is not a change
            order by changed_at desc limit 30"""
            ),
            overrides=[IDR("was"), IDR("now")],
        ),
        12,
        9,
    )
    return dashboard(
        "lumbung-sales",
        "Lumbung · Sales",
        L.panels,
        refresh="1m",
        time_from="now-30d",
        desc="Built on the dbt marts. Store sales count on the store's local date (WIB/WITA/WIT).",
    )


if __name__ == "__main__":
    for name, d in {"pipeline": pipeline(), "sales": sales()}.items():
        (OUT / f"{name}.json").write_text(json.dumps(d, indent=2) + "\n")
        print(f"wrote {name}.json ({len(d['panels'])} panels)")
