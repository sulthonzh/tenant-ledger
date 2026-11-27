from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import config
from ..auth import TenantContext, get_db, require_advisor
from ..schemas import AuditPage
from ..service import list_audit

router = APIRouter(prefix="/v1", tags=["audit"])


@router.get("/audit", response_model=AuditPage)
def list_audit_endpoint(before_id: int | None = None,
                        limit: int = config.DEFAULT_PAGE_LIMIT,
                        tenant: TenantContext = Depends(require_advisor),
                        db: Session = Depends(get_db)) -> AuditPage:
    return AuditPage(**list_audit(db, tenant.firm_id, before_id,
                                  config.clamp_limit(limit)))
