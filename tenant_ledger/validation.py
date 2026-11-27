import datetime as dt
import hashlib
import re
from decimal import Decimal, InvalidOperation

from . import config

REF_MAX = 64
MEMO_MAX = 256
EXTERNAL_ID_MAX = 64
IDEMPOTENCY_KEY_MAX = 128

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class NormalizedRow:
    """A validated movement row, ready to become a journal."""

    def __init__(self, *, client_ref: str, type: str, amount: int,
                 currency: str, occurred_on: str, external_id: str | None,
                 memo: str | None, idempotency_key: str | None,
                 dedupe_hash: str) -> None:
        self.client_ref = client_ref
        self.type = type
        self.amount = amount
        self.currency = currency
        self.occurred_on = occurred_on
        self.external_id = external_id
        self.memo = memo
        self.idempotency_key = idempotency_key
        self.dedupe_hash = dedupe_hash


def parse_amount(value) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        dec = Decimal(str(value))
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec <= 0:
        return None
    return dec


def amount_minor(dec: Decimal, currency: str) -> int | None:
    exponent = config.CURRENCIES[currency]
    if -dec.as_tuple().exponent > exponent:
        return None
    return int(dec.scaleb(exponent))


def normalize_currency(value) -> str | None:
    if not isinstance(value, str):
        return None
    code = value.strip().upper()
    return code if code in config.CURRENCIES else None


def parse_occurred_on(value) -> dt.date | None:
    if not isinstance(value, str) or not _DATE_RE.match(value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def parse_rate(value):
    """An FX rate: positive finite Decimal with at most 8 decimal places,
    returned as its exact string form (rates are stored as text)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str,
                                                         Decimal)):
        return None
    try:
        dec = Decimal(str(value))
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec <= 0:
        return None
    if -dec.as_tuple().exponent > 8:
        return None
    return format(dec.normalize(), "f")


def dedupe_hash(firm_id: str, idempotency_key: str | None, client_ref: str,
                jtype: str, amount: int, currency: str, occurred_on: str,
                external_id: str | None) -> str:
    if idempotency_key:
        basis = f"ik:{firm_id}:{idempotency_key}"
    else:
        basis = (f"{firm_id}|{client_ref}|{jtype}|{amount}|{currency}"
                 f"|{occurred_on}|{external_id or ''}")
    return hashlib.sha256(basis.encode()).hexdigest()


def _optional_text(value, field: str, max_len: int, reject) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > max_len:
        reject("E_BAD_FIELD", f"{field} must be a string of at most "
                              f"{max_len} characters")
        return None
    value = value.strip()
    return value or None


def validate_row(firm_id: str, raw) -> tuple[NormalizedRow | None, list[dict], list[str]]:
    """Validate one raw movement row; returns (row, reasons, flags)."""
    reasons: list[dict] = []
    flags: list[str] = []

    if not isinstance(raw, dict):
        return None, [{"code": "E_ROW_NOT_OBJECT",
                       "message": "row must be a JSON object"}], []

    def reject(code: str, message: str) -> None:
        reasons.append({"code": code, "message": message})

    client_ref = raw.get("client_ref")
    if not isinstance(client_ref, str) or not client_ref.strip():
        reject("E_MISSING_FIELD", "client_ref is required")
        client_ref = None
    elif len(client_ref.strip()) > REF_MAX:
        reject("E_BAD_FIELD", f"client_ref must be at most {REF_MAX} characters")
        client_ref = None
    else:
        client_ref = client_ref.strip()

    jtype = raw.get("type")
    if jtype not in config.MOVEMENT_TYPES:
        reject("E_BAD_TYPE", "type must be one of: " + ", ".join(config.MOVEMENT_TYPES))
        jtype = None

    currency = normalize_currency(raw.get("currency"))
    if currency is None:
        if raw.get("currency") is None:
            reject("E_MISSING_FIELD", "currency is required")
        else:
            reject("E_UNKNOWN_CURRENCY", "currency is not supported")

    amount_dec = parse_amount(raw.get("amount"))
    amount = None
    if amount_dec is None:
        reject("E_BAD_AMOUNT", "amount must be a positive number")
    elif currency is not None:
        amount = amount_minor(amount_dec, currency)
        if amount is None:
            reject("E_BAD_PRECISION", f"amount exceeds the precision of {currency}")

    occurred = parse_occurred_on(raw.get("occurred_on"))
    if occurred is None:
        if raw.get("occurred_on") is None:
            reject("E_MISSING_FIELD", "occurred_on is required")
        else:
            reject("E_BAD_DATE", "occurred_on must be a YYYY-MM-DD date")
    elif occurred > dt.date.today():
        reject("E_FUTURE_DATE", "occurred_on must not be in the future")

    external_id = _optional_text(raw.get("external_id"), "external_id",
                                 EXTERNAL_ID_MAX, reject)
    memo = _optional_text(raw.get("memo"), "memo", MEMO_MAX, reject)
    idempotency_key = _optional_text(raw.get("idempotency_key"),
                                     "idempotency_key", IDEMPOTENCY_KEY_MAX, reject)

    if reasons:
        return None, reasons, flags

    if amount >= config.LARGE_AMOUNT_MINOR:
        flags.append("large_amount")

    occurred_on = occurred.isoformat()
    return NormalizedRow(
        client_ref=client_ref, type=jtype, amount=amount, currency=currency,
        occurred_on=occurred_on, external_id=external_id, memo=memo,
        idempotency_key=idempotency_key,
        dedupe_hash=dedupe_hash(firm_id, idempotency_key, client_ref, jtype,
                                amount, currency, occurred_on, external_id),
    ), reasons, flags
