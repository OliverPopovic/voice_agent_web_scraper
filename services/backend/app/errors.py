"""Application error contract.

Every operational error is returned as
`{"error": {"code", "message", "retryable"}, "request_id"}` with a deliberate
HTTP status. See docs/API.md for the full mapping.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class AppError(Exception):
    code: str
    message: str
    status_code: int = 400
    retryable: bool = False
    details: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


def not_found(what: str) -> AppError:
    return AppError("NOT_FOUND", f"{what} was not found.", 404)


def url_not_allowed(reason: str) -> AppError:
    return AppError("URL_NOT_ALLOWED", reason, 422)


def source_busy() -> AppError:
    return AppError(
        "SOURCE_BUSY",
        "This source already has an import or refresh in progress.",
        409,
        retryable=True,
    )


def retry_not_allowed() -> AppError:
    return AppError(
        "RETRY_NOT_ALLOWED",
        "Retry is only possible after a failed or cancelled job.",
        409,
    )


def conversation_busy() -> AppError:
    return AppError(
        "CONVERSATION_BUSY",
        "A reply is still being generated for this conversation.",
        409,
        retryable=True,
    )


def no_active_knowledge() -> AppError:
    return AppError(
        "NO_ACTIVE_KNOWLEDGE",
        "This assistant has no published website knowledge yet.",
        503,
    )


def index_profile_mismatch(profile_key: str) -> AppError:
    return AppError(
        "INDEX_PROFILE_MISMATCH",
        "The published knowledge was built for a different index profile. "
        f"Refresh the source to rebuild it for '{profile_key}'.",
        503,
    )


def knowledge_changed() -> AppError:
    return AppError(
        "KNOWLEDGE_CHANGED",
        "A knowledge source changed while the answer was being prepared. Please try again.",
        409,
        retryable=True,
    )


def openai_not_configured() -> AppError:
    return AppError(
        "OPENAI_NOT_CONFIGURED",
        "Live mode is selected but no OpenAI API key is configured on the server.",
        503,
    )
