"""OpenAI client construction and error mapping (server-side only).

The API key is read from settings (SecretStr) and passed straight to the SDK; it is never
logged or returned. There is no fallback to mock responses: missing credentials and provider
failures surface as explicit operational errors.
"""

from __future__ import annotations

from typing import Any

import httpx2
import openai
from openai import DefaultHttpx2Client, OpenAI

from app.config import Settings
from app.errors import AppError, openai_not_configured


def build_client(settings: Settings, *, proxy: str | None = None, transport: Any = None) -> OpenAI:
    """Create an SDK client. `transport` is for tests (httpx2.MockTransport); `proxy` for the worker."""
    if not settings.key_configured:
        raise openai_not_configured()
    if transport is not None:
        http_client = httpx2.Client(transport=transport)
    elif proxy:
        http_client = DefaultHttpx2Client(proxy=proxy, trust_env=False)
    else:
        http_client = DefaultHttpx2Client(trust_env=False)
    assert settings.openai_api_key is not None
    return OpenAI(
        api_key=settings.openai_api_key.get_secret_value(),
        timeout=settings.openai_timeout_seconds,
        max_retries=settings.openai_max_retries,
        http_client=http_client,
    )


def _retry_after(exc: openai.APIStatusError) -> str | None:
    try:
        return exc.response.headers.get("retry-after")
    except Exception:  # pragma: no cover - defensive
        return None


def map_openai_error(exc: Exception) -> AppError:
    """Deliberate HTTP mapping for provider failures (see docs/API.md)."""
    request_id = getattr(exc, "request_id", None)
    details: dict[str, Any] = {"provider_request_id": request_id} if request_id else {}
    if isinstance(exc, openai.AuthenticationError | openai.PermissionDeniedError):
        return AppError("PROVIDER_AUTH_FAILED", "OpenAI rejected the configured credentials.", 503, details=details)
    if isinstance(exc, openai.NotFoundError):
        return AppError(
            "MODEL_UNAVAILABLE",
            "The configured OpenAI model is not available for this account. Check OPENAI_CHAT_MODEL / "
            "OPENAI_EMBEDDING_MODEL.",
            503,
            details=details,
        )
    if isinstance(exc, openai.RateLimitError):
        retry_after = _retry_after(exc)
        return AppError(
            "PROVIDER_RATE_LIMITED",
            "OpenAI rate limit reached. Please retry shortly.",
            429,
            retryable=True,
            details={**details, **({"retry_after": retry_after} if retry_after else {})},
            headers={"Retry-After": retry_after} if retry_after else {},
        )
    # APITimeoutError subclasses APIConnectionError, so it must be checked first.
    if isinstance(exc, openai.APITimeoutError):
        return AppError("PROVIDER_TIMEOUT", "OpenAI did not respond in time.", 504, retryable=True, details=details)
    if isinstance(exc, openai.APIConnectionError):
        return AppError("PROVIDER_UNAVAILABLE", "OpenAI could not be reached.", 502, retryable=True, details=details)
    if isinstance(exc, openai.InternalServerError):
        return AppError("PROVIDER_UNAVAILABLE", "OpenAI returned a server error.", 502, retryable=True, details=details)
    if isinstance(exc, openai.BadRequestError):
        return AppError("PROVIDER_BAD_REQUEST", "OpenAI rejected the request parameters.", 502, details=details)
    if isinstance(exc, openai.APIStatusError):
        return AppError("PROVIDER_ERROR", f"OpenAI returned HTTP {exc.status_code}.", 502, details=details)
    return AppError("PROVIDER_ERROR", "Unexpected provider error.", 502, details=details)
