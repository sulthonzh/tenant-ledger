import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import config, errors
from .db import init_db, make_engine, make_sessionmaker
from .routers import (accounts, audit, client_statements, clients, fx,
                      holds, imports, journals, reconciliation,
                      transfers, verification)


def create_app(db_url: str | None = None) -> FastAPI:
    logging.basicConfig(
        level=getattr(logging, config.LOG_LEVEL.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    engine = make_engine(db_url or config.DATABASE_URL)
    session_factory = make_sessionmaker(engine)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        init_db(engine)
        yield
        engine.dispose()

    app = FastAPI(
        title="Tenant Ledger v2 API",
        version="2.0.0",
        description=(
            "Multi-tenant double-entry ledger: balanced journals over a chart "
            "of accounts, hash-chained entries, holds, trial-balance "
            "verification."
        ),
        lifespan=lifespan,
    )
    app.state.engine = engine
    app.state.session_factory = session_factory

    for router in (imports.router, clients.router, journals.router,
                   transfers.router, fx.router, holds.router,
                   accounts.router, verification.router,
                   reconciliation.router, client_statements.router,
                   audit.router):
        app.include_router(router)
    errors.install_error_handlers(app)

    @app.get("/health", tags=["ops"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
