"""One-shot: ensure the monitoring and simulator firms and their API keys
exist. Writes raw keys to the shared data volume exactly once; the ledger
stores only sha256 hashes, so raw keys cannot be recovered later. If a firm
already exists but its key files are gone, fresh key rows are issued — the
api_key table is not append-only, only entries and audit are.

Two tenants by design: the synthetic monitor and the interactive simulator
run in separate firms so their audit trails never interleave (and every run
re-proves tenant isolation).
"""
import datetime as dt
import hashlib
import os
import secrets
import sqlite3
import sys

DB = os.environ.get("LEDGER_DB", "/data/tenant_ledger.db")
KEYS_DIR = "/data/keys"

FIRMS = {
    "ledger-synthetic": ("Ledger Synthetic Monitoring",
                         {"advisor": "advisor.key", "support": "support.key"}),
    "ledger-simulator": ("Ledger Flow Simulator",
                         {"advisor": "sim-advisor.key", "support": "sim-support.key"}),
}


def main() -> int:
    os.makedirs(KEYS_DIR, exist_ok=True)
    conn = sqlite3.connect(DB)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        for firm, (display_name, key_files) in FIRMS.items():
            first_key = f"{KEYS_DIR}/{next(iter(key_files.values()))}"
            if os.path.exists(first_key):
                print(f"keys already present for {firm}")
                continue
            conn.execute(
                "INSERT OR IGNORE INTO firm (id, name) VALUES (?, ?)",
                (firm, display_name))
            for role, filename in key_files.items():
                raw = f"tlk_{secrets.token_hex(16)}"
                key_hash = hashlib.sha256(raw.encode()).hexdigest()
                conn.execute(
                    "INSERT INTO api_key (id, firm_id, role, key_hash, label, "
                    "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (f"{firm}-{role}-{secrets.token_hex(4)}", firm, role,
                     key_hash, f"{firm}/{role}", now))
                key_path = f"{KEYS_DIR}/{filename}"
                with open(key_path, "w") as handle:
                    handle.write(raw)
                os.chmod(key_path, 0o600)
            print(f"keys provisioned for {firm}")
        conn.commit()
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
