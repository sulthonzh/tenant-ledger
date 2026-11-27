import datetime as dt

from sqlalchemy import (CheckConstraint, ForeignKey, Index, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


class Firm(Base):
    __tablename__ = "firm"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)


class ApiKey(Base):
    __tablename__ = "api_key"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firm.id"), nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    key_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False, default=_now)


class Account(Base):
    """Chart-of-accounts entry: client liability accounts, the custody asset
    account, fee income, and the firm's FX equity position — one row per
    (firm, code, currency), so every currency has its own books."""
    __tablename__ = "account"
    __table_args__ = (UniqueConstraint("firm_id", "code", "currency",
                                       name="uq_account_code"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firm.id"), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False,
                                      comment="client | custody | income | equity")
    ref: Mapped[str | None] = mapped_column(Text)
    currency: Mapped[str] = mapped_column(Text, nullable=False)
    code: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False, default=_now)


class Journal(Base):
    """A balanced money movement: 2+ postings that sum to zero, sealed with
    a content hash chained to the firm's previous journal. Journals start
    as pending (mutable, no effect on posted balance) and are sealed to
    posted (immutable, affects balance) or cancelled."""
    __tablename__ = "journal"
    __table_args__ = (
        UniqueConstraint("firm_id", "dedupe_hash", name="uq_journal_dedupe"),
        CheckConstraint(
            "type IN ('deposit','withdrawal','fee','transfer',"
            "'fx_sell','fx_buy','reversal')",
            name="ck_journal_type"),
        CheckConstraint(
            "source IN ('import','api','transfer','reversal','hold','fx')",
            name="ck_journal_source"),
        CheckConstraint("expected_legs >= 2", name="ck_journal_legs"),
        CheckConstraint(
            "status IN ('pending','posted','cancelled')",
            name="ck_journal_status"),
        Index("ix_journal_firm_id", "firm_id", "id"),
        Index("ix_journal_reversal_of", "reversal_of"),
        Index("ix_journal_hold", "hold_id"),
        Index("ix_journal_fx_pair", "fx_pair"),
        Index("ix_journal_status", "firm_id", "status"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firm.id"), nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    client_ref: Mapped[str | None] = mapped_column(Text)
    currency: Mapped[str] = mapped_column(Text, nullable=False)
    occurred_on: Mapped[str] = mapped_column(Text, nullable=False)
    memo: Mapped[str | None] = mapped_column(Text)
    external_id: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False,
                                        default="posted")
    dedupe_hash: Mapped[str] = mapped_column(Text, nullable=False)
    expected_legs: Mapped[int] = mapped_column(nullable=False)
    prev_hash: Mapped[str] = mapped_column(Text, nullable=False)
    entry_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    reversal_of: Mapped[int | None] = mapped_column(ForeignKey("journal.id"))
    hold_id: Mapped[int | None] = mapped_column(ForeignKey("hold.id"))
    fx_pair: Mapped[str | None] = mapped_column(Text)
    fx_rate: Mapped[str | None] = mapped_column(Text)
    posted_at: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, nullable=False, default=_now)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)


class Posting(Base):
    """One leg of a journal: a directed amount on an account. Positive
    amounts only; the direction carries the sign."""
    __tablename__ = "posting"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_posting_amount"),
        CheckConstraint("direction IN ('debit','credit')",
                        name="ck_posting_direction"),
        UniqueConstraint("journal_id", "account_id", name="uq_posting_leg"),
        Index("ix_posting_account", "account_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    journal_id: Mapped[int] = mapped_column(ForeignKey("journal.id"),
                                            nullable=False)
    account_id: Mapped[int] = mapped_column(ForeignKey("account.id"),
                                            nullable=False)
    direction: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[int] = mapped_column(nullable=False)


class Hold(Base):
    """A reservation of client funds: operational state, not ledger data.
    Nothing journals until capture (a withdrawal journal linked via
    hold_id) or cancel."""
    __tablename__ = "hold"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_hold_amount"),
        CheckConstraint("status IN ('active','captured','cancelled')",
                        name="ck_hold_status"),
        Index("ix_hold_firm_client", "firm_id", "client_ref"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firm.id"), nullable=False)
    client_ref: Mapped[str] = mapped_column(Text, nullable=False)
    currency: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[int] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False,
                                        default="active")
    memo: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, nullable=False, default=_now)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    captured_at: Mapped[str | None] = mapped_column(Text)
    journal_id: Mapped[int | None] = mapped_column(ForeignKey("journal.id"))


class AuditEvent(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_firm_id", "firm_id", "id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firm.id"), nullable=False)
    at: Mapped[str] = mapped_column(Text, nullable=False, default=_now)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    entity_type: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[str] = mapped_column(Text, nullable=False)


class Statement(Base):
    """An imported custodian statement: the external record of what the
    custodian says happened. Lines are matched against internal journals
    during reconciliation."""
    __tablename__ = "statement"
    __table_args__ = (
        Index("ix_statement_firm_id", "firm_id", "id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firm.id"), nullable=False)
    source_label: Mapped[str] = mapped_column(Text, nullable=False,
                                              comment="e.g. custodian name")
    imported_at: Mapped[str] = mapped_column(Text, nullable=False,
                                             default=_now)
    imported_by: Mapped[str] = mapped_column(Text, nullable=False)
    line_count: Mapped[int] = mapped_column(nullable=False, default=0)


class StatementLine(Base):
    """One line from a custodian statement, to be matched against an
    internal journal."""
    __tablename__ = "statement_line"
    __table_args__ = (
        Index("ix_line_statement", "statement_id"),
        Index("ix_line_external_id", "firm_id", "external_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    statement_id: Mapped[int] = mapped_column(ForeignKey("statement.id"),
                                              nullable=False)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firm.id"),
                                        nullable=False)
    external_id: Mapped[str | None] = mapped_column(Text)
    client_ref: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False,
                                      comment="deposit|withdrawal|fee|transfer")
    amount: Mapped[int] = mapped_column(nullable=False,
                                        comment="positive minor units")
    currency: Mapped[str] = mapped_column(Text, nullable=False)
    occurred_on: Mapped[str] = mapped_column(Text, nullable=False)
    matched_journal_id: Mapped[int | None] = mapped_column(
        ForeignKey("journal.id"))


class ReconciliationRun(Base):
    """An immutable record of one reconciliation run: what was matched,
    what broke, and the variance. Regulators expect these retained."""
    __tablename__ = "reconciliation_run"
    __table_args__ = (
        Index("ix_recon_firm_id", "firm_id", "id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firm.id"),
                                        nullable=False)
    statement_id: Mapped[int] = mapped_column(ForeignKey("statement.id"),
                                              nullable=False)
    ran_at: Mapped[str] = mapped_column(Text, nullable=False, default=_now)
    ran_by: Mapped[str] = mapped_column(Text, nullable=False)
    matched_count: Mapped[int] = mapped_column(nullable=False, default=0)
    unmatched_internal_count: Mapped[int] = mapped_column(nullable=False,
                                                          default=0)
    unmatched_external_count: Mapped[int] = mapped_column(nullable=False,
                                                          default=0)
    variance_minor: Mapped[int] = mapped_column(nullable=False, default=0)
    results: Mapped[str] = mapped_column(Text, nullable=False,
                                         comment="JSON: per-line match results")


class ClientStatement(Base):
    """A generated period statement for a client: opening balance, every
    posted journal with running balance, closing balance — sealed with a
    content hash that includes the ledger's chain head at generation time."""
    __tablename__ = "client_statement"
    __table_args__ = (
        Index("ix_client_stmt_firm", "firm_id", "client_ref"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    firm_id: Mapped[str] = mapped_column(ForeignKey("firm.id"),
                                         nullable=False)
    client_ref: Mapped[str] = mapped_column(Text, nullable=False)
    from_date: Mapped[str] = mapped_column(Text, nullable=False)
    to_date: Mapped[str] = mapped_column(Text, nullable=False)
    opening_balance: Mapped[str] = mapped_column(Text, nullable=False,
                                                 comment="JSON per currency")
    closing_balance: Mapped[str] = mapped_column(Text, nullable=False,
                                                 comment="JSON per currency")
    journals_json: Mapped[str] = mapped_column(Text, nullable=False,
                                               comment="JSON: journal summaries with running balance")
    chain_head_at_generation: Mapped[str] = mapped_column(Text,
                                                          nullable=False)
    statement_hash: Mapped[str] = mapped_column(Text, nullable=False,
                                                unique=True)
    generated_at: Mapped[str] = mapped_column(Text, nullable=False,
                                              default=_now)
    generated_by: Mapped[str] = mapped_column(Text, nullable=False)
