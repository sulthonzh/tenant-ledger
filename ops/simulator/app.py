"""E2E flow simulator: runs the full ledger flow on demand and streams a
step-by-step trace to the browser via Server-Sent Events.

The API keys stay server-side (read from the shared volume); the page never
sees them. Each step is a real HTTP call against the live ledger — the
inter-step pacing delay is presentation only; the per-step durations shown
are the real ones.
"""
import datetime as dt
import json
import os
import time

import httpx
from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse

LEDGER_URL = os.environ.get("LEDGER_URL", "http://ledger:8000")
KEY_FILE = os.environ.get("KEY_FILE", "/data/keys/advisor.key")
SUPPORT_KEY_FILE = os.environ.get("SUPPORT_KEY_FILE", "/data/keys/support.key")
PACE = float(os.environ.get("PACE", "0.35"))

app = FastAPI(title="Tenant Ledger E2E Simulator", version="1.0.0")


def _load_keys() -> tuple[dict, dict]:
    with open(KEY_FILE) as handle:
        advisor = {"X-API-Key": handle.read().strip()}
    with open(SUPPORT_KEY_FILE) as handle:
        support = {"X-API-Key": handle.read().strip()}
    return advisor, support


def _flow(advisor: dict, support: dict):
    """Build the step list: (name, request-view, callable).

    Each callable gets the httpx client and returns (ok, status, response).
    """
    stamp = int(time.time())
    ref_a = f"sim-{stamp}"
    ref_b = f"sim-b-{stamp}"
    today = dt.date.today().isoformat()
    import_rows = [
        {"client_ref": ref_a, "type": "deposit", "amount": 100.25,
         "currency": "USD", "occurred_on": today},
        {"client_ref": ref_b, "type": "deposit", "amount": 10,
         "currency": "USD", "occurred_on": today},
        {"client_ref": ref_a, "type": "deposit", "amount": -5,
         "currency": "USD", "occurred_on": today},
    ]

    def call(method, path, headers=None, body=None):
        def run(client):
            response = client.request(method, path, headers=headers, json=body)
            return response.status_code, _json(response)
        return run

    steps = [
        ("health",
         {"method": "GET", "path": "/health"},
         call("GET", "/health"),
         lambda s, p: s == 200),
        ("import — 2 good rows, 1 bad row",
         {"method": "POST", "path": "/v1/imports", "body": {"rows": import_rows}},
         call("POST", "/v1/imports", advisor, {"rows": import_rows}),
         lambda s, p: s == 200 and (p["accepted"], p["rejected"]) == (2, 1)),
        ("resend — idempotent duplicate",
         {"method": "POST", "path": "/v1/imports",
          "body": {"rows": [import_rows[0]]}},
         call("POST", "/v1/imports", advisor, {"rows": [import_rows[0]]}),
         lambda s, p: s == 200 and p["duplicates"] == 1),
        ("transfer — two legs, atomic",
         {"method": "POST", "path": "/v1/transfers",
          "body": {"from_ref": ref_a, "to_ref": ref_b, "amount": 25,
                   "currency": "USD", "occurred_on": today}},
         call("POST", "/v1/transfers", advisor, {
             "from_ref": ref_a, "to_ref": ref_b, "amount": 25,
             "currency": "USD", "occurred_on": today}),
         lambda s, p: s == 200 and p["status"] == "created"),
        ("balance — as of today",
         {"method": "GET", "path": f"/v1/clients/{ref_a}/balance"},
         call("GET", f"/v1/clients/{ref_a}/balance", advisor),
         lambda s, p: s == 200 and p["balances"] == [
             {"currency": "USD", "amount_cents": 7525}]),
        ("summary — monthly buckets",
         {"method": "GET",
          "path": f"/v1/clients/{ref_a}/summary?from={today}&to={today}"},
         _summary_call(advisor, ref_a, today),
         lambda s, p: s == 200 and any(
             row["net_cents"] == 7525 for row in p["rows"])),
        ("support — minimal client view",
         {"method": "GET", "path": f"/v1/clients/{ref_a}"},
         call("GET", f"/v1/clients/{ref_a}", support),
         lambda s, p: s == 200 and set(p) == {"ref", "created_at", "balances"}),
        ("support — write forbidden (403)",
         {"method": "POST", "path": "/v1/imports", "body": {"rows": []}},
         call("POST", "/v1/imports", support, {"rows": []}),
         lambda s, p: s == 403),
        ("reverse — compensating entry",
         {"method": "POST", "path": f"/v1/entries/<deposit id>/reverse"},
         _reverse_call(advisor, ref_a),
         lambda s, p: s == 200 and p["amount_cents"] == -10025),
        ("audit — firm-scoped trail",
         {"method": "GET", "path": "/v1/audit?limit=3"},
         call("GET", "/v1/audit?limit=3", advisor),
         lambda s, p: s == 200 and [e["action"] for e in p["events"]] == [
             "entry.reverse", "transfer", "import"]),
        ("export — CSV history",
         {"method": "GET", "path": f"/v1/clients/{ref_a}/export"},
         _export_call(advisor, ref_a),
         lambda s, p: s == 200 and p["lines"] == 4),
    ]
    return steps, ref_a


def _summary_call(advisor, ref_a, today):
    def run(client):
        response = client.get(f"/v1/clients/{ref_a}/summary",
                              headers=advisor,
                              params={"from": today, "to": today})
        return response.status_code, _json(response)
    return run


def _reverse_call(advisor, ref_a):
    def run(client):
        entries = client.get(f"/v1/clients/{ref_a}/entries",
                             headers=advisor).json()["entries"]
        deposit_id = entries[-1]["id"]
        response = client.post(f"/v1/entries/{deposit_id}/reverse",
                               headers=advisor,
                               json={"memo": "simulator correction"})
        return response.status_code, _json(response)
    return run


def _export_call(advisor, ref_a):
    def run(client):
        response = client.get(f"/v1/clients/{ref_a}/export", headers=advisor)
        lines = response.text.strip().splitlines()
        return response.status_code, {"content_type": response.headers.get(
            "content-type", ""), "lines": len(lines),
            "preview": lines[:2]}
    return run


def _json(response):
    try:
        return response.json()
    except ValueError:
        return {"raw": response.text[:200]}


@app.get("/")
def index():
    return FileResponse("static/index.html")


@app.get("/api/run")
def run_stream():
    advisor, support = _load_keys()

    def events():
        steps, ref_a = _flow(advisor, support)
        started = time.monotonic()
        ok_count = 0
        failed_at = None
        with httpx.Client(base_url=LEDGER_URL, timeout=10) as client:
            for name, request_view, runner, checker in steps:
                yield _event({"type": "step-start", "name": name,
                              "request": request_view})
                step_started = time.monotonic()
                try:
                    status, payload = runner(client)
                    ok = checker(status, payload)
                except Exception as exc:  # a simulator must never die mid-stream
                    ok, status, payload = False, 0, {"error": str(exc)}
                duration_ms = round((time.monotonic() - step_started) * 1000, 1)
                if ok:
                    ok_count += 1
                else:
                    failed_at = failed_at or name
                yield _event({"type": "step-done", "name": name, "ok": ok,
                              "status": status, "duration_ms": duration_ms,
                              "response": payload})
                time.sleep(PACE)
        total_ms = round((time.monotonic() - started) * 1000, 1)
        yield _event({"type": "done", "ok": failed_at is None,
                      "ok_count": ok_count, "total": len(steps),
                      "total_ms": total_ms, "failed_at": failed_at,
                      "client_ref": ref_a})

    return StreamingResponse(events(), media_type="text/event-stream")


def _event(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"
