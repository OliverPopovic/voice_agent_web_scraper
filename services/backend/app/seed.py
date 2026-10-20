"""Idempotent demo seed data."""

from __future__ import annotations

import uuid

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Agent

DEMO_AGENT_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
DEMO_AGENT_NAME = "Demo website assistant"


def seed_demo_agent(session: Session) -> uuid.UUID:
    session.execute(
        insert(Agent)
        .values(id=DEMO_AGENT_ID, name=DEMO_AGENT_NAME)
        .on_conflict_do_nothing(index_elements=["id"])
    )
    return DEMO_AGENT_ID
