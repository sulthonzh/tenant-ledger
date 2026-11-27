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
    a content hash chained to the firm's previous journal."""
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
        Index("ix_journal_firm_id", "firm_id", "id"),
        Index("ix_journal_reversal_of", "reversal_of"),
        Index("ix_journal_hold", "hold_id"),
        Index("ix_journal_fx_pair", "fx_pair"),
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
    dedupe_hash: Mapped[str] = mapped_column(Text, nullable=False)
    expected_legs: Mapped[int] = mapped_column(nullable=False)
    prev_hash: Mapped[str] = mapped_column(Text, nullable=False)
    entry_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    reversal_of: Mapped[int | None] = mapped_column(ForeignKey("journal.id"))
    hold_id: Mapped[int | None] = mapped_column(ForeignKey("hold.id"))
    fx_pair: Mapped[str | None] = mapped_column(Text)
    fx_rate: Mapped[str | None] = mapped_column(Text)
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
