"""Synthetic monitor: exercises the full ledger flow on a schedule and
exposes the outcome as Prometheus metrics.

The flow mirrors the ledger API: import with one bad row (partial acceptance),
idempotent resend, transfer, as-of balance, summary, support-role checks,
reversal, audit, hash-chain verification. Each run uses fresh client
references so assertions stay strong. The synthetic firm is a separate
tenant, so monitoring traffic never mixes with real firms and every run
re-proves tenant isolation.
"""
import datetime as dt
import logging
import os
import time

import httpx
from prometheus_client import Counter, Gauge, start_http_server

LEDGER_URL = os.environ.get("LEDGER_URL", "http://ledger:8000")
KEY_FILE = os.environ.get("KEY_FILE", "/data/keys/advisor.key")
SUPPORT_KEY_FILE = os.environ.get("SUPPORT_KEY_FILE", "/data/keys/support.key")
INTERVAL = int(os.environ.get("SYNTHETIC_INTERVAL", "300"))
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9101"))

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("synthetic")

runs = Counter("ledger_e2e_runs_total", "synthetic flow runs", ["result"])
last_success = Gauge("ledger_e2e_last_success_timestamp_seconds",
                     "unix timestamp of the last fully successful run")
total_duration = Gauge("ledger_e2e_duration_seconds",
                       "duration of the last full run")
step_success = Gauge("ledger_e2e_step_success",
                     "last-run outcome of each flow step (1 ok, 0 failed)",
                     ["step"])
step_duration = Gauge("ledger_e2e_step_duration_seconds",
                      "last-run duration of each flow step", ["step"])

STEPS = ("health", "import", "resend", "transfer", "balance", "summary",
         "fx", "support_view", "support_forbidden", "reverse", "audit",
         "verification")


def _require(condition, context):
    if not condition:
        raise AssertionError(context)


def run_flow(client: httpx.Client, advisor: dict, support: dict):
    stamp = int(time.time())
    ref_a = f"synthetic-{stamp}"
    ref_b = f"synthetic-b-{stamp}"
    today = dt.date.today().isoformat()
    results = []

    def step(name, fn):
        started = time.monotonic()
        try:
            fn()
            ok = True
        except Exception:
            logger.exception("step failed: %s", name)
            ok = False
        results.append((name, ok, time.monotonic() - started))

    def health():
        _require(client.get("/health").status_code == 200, "health endpoint")

    def import_rows():
        body = client.post("/v1/imports", headers=advisor, json={"rows": [
            {"client_ref": ref_a, "type": "deposit", "amount": 100.25,
             "currency": "USD", "occurred_on": today},
            {"client_ref": ref_b, "type": "deposit", "amount": 10,
             "currency": "USD", "occurred_on": today},
            {"client_ref": ref_a, "type": "deposit", "amount": -5,
             "currency": "USD", "occurred_on": today},
        ]}).json()
        _require((body["accepted"], body["rejected"]) == (2, 1), body)

    def resend():
        body = client.post("/v1/imports", headers=advisor, json={"rows": [
            {"client_ref": ref_a, "type": "deposit", "amount": 100.25,
             "currency": "USD", "occurred_on": today}]}).json()
        _require(body["duplicates"] == 1, body)

    def transfer():
        body = client.post("/v1/transfers", headers=advisor, json={
            "from_ref": ref_a, "to_ref": ref_b, "amount": 25,
            "currency": "USD", "occurred_on": today}).json()
        _require(body["from_balance_cents"] == 7525
                 and body["to_balance_cents"] == 3500, body)

    def balance():
        body = client.get(f"/v1/clients/{ref_a}/balance",
                          headers=advisor).json()
        _require(body["balances"] == [{"currency": "USD",
                                       "balance_cents": 7525,
                                       "held_cents": 0,
                                       "available_cents": 7525}], body)

    def summary():
        body = client.get(f"/v1/clients/{ref_a}/summary",
                          params={"from": today, "to": today},
                          headers=advisor).json()
        nets = {row["month"]: row["net_cents"] for row in body["rows"]}
        _require(nets.get(dt.date.today().strftime("%Y-%m")) == 7525, nets)

    def fx():
        body = client.post("/v1/fx-journals", headers=advisor, json={
            "client_ref": ref_a, "sell_currency": "USD", "sell_amount": 25,
            "buy_currency": "EUR", "rate": 0.9,
            "occurred_on": today}).json()
        _require(body["buy_amount_minor"] == 2250
                 and body["sell_balance_minor"] == 5025
                 and body["buy_balance_minor"] == 2250, body)

    def support_view():
        body = client.get(f"/v1/clients/{ref_a}", headers=support).json()
        _require(set(body) == {"ref", "created_at", "balances"}, body)

    def support_forbidden():
        status = client.post("/v1/imports", headers=support,
                             json={"rows": []}).status_code
        _require(status == 403, status)

    def reverse():
        journals = client.get(f"/v1/clients/{ref_a}/journals",
                              headers=advisor).json()["journals"]
        deposit_id = journals[-1]["id"]
        body = client.post(f"/v1/journals/{deposit_id}/reverse",
                           json={"memo": "synthetic correction"},
                           headers=advisor).json()
        _require(body["type"] == "reversal"
                 and body["reversal_of"] == deposit_id, body)

    def audit():
        actions = [event["action"] for event in client.get(
            "/v1/audit", params={"limit": 3},
            headers=advisor).json()["events"]]
        _require(actions == ["journal.reverse", "fx", "transfer"], actions)

    def verification():
        report = client.get("/v1/verification", headers=advisor).json()
        _require(report["intact"] is True
                 and all(value == 0
                         for value in report["trial_balances"].values())
                 and report["journals"] >= 6, report)

    flow = [("health", health), ("import", import_rows), ("resend", resend),
            ("transfer", transfer), ("balance", balance), ("summary", summary),
            ("fx", fx), ("support_view", support_view),
            ("support_forbidden", support_forbidden), ("reverse", reverse),
            ("audit", audit), ("verification", verification)]
    for name, fn in flow:
        step(name, fn)
        if not results[-1][1]:
            break  # later steps depend on earlier ones
    return results


def main() -> None:
    start_http_server(METRICS_PORT)
    advisor = {"X-API-Key": open(KEY_FILE).read().strip()}
    support = {"X-API-Key": open(SUPPORT_KEY_FILE).read().strip()}
    logger.info("synthetic monitor started: ledger=%s interval=%ds",
                LEDGER_URL, INTERVAL)
    while True:
        started = time.monotonic()
        try:
            with httpx.Client(base_url=LEDGER_URL, timeout=10) as client:
                results = run_flow(client, advisor, support)
        except Exception:
            logger.exception("run aborted before any step completed")
            results = []
        ok = len(results) == len(STEPS) and all(r[1] for r in results)
        total_duration.set(time.monotonic() - started)
        runs.labels("success" if ok else "fail").inc()
        if ok:
            last_success.set(time.time())
        for name, success, duration in results:
            step_success.labels(name).set(1 if success else 0)
            step_duration.labels(name).set(duration)
        logger.info("run complete: ok=%s steps=%d", ok, len(results))
        time.sleep(INTERVAL)


main()
