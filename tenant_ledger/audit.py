"""Audit recording — imported by every mutation path so each event lands in
the same transaction as the change it describes."""

import json

from sqlalchemy.orm import Session

from . import models


def record(db: Session, firm_id: str, actor: str, action: str,
           entity_type: str, entity_id, detail: dict) -> None:
    db.add(models.AuditEvent(
        firm_id=firm_id, actor=actor, action=action, entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        detail=json.dumps(detail, sort_keys=True)))
