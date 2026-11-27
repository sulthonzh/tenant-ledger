import os

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./tenant_ledger.db")
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")

# ISO 4217 subset with minor-unit exponents.
CURRENCIES = {
    "USD": 2, "EUR": 2, "GBP": 2, "CHF": 2, "SGD": 2,
    "AUD": 2, "CAD": 2, "HKD": 2, "CNY": 2, "JPY": 0,
}

LARGE_AMOUNT_MINOR = 10**12
MAX_IMPORT_ROWS = 1000
MAX_PAGE_LIMIT = 200
DEFAULT_PAGE_LIMIT = 100
# Journal types accepted from import/manual rows (transfers are their own
# endpoint; reversals are created only by the reverse endpoint).
MOVEMENT_TYPES = ("deposit", "withdrawal", "fee")
GENESIS_HASH = "0" * 64

CUSTODY_CODE = "custody:default"
FEES_CODE = "income:fees"


def clamp_limit(limit: int) -> int:
    return max(1, min(limit, MAX_PAGE_LIMIT))
