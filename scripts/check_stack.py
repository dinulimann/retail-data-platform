"""Smoke test for the running compose stack: used by CI, handy after any change.

Waits until the pipeline has synced, built and reconciled, then checks that
Prometheus scrapes every target and loaded every rule, that Alertmanager's
config is live, and that every panel query of every Grafana dashboard runs
without an error.
"""

from __future__ import annotations

import base64
import json
import sys
import time
import urllib.request
from pathlib import Path

DASHBOARDS = Path(__file__).resolve().parents[1] / "monitoring" / "grafana" / "dashboards"
PIPELINE, PROM, AM, GRAFANA = (
    "http://127.0.0.1:9598",
    "http://127.0.0.1:9590",
    "http://127.0.0.1:9593",
    "http://127.0.0.1:3590",
)
AUTH = {"Authorization": "Basic " + base64.b64encode(b"admin:admin").decode()}


def get(url: str, headers: dict | None = None):
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=10) as r:
        body = r.read().decode()
    return json.loads(body) if body.lstrip().startswith(("{", "[")) else body


def metric(text: str, name: str) -> float | None:
    for line in text.splitlines():
        if line.startswith(name + " ") or line.startswith(name + "{"):
            return float(line.rsplit(" ", 1)[1])
    return None


def wait_for(what: str, check, timeout: float = 600) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if check():
                print(f"ok    {what}")
                return
        except Exception:  # noqa: BLE001 - not up yet
            pass
        if time.monotonic() > deadline:
            sys.exit(f"FAIL  {what} (gave up after {timeout:.0f}s)")
        time.sleep(3)


def main() -> None:
    wait_for(
        "pipeline synced both sources",
        lambda: all(
            f'rdp_sync_runs_total{{source="{s}",status="ok"}}' in (t := get(PIPELINE + "/metrics"))
            and float(t.split(f'rdp_sync_runs_total{{source="{s}",status="ok"}} ')[1].split()[0]) > 0
            for s in ("pos", "shop")
        ),
    )
    wait_for("dbt build passed", lambda: metric(get(PIPELINE + "/metrics"), "rdp_dbt_last_build_ok") == 1)
    wait_for("reconciliation ran", lambda: "rdp_reconcile_mismatched_rows{" in get(PIPELINE + "/metrics"))
    wait_for(
        "Prometheus scrapes every target",
        lambda: all(t["health"] == "up" for t in get(PROM + "/api/v1/targets")["data"]["activeTargets"]),
    )
    rules = [r for g in get(PROM + "/api/v1/rules")["data"]["groups"] for r in g["rules"]]
    print(f"ok    Prometheus loaded {len(rules)} alert rules")
    assert len(rules) >= 13, rules
    wait_for("Alertmanager is ready", lambda: get(AM + "/api/v2/status")["cluster"]["status"] == "ready")
    wait_for("Grafana provisioned both dashboards", lambda: len(get(GRAFANA + "/api/search?tag=lumbung", AUTH)) >= 2)

    failures = 0
    for path in sorted(DASHBOARDS.glob("*.json")):
        for p in json.loads(path.read_text())["panels"]:
            for t in p.get("targets", []):
                body = json.dumps(
                    {"queries": [dict(t, intervalMs=60000, maxDataPoints=500)], "from": "now-1h", "to": "now"}
                ).encode()
                req = urllib.request.Request(
                    GRAFANA + "/api/ds/query", body, {"Content-Type": "application/json", **AUTH}
                )
                try:
                    with urllib.request.urlopen(req, timeout=20) as r:
                        res = next(iter(json.load(r)["results"].values()))
                    err = res.get("error")
                except urllib.error.HTTPError as e:
                    err = f"HTTP {e.code}: {e.read()[:200]!r}"
                if err:
                    failures += 1
                    print(f"FAIL  {path.stem}: {p['title']}: {err}")
    if failures:
        sys.exit(f"{failures} dashboard queries failed")
    print("ok    every dashboard query runs")


if __name__ == "__main__":
    main()
