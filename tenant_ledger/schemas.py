from typing import Any

from pydantic import BaseModel


class Reason(BaseModel):
    code: str
    message: str


class LegOut(BaseModel):
    account: str
    direction: str
    amount: int


class JournalOut(BaseModel):
    id: int
    type: str
    client_ref: str | None = None
    currency: str
    occurred_on: str
    memo: str | None = None
    external_id: str | None = None
    idempotency_key: str | None = None
    source: str
    status: str = "posted"
    expected_legs: int
    entry_hash: str
    prev_hash: str
    reversal_of: int | None = None
    hold_id: int | None = None
    fx_pair: str | None = None
    fx_rate: str | None = None
    posted_at: str | None = None
    created_at: str
    created_by: str
    legs: list[LegOut]


class JournalPage(BaseModel):
    journals: list[JournalOut]
    next_before_id: int | None = None


class BalanceItem(BaseModel):
    currency: str
    balance_cents: int
    held_cents: int
    available_cents: int


class BalanceResponse(BaseModel):
    client_ref: str
    as_of: str
    balances: list[BalanceItem]


class ClientSummary(BaseModel):
    ref: str
    created_at: str
    balance_cents: int
    available_cents: int
    journal_count: int


class ClientPage(BaseModel):
    clients: list[ClientSummary]
    next_before_id: int | None = None


class ClientDetail(BaseModel):
    ref: str
    created_at: str
    balances: list[BalanceItem]
    journal_count: int | None = None


class ImportRequest(BaseModel):
    rows: list[Any]


class RowResult(BaseModel):
    index: int
    status: str
    journal_id: int | None = None
    reasons: list[Reason] | None = None
    flags: list[str] | None = None


class ImportResponse(BaseModel):
    accepted: int
    duplicates: int
    rejected: int
    results: list[RowResult]


class MovementRequest(BaseModel):
    client_ref: str
    type: str
    amount: Any
    currency: str
    occurred_on: str
    memo: str | None = None
    external_id: str | None = None
    idempotency_key: str | None = None


class TransferRequest(BaseModel):
    from_ref: str
    to_ref: str
    amount: Any
    currency: str
    occurred_on: str
    memo: str | None = None
    idempotency_key: str | None = None


class TransferResponse(BaseModel):
    journal_id: int
    entry_hash: str
    from_balance_cents: int
    to_balance_cents: int


class FxRequest(BaseModel):
    client_ref: str
    sell_currency: str
    sell_amount: Any
    buy_currency: str
    rate: Any
    occurred_on: str
    memo: str | None = None


class FxResponse(BaseModel):
    fx_pair: str
    rate: str
    sell_journal_id: int
    buy_journal_id: int
    sell_currency: str
    buy_currency: str
    sell_amount_minor: int
    buy_amount_minor: int
    sell_balance_minor: int
    buy_balance_minor: int


class HoldRequest(BaseModel):
    client_ref: str
    amount: Any
    currency: str
    memo: str | None = None


class HoldOut(BaseModel):
    id: int
    client_ref: str
    currency: str
    amount: int
    status: str
    memo: str | None = None
    created_at: str
    created_by: str
    captured_at: str | None = None
    journal_id: int | None = None


class HoldPage(BaseModel):
    holds: list[HoldOut]
    next_before_id: int | None = None


class AccountOut(BaseModel):
    code: str
    kind: str
    ref: str | None = None
    currency: str
    created_at: str
    balance_cents: int


class VerificationReport(BaseModel):
    intact: bool
    journals: int
    chain_head: str
    trial_balance_minor: int
    trial_balances: dict[str, int]
    failures: list[dict]


class SummaryRow(BaseModel):
    month: str
    currency: str
    inflow_cents: int
    outflow_cents: int
    fee_cents: int
    net_cents: int


class SummaryResponse(BaseModel):
    client_ref: str
    rows: list[SummaryRow]


class AuditOut(BaseModel):
    id: int
    at: str
    actor: str
    action: str
    entity_type: str
    entity_id: str | None = None
    detail: dict


class AuditPage(BaseModel):
    events: list[AuditOut]
    next_before_id: int | None = None


# --- reconciliation ---

class StatementLineIn(BaseModel):
    client_ref: str
    type: str
    amount: Any
    currency: str
    occurred_on: str
    external_id: str | None = None


class StatementImportRequest(BaseModel):
    source_label: str
    lines: list[StatementLineIn]


class StatementOut(BaseModel):
    id: int
    source_label: str
    imported_at: str
    imported_by: str
    line_count: int


class ReconciliationRunOut(BaseModel):
    id: int
    statement_id: int
    ran_at: str
    ran_by: str
    matched_count: int
    unmatched_internal_count: int
    unmatched_external_count: int
    variance_minor: int
    results: dict


# --- client statements ---

class StatementGenerateRequest(BaseModel):
    from_date: str
    to_date: str


class JournalEntryOut(BaseModel):
    journal_id: int
    type: str
    source: str
    currency: str
    occurred_on: str
    memo: str | None = None
    external_id: str | None = None
    amount_minor: int
    direction: str
    signed_amount: int
    running_balance: int
    entry_hash: str


class ClientStatementOut(BaseModel):
    id: int
    client_ref: str
    from_date: str
    to_date: str
    opening_balance: list[dict]
    closing_balance: list[dict]
    journals: list[JournalEntryOut]
    chain_head_at_generation: str
    statement_hash: str
    generated_at: str
    generated_by: str


class ClientStatementSummary(BaseModel):
    id: int
    from_date: str
    to_date: str
    statement_hash: str
    generated_at: str
    generated_by: str
    journal_count: int


# --- pending/posted lifecycle ---

class JournalPostRequest(BaseModel):
    status: str | None = None
