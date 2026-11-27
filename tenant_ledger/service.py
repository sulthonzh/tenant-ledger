"""Ledger operations. Every function takes the tenant firm_id explicitly."""

import hashlib
import json
import logging
import re
import secrets
import uuid as uuid_module

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models
from .audit import record as _audit
from .errors import bad_request, conflict
from .journals import create_journal, create_movement_legs
from .queries import journal_with_legs
from .schemas import ImportResponse, RowResult
from .validation import validate_row

logger = logging.getLogger(__name__)

AUDIT_JOURNAL_IDS_CAP = 50


def provision_firm(session_factory, name: str, with_support: bool = False) -> dict:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        raise ValueError("firm name must contain alphanumeric characters")
    with session_factory() as db:
        existing = db.execute(
            select(models.Firm).where(models.Firm.id == slug)).scalar_one_or_none()
        if existing is not None:
            raise ValueError(f"firm '{slug}' already exists")
        db.add(models.Firm(id=slug, name=name))
        db.flush()
        keys: dict[str, str] = {}
        roles = ("advisor", "support") if with_support else ("advisor",)
        for role in roles:
            raw = f"tlk_{secrets.token_hex(16)}"
            key_hash = hashlib.sha256(raw.encode()).hexdigest()
            db.add(models.ApiKey(
                id=f"{slug}-{role}-{uuid_module.uuid4().hex[:8]}",
                firm_id=slug, role=role,
                key_hash=key_hash, label=f"{slug}/{role}"))
            keys[role] = raw
        db.commit()
    return {"firm_id": slug, "api_keys": keys}


def create_movement(db: Session, firm_id: str, actor: str,
                    raw: dict) -> dict:
    """One validated movement row -> a sealed journal. 400 on bad rows,
    409 when the identity already exists. The row may carry status=pending
    to create a pending journal (no effect on posted balance)."""
    row, reasons, _flags = validate_row(firm_id, raw)
    if row is None:
        raise bad_request("row is invalid", reasons=reasons)
    status = raw.get("status", "posted")
    if status not in ("pending", "posted"):
        raise bad_request("status must be 'pending' or 'posted'")
    legs = create_movement_legs(db, firm_id, row.type, row.client_ref,
                                row.currency, row.amount)
    journal = create_journal(
        db, firm_id=firm_id, actor=actor, jtype=row.type,
        client_ref=row.client_ref, currency=row.currency,
        occurred_on=row.occurred_on, source="api", legs=legs,
        dedupe_hash=row.dedupe_hash, memo=row.memo,
        external_id=row.external_id, idempotency_key=row.idempotency_key,
        status=status)
    if journal is None:
        existing = db.execute(
            select(models.Journal.id).where(
                models.Journal.firm_id == firm_id,
                models.Journal.dedupe_hash == row.dedupe_hash)
        ).scalar_one_or_none()
        raise conflict("a journal with this identity already exists",
                       extra={"journal_id": existing})
    _audit(db, firm_id, actor, "journal.create", "journal", journal.id, {
        "type": row.type, "client_ref": row.client_ref,
        "amount": row.amount, "currency": row.currency})
    return journal_with_legs(db, journal)


def process_import(db: Session, firm_id: str, actor: str,
                   raw_rows: list) -> ImportResponse:
    results: list[RowResult] = []
    accepted_ids: list[int] = []
    seen: set[str] = set()

    for index, raw in enumerate(raw_rows):
        row, reasons, flags = validate_row(firm_id, raw)
        if row is None:
            results.append(RowResult(index=index, status="rejected",
                                      reasons=reasons))
            continue
        if row.dedupe_hash in seen:
            results.append(RowResult(index=index, status="duplicate"))
            continue
        seen.add(row.dedupe_hash)
        legs = create_movement_legs(db, firm_id, row.type, row.client_ref,
                                    row.currency, row.amount)
        journal = create_journal(
            db, firm_id=firm_id, actor=actor, jtype=row.type,
            client_ref=row.client_ref, currency=row.currency,
            occurred_on=row.occurred_on, source="import", legs=legs,
            dedupe_hash=row.dedupe_hash, memo=row.memo,
            external_id=row.external_id,
            idempotency_key=row.idempotency_key)
        if journal is None:
            existing = db.execute(
                select(models.Journal.id).where(
                    models.Journal.firm_id == firm_id,
                    models.Journal.dedupe_hash == row.dedupe_hash)
            ).scalar_one_or_none()
            results.append(RowResult(index=index, status="duplicate",
                                     journal_id=existing))
            continue
        accepted_ids.append(journal.id)
        results.append(RowResult(index=index, status="accepted",
                                 journal_id=journal.id, flags=flags or None))

    duplicates = sum(1 for r in results if r.status == "duplicate")
    rejected = sum(1 for r in results if r.status == "rejected")
    _audit(db, firm_id, actor, "import", "import", None, {
        "row_count": len(raw_rows), "accepted": len(accepted_ids),
        "duplicates": duplicates, "rejected": rejected,
        "journal_ids": accepted_ids[:AUDIT_JOURNAL_IDS_CAP],
        "journal_ids_truncated": len(accepted_ids) > AUDIT_JOURNAL_IDS_CAP})
    logger.info("import firm=%s rows=%d accepted=%d duplicates=%d rejected=%d",
                firm_id, len(raw_rows), len(accepted_ids), duplicates,
                rejected)
    return ImportResponse(accepted=len(accepted_ids), duplicates=duplicates,
                          rejected=rejected, results=results)


def list_audit(db: Session, firm_id: str, before_id: int | None,
               limit: int) -> dict:
    query = select(models.AuditEvent).where(
        models.AuditEvent.firm_id == firm_id)
    if before_id is not None:
        query = query.where(models.AuditEvent.id < before_id)
    events = db.execute(
        query.order_by(models.AuditEvent.id.desc()).limit(limit + 1)
    ).scalars().all()
    has_more = len(events) > limit
    events = events[:limit]
    return {"events": [
        {"id": e.id, "at": e.at, "actor": e.actor, "action": e.action,
         "entity_type": e.entity_type, "entity_id": e.entity_id,
         "detail": json.loads(e.detail)} for e in events],
        "next_before_id": events[-1].id if has_more and events else None}
