"""Customer chat routes. The conversation token travels in the X-Conversation-Token header,
never in URLs. The agent is always resolved from the conversation, not from the request."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.schemas import MessageCreate
from app.config import get_settings
from app.db import get_db
from app.services import chat as chat_service

router = APIRouter(tags=["chat"])

TOKEN_HEADER = "X-Conversation-Token"


@router.post("/agents/{agent_id}/conversations", status_code=201)
def create_conversation(agent_id: uuid.UUID, session: Session = Depends(get_db)) -> dict[str, Any]:
    """Start a conversation. Returns its ID, an opaque token (keep it client-side) and the AI mode."""
    return chat_service.create_conversation(session, agent_id, get_settings())


@router.post("/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: uuid.UUID,
    body: MessageCreate,
    x_conversation_token: str | None = Header(default=None, alias=TOKEN_HEADER),
) -> JSONResponse:
    """Send a text message and receive the grounded answer (non-streamed).

    Repeating a client_message_id returns the saved result (or 202 while it is still pending)
    instead of generating again. Only one reply is generated at a time per conversation (409).
    """
    outcome = await run_in_threadpool(
        chat_service.send_message,
        conversation_id,
        x_conversation_token,
        body.client_message_id,
        body.text,
        get_settings(),
        retry_of=body.retry_of,
    )
    return JSONResponse(outcome.body, status_code=outcome.http_status)


@router.get("/conversations/{conversation_id}/messages")
def list_messages(
    conversation_id: uuid.UUID,
    x_conversation_token: str | None = Header(default=None, alias=TOKEN_HEADER),
    session: Session = Depends(get_db),
) -> dict[str, Any]:
    conversation = chat_service.authorize(session, conversation_id, x_conversation_token)
    return chat_service.list_messages(session, conversation)
