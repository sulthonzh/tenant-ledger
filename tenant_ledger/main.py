import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import config
from .db import init_db, make_engine, make_sessionmaker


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

    @app.get("/health", tags=["ops"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
