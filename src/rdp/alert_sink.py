"""Receives Alertmanager webhooks and records them in ops.alerts.

Keeping alerts in the warehouse puts the incident timeline next to the data:
an RCA can line up when an alert fired with what ops.runs and raw.changes show
for the same minutes.
"""

from __future__ import annotations

import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import db
from .config import Settings

log = logging.getLogger(__name__)

UPSERT = """
insert into ops.alerts (fingerprint, starts_at, alertname, severity, status, ends_at, labels, annotations)
values (%s, %s, %s, %s, %s, nullif(%s, '0001-01-01T00:00:00Z')::timestamptz, %s, %s)
on conflict (fingerprint, starts_at) do update
   set status = excluded.status, ends_at = excluded.ends_at, annotations = excluded.annotations, last_seen = now()
"""


def record(s: Settings, payload: dict) -> int:
    alerts = payload.get("alerts", [])
    with db.warehouse(s) as wh, wh.transaction():
        for a in alerts:
            labels = a.get("labels", {})
            wh.execute(
                UPSERT,
                (
                    a["fingerprint"],
                    a["startsAt"],
                    labels.get("alertname", "?"),
                    labels.get("severity"),
                    a["status"],
                    a.get("endsAt") or "0001-01-01T00:00:00Z",
                    json.dumps(labels),
                    json.dumps(a.get("annotations", {})),
                ),
            )
            log.info("alert %s %s %s", a["status"], labels.get("alertname"), labels.get("severity", ""))
    return len(alerts)


def serve(s: Settings, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - http.server's naming
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                record(s, json.loads(body))
            except Exception as e:  # noqa: BLE001 - answer 500 so Alertmanager retries
                log.error("could not record alerts: %s", e)
                self.send_response(500)
            else:
                self.send_response(200)
            self.end_headers()

        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok\n")

        def log_message(self, *args):
            pass

    log.info("alert sink on :%d", port)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
