from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..auth import TenantContext, get_db, require_advisor
from ..errors import not_found
from ..reconciliation import (get_run, import_statement, list_statements,
                              reconcile)
from ..schemas import (ReconciliationRunOut, StatementImportRequest,
                       StatementOut)

router = APIRouter(prefix="/v1", tags=["reconciliation"])


@router.post("/statements", response_model=StatementOut)
def import_statement_endpoint(
        payload: StatementImportRequest,
        tenant: TenantContext = Depends(require_advisor),
        db: Session = Depends(get_db)) -> StatementOut:
    statement = import_statement(
        db, tenant.firm_id, tenant.label, payload.source_label,
        [line.model_dump() for line in payload.lines])
    db.commit()
    return StatementOut(id=statement.id,
                        source_label=statement.source_label,
                        imported_at=statement.imported_at,
                        imported_by=statement.imported_by,
                        line_count=statement.line_count)


@router.get("/statements", response_model=list[StatementOut])
def list_statements_endpoint(
        tenant: TenantContext = Depends(require_advisor),
        db: Session = Depends(get_db)) -> list[StatementOut]:
    return [StatementOut(**s) for s in list_statements(db, tenant.firm_id)]


@router.post("/statements/{statement_id}/reconcile",
             response_model=ReconciliationRunOut)
def reconcile_endpoint(
        statement_id: int,
        tenant: TenantContext = Depends(require_advisor),
        db: Session = Depends(get_db)) -> ReconciliationRunOut:
    run = reconcile(db, tenant.firm_id, tenant.label, statement_id)
    db.commit()
    return ReconciliationRunOut(**get_run(db, tenant.firm_id, run.id))


@router.get("/reconciliation-runs/{run_id}",
            response_model=ReconciliationRunOut)
def get_run_endpoint(
        run_id: int,
        tenant: TenantContext = Depends(require_advisor),
        db: Session = Depends(get_db)) -> ReconciliationRunOut:
    return ReconciliationRunOut(**get_run(db, tenant.firm_id, run_id))
