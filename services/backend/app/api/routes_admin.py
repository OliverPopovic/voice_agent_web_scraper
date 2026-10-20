from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Agent

router = APIRouter(tags=["admin"])


@router.get("/agents")
def list_agents(session: Session = Depends(get_db)) -> dict[str, Any]:
    agents = session.scalars(select(Agent).order_by(Agent.created_at, Agent.id)).all()
    return {
        "items": [
            {"id": str(agent.id), "name": agent.name, "created_at": agent.created_at.isoformat()}
            for agent in agents
        ],
        "total": len(agents),
    }
