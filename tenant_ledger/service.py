"""Ledger operations. Every function takes the tenant firm_id explicitly."""

import hashlib
import re
import secrets
import uuid as uuid_module

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models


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
