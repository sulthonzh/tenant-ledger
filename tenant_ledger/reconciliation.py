"""Reconciliation: match internal journals against imported custodian
statement lines, detect breaks, and record the run as an immutable audit
artifact.

The matching strategy (in order, mirroring real-world patterns):
1. Exact match on external_id + amount + currency (one-to-one)
2. Fuzzy match on client_ref + type + amount + currency + date (one-to-one,
   different reference)
Anything unmatched is classified as a break:
- unmatched-internal: the ledger has a journal the custodian doesn't
- unmatched-external: the custodian has a line the ledger doesn't
"""
import json
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .audit import record as _audit
from .errors import bad_request, not_found

logger = logging.getLogger(__name__)


def import_statement(db: Session, firm_id: str, actor: str,
                     source_label: str, lines: list[dict]) -> models.Statement:
    """Import a custodian statement: validate lines, store them for
    reconciliation."""
    if not source_label.strip():
        raise bad_request("source_label is required")
    if not lines:
        raise bad_request("lines must not be empty")
    if len(lines) > 1000:
        raise bad_request("lines exceeds the 1000-line limit")

    from .validation import (amount_minor, normalize_currency,
                             parse_occurred_on, parse_amount)

    validated = []
    for i, line in enumerate(lines):
        if not isinstance(line, dict):
            raise bad_request(f"line {i} is not an object")
        client_ref = line.get("client_ref", "").strip()
        if not client_ref:
            raise bad_request(f"line {i}: client_ref is required")
        jtype = line.get("type")
        if jtype not in ("deposit", "withdrawal", "fee", "transfer"):
            raise bad_request(f"line {i}: type must be deposit/withdrawal/"
                              f"fee/transfer")
        currency = normalize_currency(line.get("currency"))
        if currency is None:
            raise bad_request(f"line {i}: unsupported currency")
        amount_dec = parse_amount(line.get("amount"))
        if amount_dec is None:
            raise bad_request(f"line {i}: amount must be a positive number")
        amount = amount_minor(amount_dec, currency)
        if amount is None:
            raise bad_request(f"line {i}: amount precision exceeds "
                              f"{currency} exponent")
        occurred = parse_occurred_on(line.get("occurred_on"))
        if occurred is None:
            raise bad_request(f"line {i}: occurred_on must be YYYY-MM-DD")
        external_id = line.get("external_id")
        if external_id is not None and not isinstance(external_id, str):
            raise bad_request(f"line {i}: external_id must be a string")
        validated.append({
            "client_ref": client_ref, "type": jtype, "amount": amount,
            "currency": currency, "occurred_on": occurred.isoformat(),
            "external_id": external_id})

    statement = models.Statement(firm_id=firm_id, source_label=source_label,
                                 imported_by=actor, line_count=len(validated))
    db.add(statement)
    db.flush()
    for v in validated:
        db.add(models.StatementLine(
            statement_id=statement.id, firm_id=firm_id,
            external_id=v["external_id"], client_ref=v["client_ref"],
            type=v["type"], amount=v["amount"], currency=v["currency"],
            occurred_on=v["occurred_on"]))
    _audit(db, firm_id, actor, "statement.import", "statement", statement.id,
           {"source_label": source_label, "line_count": len(validated)})
    logger.info("statement imported firm=%s id=%d lines=%d source=%s",
                firm_id, statement.id, len(validated), source_label)
    return statement


def reconcile(db: Session, firm_id: str, actor: str,
              statement_id: int) -> models.ReconciliationRun:
    """Run the matching engine: try to match each statement line against
    internal journals, then classify the breaks."""
    statement = db.execute(
        select(models.Statement).where(
            models.Statement.id == statement_id,
            models.Statement.firm_id == firm_id)
    ).scalar_one_or_none()
    if statement is None:
        raise not_found("statement not found")

    lines = db.execute(
        select(models.StatementLine).where(
            models.StatementLine.statement_id == statement_id)
        .order_by(models.StatementLine.id)).scalars().all()

    # fetch posted journals in the date range covered by the statement
    if lines:
        min_date = min(line.occurred_on for line in lines)
        max_date = max(line.occurred_on for line in lines)
    else:
        min_date = max_date = "1970-01-01"

    journals = db.execute(
        select(models.Journal).where(
            models.Journal.firm_id == firm_id,
            models.Journal.status == "posted",
            models.Journal.occurred_on >= min_date,
            models.Journal.occurred_on <= max_date)
        .order_by(models.Journal.id)).scalars().all()

    # index journals by external_id for exact matching
    by_external = {}
    for journal in journals:
        if journal.external_id:
            by_external.setdefault(journal.external_id, []).append(journal)

    # index journals by natural key for fuzzy matching
    by_natural = {}
    for journal in journals:
        key = (journal.client_ref, journal.type, journal.currency,
               journal.occurred_on)
        by_natural.setdefault(key, []).append(journal)

    # get the client-account posting amount for each journal (the amount
    # as it appears on the client's statement)
    journal_amounts = {}
    for journal in journals:
        amount = db.execute(
            select(models.Posting).where(
                models.Posting.journal_id == journal.id)
        ).scalars().first()
        if amount is not None:
            journal_amounts[journal.id] = amount.amount

    matched_journal_ids = set()
    results = []
    matched_count = 0

    for line in lines:
        match = None
        method = None

        # 1. exact match on external_id + amount
        if line.external_id:
            candidates = by_external.get(line.external_id, [])
            for journal in candidates:
                if (journal.id not in matched_journal_ids
                        and journal_amounts.get(journal.id) == line.amount
                        and journal.currency == line.currency):
                    match = journal
                    method = "external_id"
                    break

        # 2. fuzzy match on client_ref + type + amount + currency + date
        if match is None:
            key = (line.client_ref, line.type, line.currency,
                   line.occurred_on)
            candidates = by_natural.get(key, [])
            for journal in candidates:
                if (journal.id not in matched_journal_ids
                        and journal_amounts.get(journal.id) == line.amount):
                    match = journal
                    method = "natural_key"
                    break

        if match is not None:
            matched_journal_ids.add(match.id)
            line.matched_journal_id = match.id
            matched_count += 1
            results.append({
                "line_id": line.id, "external_id": line.external_id,
                "client_ref": line.client_ref, "type": line.type,
                "amount": line.amount, "currency": line.currency,
                "occurred_on": line.occurred_on,
                "status": "matched", "journal_id": match.id,
                "match_method": method})
        else:
            results.append({
                "line_id": line.id, "external_id": line.external_id,
                "client_ref": line.client_ref, "type": line.type,
                "amount": line.amount, "currency": line.currency,
                "occurred_on": line.occurred_on,
                "status": "unmatched_external", "journal_id": None,
                "match_method": None})

    # unmatched-internal: posted journals in the range that weren't matched
    unmatched_internal = []
    for journal in journals:
        if journal.id not in matched_journal_ids:
            unmatched_internal.append({
                "journal_id": journal.id, "type": journal.type,
                "client_ref": journal.client_ref,
                "amount": journal_amounts.get(journal.id),
                "currency": journal.currency,
                "occurred_on": journal.occurred_on,
                "external_id": journal.external_id})

    # variance: sum of unmatched external amounts minus unmatched internal
    variance = sum(r["amount"] for r in results
                   if r["status"] == "unmatched_external")
    variance -= sum(j["amount"] or 0 for j in unmatched_internal)

    run = models.ReconciliationRun(
        firm_id=firm_id, statement_id=statement_id, ran_by=actor,
        matched_count=matched_count,
        unmatched_internal_count=len(unmatched_internal),
        unmatched_external_count=sum(1 for r in results
                                     if r["status"] == "unmatched_external"),
        variance_minor=variance,
        results=json.dumps({
            "lines": results,
            "unmatched_internal": unmatched_internal}, sort_keys=True))

    db.add(run)
    _audit(db, firm_id, actor, "reconciliation.run", "reconciliation_run",
           run.id, {
               "statement_id": statement_id,
               "matched": matched_count,
               "unmatched_internal": len(unmatched_internal),
               "unmatched_external": sum(1 for r in results
                                         if r["status"] == "unmatched_external"),
               "variance_minor": variance})
    logger.info("reconciliation firm=%s statement=%d matched=%d "
                "unmatched_internal=%d unmatched_external=%d variance=%d",
                firm_id, statement_id, matched_count,
                len(unmatched_internal),
                sum(1 for r in results if r["status"] == "unmatched_external"),
                variance)
    return run


def get_run(db: Session, firm_id: str, run_id: int) -> dict:
    run = db.execute(
        select(models.ReconciliationRun).where(
            models.ReconciliationRun.id == run_id,
            models.ReconciliationRun.firm_id == firm_id)
    ).scalar_one_or_none()
    if run is None:
        raise not_found("reconciliation run not found")
    return _run_dict(run)


def list_statements(db: Session, firm_id: str) -> list[dict]:
    statements = db.execute(
        select(models.Statement).where(
            models.Statement.firm_id == firm_id)
        .order_by(models.Statement.id.desc())).scalars().all()
    return [{"id": s.id, "source_label": s.source_label,
             "imported_at": s.imported_at, "imported_by": s.imported_by,
             "line_count": s.line_count} for s in statements]


def _run_dict(run: models.ReconciliationRun) -> dict:
    return {"id": run.id, "statement_id": run.statement_id,
            "ran_at": run.ran_at, "ran_by": run.ran_by,
            "matched_count": run.matched_count,
            "unmatched_internal_count": run.unmatched_internal_count,
            "unmatched_external_count": run.unmatched_external_count,
            "variance_minor": run.variance_minor,
            "results": json.loads(run.results)}
