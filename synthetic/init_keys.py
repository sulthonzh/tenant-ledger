"""One-shot: ensure the synthetic monitoring firm and its API keys exist.

Writes the raw keys to the shared data volume exactly once; the ledger stores
only sha256 hashes, so raw keys cannot be recovered later. If the firm
already exists but the key files are gone, new key rows are issued — the
ledger's api_key table is not append-only, only entries and audit are.
"""
import datetime as dt
import hashlib
import os
import secrets
import sqlite3
import sys

DB = os.environ.get("LEDGER_DB", "/data/tenant_ledger.db")
KEYS_DIR = "/data/keys"
FIRM = "ledger-synthetic"


def main() -> int:
    if os.path.exists(f"{KEYS_DIR}/advisor.key"):
        print("synthetic keys already present")
        return 0
    os.makedirs(KEYS_DIR, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    conn = sqlite3.connect(DB)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(
            "INSERT OR IGNORE INTO firm (id, name) VALUES (?, ?)",
            (FIRM, "Ledger Synthetic Monitoring"))
        for role in ("advisor", "support"):
            raw = f"tlk_{secrets.token_hex(16)}"
            key_hash = hashlib.sha256(raw.encode()).hexdigest()
            conn.execute(
                "INSERT INTO api_key (id, firm_id, role, key_hash, label, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (f"{FIRM}-{role}-{secrets.token_hex(4)}", FIRM, role,
                 key_hash, f"{FIRM}/{role}", now))
            key_path = f"{KEYS_DIR}/{role}.key"
            with open(key_path, "w") as handle:
                handle.write(raw)
            os.chmod(key_path, 0o600)
        conn.commit()
    finally:
        conn.close()
    print("synthetic keys provisioned")
    return 0


if __name__ == "__main__":
    sys.exit(main())
