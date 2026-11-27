"""E2E flow simulator for the v2 ledger: runs the full flow on demand and
streams a step-by-step trace to the browser via Server-Sent Events. Each
event carries a stable step id that the frontend maps to SVG choreography.

The API keys stay server-side (read from the shared volume); the page never
sees them. Each step is a real HTTP call against the live ledger — the
inter-step pacing delay is presentation only; per-step durations shown are
the real ones.
"""
import datetime as dt
import json
import os
import threading
import time

import httpx
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

LEDGER_URL = os.environ.get("LEDGER_URL", "http://ledger:8000")
KEY_FILE = os.environ.get("KEY_FILE", "/data/keys/sim-advisor.key")
SUPPORT_KEY_FILE = os.environ.get("SUPPORT_KEY_FILE",
                                  "/data/keys/sim-support.key")
PACE = float(os.environ.get("PACE", "0.7"))

app = FastAPI(title="Tenant Ledger v2 E2E Simulator", version="1.2.0")

# One flow at a time, with auto-expiry: if a previous run's generator
# got stuck (client disconnected during a sleep, thread never cleaned
# up), the lock auto-releases after a timeout so the system never
# deadlocks.
_run_lock = threading.Lock()
_run_started_at = 0.0
_RUN_TIMEOUT = 30.0  # seconds; a 14-step flow at 0.7s pace takes ~10s


def _acquire_run_lock() -> bool:
    global _run_started_at
    if _run_lock.locked() and (time.time() - _run_started_at) > _RUN_TIMEOUT:
        try:
            _run_lock.release()
            logger.warning("stale run lock auto-released after %.1fs",
                           time.time() - _run_started_at)
        except RuntimeError:
            pass
    if not _run_lock.acquire(blocking=False):
        return False
    _run_started_at = time.time()
    return True


def _load_keys() -> tuple[dict, dict]:
    with open(KEY_FILE) as handle:
        advisor = {"X-API-Key": handle.read().strip()}
    with open(SUPPORT_KEY_FILE) as handle:
        support = {"X-API-Key": handle.read().strip()}
    return advisor, support


def _json(response):
    try:
        return response.json()
    except ValueError:
        return {"raw": response.text[:200]}


def _flow(advisor: dict, support: dict):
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

    def reverse_call(advisor):
        def run(client):
            journals = client.get(f"/v1/clients/{ref_a}/journals",
                                  headers=advisor).json()["journals"]
            deposit_id = journals[-1]["id"]
            response = client.post(f"/v1/journals/{deposit_id}/reverse",
                                   headers=advisor,
                                   json={"memo": "simulator correction"})
            return response.status_code, _json(response)
        return run

    def hold_call(advisor):
        def run(client):
            response = client.post("/v1/holds", headers=advisor, json={
                "client_ref": ref_a, "amount": 5, "currency": "USD",
                "memo": "simulator reservation"})
            return response.status_code, _json(response)
        return run

    def capture_call(advisor):
        def run(client):
            holds = client.get("/v1/holds", headers=advisor, params={
                "client_ref": ref_a, "status": "active"}).json()["holds"]
            response = client.post(f"/v1/holds/{holds[0]['id']}/capture",
                                   headers=advisor, json={})
            return response.status_code, _json(response)
        return run

    steps = [
        ("health", "health check",
         {"method": "GET", "path": "/health"},
         call("GET", "/health"),
         lambda s, p: s == 200),
        ("import", "import — 2 good rows, 1 bad row",
         {"method": "POST", "path": "/v1/imports", "body": {"rows": import_rows}},
         call("POST", "/v1/imports", advisor, {"rows": import_rows}),
         lambda s, p: s == 200 and (p["accepted"], p["rejected"]) == (2, 1)),
        ("resend", "resend — idempotent duplicate",
         {"method": "POST", "path": "/v1/imports",
          "body": {"rows": [import_rows[0]]}},
         call("POST", "/v1/imports", advisor, {"rows": [import_rows[0]]}),
         lambda s, p: s == 200 and p["duplicates"] == 1),
        ("transfer", "transfer — two legs, one journal",
         {"method": "POST", "path": "/v1/transfers",
          "body": {"from_ref": ref_a, "to_ref": ref_b, "amount": 25,
                   "currency": "USD", "occurred_on": today}},
         call("POST", "/v1/transfers", advisor, {
             "from_ref": ref_a, "to_ref": ref_b, "amount": 25,
             "currency": "USD", "occurred_on": today}),
         lambda s, p: s == 200 and p["from_balance_cents"] == 7525),
        ("hold", "hold — reserve 5.00 USD",
         {"method": "POST", "path": "/v1/holds",
          "body": {"client_ref": ref_a, "amount": 5, "currency": "USD"}},
         hold_call(advisor),
         lambda s, p: s == 200 and p["status"] == "active"),
        ("capture", "capture — book the reserved withdrawal",
         {"method": "POST", "path": "/v1/holds/<id>/capture"},
         capture_call(advisor),
         lambda s, p: s == 200 and p["status"] == "captured"
         and p["journal_id"]),
        ("balance", "balance — as of today",
         {"method": "GET", "path": f"/v1/clients/{ref_a}/balance"},
         call("GET", f"/v1/clients/{ref_a}/balance", advisor),
         lambda s, p: s == 200 and p["balances"] == [
             {"currency": "USD", "balance_cents": 7025, "held_cents": 0,
              "available_cents": 7025}]),
        ("summary", "summary — monthly buckets",
         {"method": "GET",
          "path": f"/v1/clients/{ref_a}/summary?from={today}&to={today}"},
         call("GET", f"/v1/clients/{ref_a}/summary", advisor,
              {"from": today, "to": today}),
         lambda s, p: s == 200 and any(
             row["net_cents"] == 7025 for row in p["rows"])),
        ("fx", "fx — sell 25 USD, buy EUR @0.9",
         {"method": "POST", "path": "/v1/fx-journals",
          "body": {"client_ref": ref_a, "sell_currency": "USD",
                   "sell_amount": 25, "buy_currency": "EUR", "rate": 0.9,
                   "occurred_on": today}},
         call("POST", "/v1/fx-journals", advisor, {
             "client_ref": ref_a, "sell_currency": "USD", "sell_amount": 25,
             "buy_currency": "EUR", "rate": 0.9, "occurred_on": today}),
         lambda s, p: s == 200 and p["buy_amount_minor"] == 2250
         and p["sell_balance_minor"] == 4525
         and p["buy_balance_minor"] == 2250),
        ("support_view", "support — minimal client view",
         {"method": "GET", "path": f"/v1/clients/{ref_a}"},
         call("GET", f"/v1/clients/{ref_a}", support),
         lambda s, p: s == 200 and set(p) == {"ref", "created_at",
                                              "balances"}),
        ("support_forbidden", "support — write forbidden (403)",
         {"method": "POST", "path": "/v1/imports", "body": {"rows": []}},
         call("POST", "/v1/imports", support, {"rows": []}),
         lambda s, p: s == 403),
        ("reverse", "reverse — compensating journal",
         {"method": "POST", "path": "/v1/journals/<deposit>/reverse"},
         reverse_call(advisor),
         lambda s, p: s == 200 and p["type"] == "reversal"),
        ("audit", "audit — firm-scoped trail",
         {"method": "GET", "path": "/v1/audit?limit=3"},
         call("GET", "/v1/audit?limit=3", advisor),
         lambda s, p: s == 200 and [e["action"] for e in p["events"]] == [
             "journal.reverse", "fx", "hold.capture"]),
        ("verification", "verification — hash chain + trial balance",
         {"method": "GET", "path": "/v1/verification"},
         call("GET", "/v1/verification", advisor),
         lambda s, p: s == 200 and p["intact"] is True
         and all(v == 0 for v in p["trial_balances"].values())),
    ]
    return steps, ref_a


def _event(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@app.get("/")
def index():
    return FileResponse("static/index.html")


@app.get("/api/run")
def run_stream():
    if not _acquire_run_lock():
        return JSONResponse(status_code=409, content={"error": {
            "code": "BUSY",
            "message": "a run is already in progress"}})
    advisor, support = _load_keys()

    def events():
        try:
            steps, ref_a = _flow(advisor, support)
            started = time.monotonic()
            ok_count = 0
            failed_at = None
            with httpx.Client(base_url=LEDGER_URL, timeout=10) as client:
                for step_id, name, request_view, runner, checker in steps:
                    yield _event({"type": "step-start", "id": step_id,
                                  "name": name, "request": request_view})
                    step_started = time.monotonic()
                    try:
                        status, payload = runner(client)
                        ok = checker(status, payload)
                    except Exception as exc:  # simulator never dies mid-stream
                        ok, status, payload = False, 0, {"error": str(exc)}
                    duration_ms = round(
                        (time.monotonic() - step_started) * 1000, 1)
                    if ok:
                        ok_count += 1
                    else:
                        failed_at = failed_at or name
                    yield _event({"type": "step-done", "id": step_id,
                                  "name": name, "ok": ok, "status": status,
                                  "duration_ms": duration_ms,
                                  "response": payload})
                    time.sleep(PACE)
                final_balances = []
                try:
                    final_balances = client.get(
                        f"/v1/clients/{ref_a}/balance",
                        headers=advisor).json().get("balances", [])
                except Exception:
                    pass
            total_ms = round((time.monotonic() - started) * 1000, 1)
            yield _event({"type": "done", "ok": failed_at is None,
                          "ok_count": ok_count, "total": len(steps),
                          "total_ms": total_ms, "failed_at": failed_at,
                          "client_ref": ref_a,
                          "final_balances": final_balances})
        finally:
            _run_lock.release()

    return StreamingResponse(events(), media_type="text/event-stream")
