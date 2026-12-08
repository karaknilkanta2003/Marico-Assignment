"""FastAPI app: REST endpoints + the call WebSocket.

    cd backend
    .venv\\Scripts\\activate
    uvicorn app.main:app --reload --port 8000

Open http://localhost:8000/docs for the interactive API.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import config
from . import repository as repo
from .db import get_connection, init_schema
from .routers import orders, retailers
from .ws_bridge import available_modes
from .ws_bridge import router as call_router

log = logging.getLogger(__name__)

FRONTEND_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]


def ensure_database() -> None:
    """Build the SQLite database from the Excel file on first run; add any missing operational tables."""
    if not config.DB_PATH.is_file():
        from .data_loader import load
        log.warning("No database at %s: loading %s", config.DB_PATH, config.EXCEL_PATH)
        load(config.EXCEL_PATH, config.DB_PATH)
        return
    c = get_connection()
    try:
        with c:
            c.execute("BEGIN IMMEDIATE")
            init_schema(c, rebuild_master=False)
    finally:
        c.close()


@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_database()
    (config.OUTPUTS_DIR / "orders").mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(title="Marico AI Telecalling Agent", version="0.5.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=FRONTEND_ORIGINS, allow_methods=["*"], allow_headers=["*"])
app.include_router(retailers.router)
app.include_router(orders.router)
app.include_router(call_router)


@app.get("/health", tags=["meta"])
def health() -> dict:
    """Is the data loaded, and which call modes can run (mock is always free)."""
    return {"status": "ok", "as_of_date": repo.get_as_of_date(), "modes": available_modes(),
            "default_mode": "live" if available_modes()["live"] else "mock"}
