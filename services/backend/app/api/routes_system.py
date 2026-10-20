from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import database_ready, get_db
from app.services.system import system_status

router = APIRouter(tags=["system"])


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness: the process is up."""
    return {"status": "ok"}


@router.get("/ready")
def ready() -> JSONResponse:
    """Readiness: the database is reachable."""
    if database_ready():
        return JSONResponse({"status": "ready"})
    return JSONResponse({"status": "not_ready", "database": False}, status_code=503)


@router.get("/system/status")
def status(session: Session = Depends(get_db)) -> dict[str, Any]:
    """Mode, model identifiers, key-configured boolean and readiness. Never returns credentials."""
    return system_status(session, get_settings())
