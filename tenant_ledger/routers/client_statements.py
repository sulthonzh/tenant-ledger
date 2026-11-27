from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..auth import TenantContext, get_db, require_advisor
from ..errors import not_found
from ..schemas import (ClientStatementOut, ClientStatementSummary,
                       StatementGenerateRequest)
from ..statements import (generate_statement, get_statement,
                          list_statements)

router = APIRouter(prefix="/v1", tags=["statements"])


@router.post("/clients/{ref}/statements/generate",
             response_model=ClientStatementOut)
def generate_statement_endpoint(
        ref: str, payload: StatementGenerateRequest,
        tenant: TenantContext = Depends(require_advisor),
        db: Session = Depends(get_db)) -> ClientStatementOut:
    statement = generate_statement(
        db, tenant.firm_id, tenant.label, ref,
        payload.from_date, payload.to_date)
    db.commit()
    return ClientStatementOut(**get_statement(db, tenant.firm_id,
                                              statement.id))


@router.get("/clients/{ref}/statements",
            response_model=list[ClientStatementSummary])
def list_statements_endpoint(
        ref: str,
        tenant: TenantContext = Depends(require_advisor),
        db: Session = Depends(get_db)) -> list[ClientStatementSummary]:
    account = db.execute(
        select(models.Account).where(
            models.Account.firm_id == tenant.firm_id,
            models.Account.kind == "client",
            models.Account.ref == ref).limit(1)
    ).scalar_one_or_none()
    if account is None:
        raise not_found(f"client '{ref}' not found")
    return [ClientStatementSummary(**s)
            for s in list_statements(db, tenant.firm_id, ref)]


@router.get("/statements/{statement_id}",
            response_model=ClientStatementOut)
def get_statement_endpoint(
        statement_id: int,
        tenant: TenantContext = Depends(require_advisor),
        db: Session = Depends(get_db)) -> ClientStatementOut:
    return ClientStatementOut(**get_statement(db, tenant.firm_id,
                                              statement_id))
