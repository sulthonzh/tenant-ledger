import hashlib

from fastapi import Depends, Request
from fastapi.security import APIKeyHeader
from sqlalchemy import select
from sqlalchemy.orm import Session

from .errors import ApiError, forbidden
from .models import ApiKey

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def get_db(request: Request):
    db = request.app.state.session_factory()
    try:
        yield db
    finally:
        db.close()


class TenantContext:
    def __init__(self, firm_id: str, role: str, label: str):
        self.firm_id = firm_id
        self.role = role
        self.label = label

    @property
    def is_advisor(self) -> bool:
        return self.role == "advisor"


def get_tenant(x_api_key: str | None = Depends(_api_key_header),
               db: Session = Depends(get_db)) -> TenantContext:
    if x_api_key is None:
        raise ApiError(401, "UNAUTHORIZED", "X-API-Key header is required")
    row = db.execute(
        select(ApiKey).where(ApiKey.key_hash == hash_key(x_api_key))
    ).scalar_one_or_none()
    if row is None:
        raise ApiError(401, "UNAUTHORIZED", "unknown or revoked API key")
    return TenantContext(row.firm_id, row.role, row.label)


def require_advisor(tenant: TenantContext = Depends(get_tenant)) -> TenantContext:
    if not tenant.is_advisor:
        raise forbidden()
    return tenant
