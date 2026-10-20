"""A programmable stand-in for the OpenAI HTTP API (httpx2.MockTransport). No network, no cost.

Embeddings are deterministic bag-of-words vectors (hashed into 1536 dimensions and normalised),
so texts sharing words are close in cosine distance — enough to exercise hybrid retrieval.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from typing import Any

import httpx2

from app.config import Settings
from app.providers.openai_client import build_client

DIMS = 1536
_WORD = re.compile(r"\w+", re.UNICODE)


def bow_vector(text: str, dims: int = DIMS) -> list[float]:
    vector = [0.0] * dims
    for word in _WORD.findall(text.casefold()):
        index = int(hashlib.md5(word.encode()).hexdigest(), 16) % dims
        vector[index] += 1.0
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


def response_body(
    text: str = "",
    *,
    status: str = "completed",
    refusal: str | None = None,
    incomplete_reason: str | None = None,
    model: str = "gpt-6-luna",
) -> dict[str, Any]:
    content = [{"type": "refusal", "refusal": refusal}] if refusal else [
        {"type": "output_text", "text": text, "annotations": []}
    ]
    return {
        "id": "resp_test",
        "object": "response",
        "created_at": 1,
        "status": status,
        "model": model,
        "incomplete_details": {"reason": incomplete_reason} if incomplete_reason else None,
        "output": [{"type": "message", "id": "msg", "status": "completed", "role": "assistant", "content": content}],
        "usage": {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150},
    }


def answer_json(status: str, answer: str, cites: list[str]) -> str:
    return json.dumps({"status": status, "answer": answer, "citations": [{"evidence_id": c} for c in cites]})


def evidence_ids(request_body: dict[str, Any]) -> list[str]:
    """Evidence labels present in the last user message of a Responses request."""
    content = request_body["input"][-1]["content"]
    return re.findall(r'"id": "(S\d+)"', content)


class OpenAIStub:
    """Queue-based stub. `responses` items are dicts (HTTP 200 bodies), (status, body, headers)
    tuples, exceptions to raise, or callables(request_json) -> one of those."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.responses: list[Any] = []
        self.embedding_error: tuple[int, dict[str, Any], dict[str, str]] | None = None
        self.embedding_dims = DIMS
        self.embedded_texts: list[str] = []

    def calls(self, endpoint: str) -> list[dict[str, Any]]:
        return [body for path, body in self.requests if path.endswith(endpoint)]

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content or b"{}")
        self.requests.append((request.url.path, body))
        headers = {"x-request-id": f"req_{len(self.requests)}"}
        if request.url.path.endswith("/embeddings"):
            if self.embedding_error:
                status, payload, extra = self.embedding_error
                return httpx2.Response(status, json=payload, headers={**headers, **extra})
            texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
            self.embedded_texts.extend(texts)
            data = [
                {"object": "embedding", "index": i, "embedding": bow_vector(t, self.embedding_dims)}
                for i, t in enumerate(texts)
            ]
            usage = sum(len(_WORD.findall(t)) for t in texts)
            return httpx2.Response(
                200,
                json={"object": "list", "data": data, "model": body["model"],
                      "usage": {"prompt_tokens": usage, "total_tokens": usage}},
                headers=headers,
            )
        if request.url.path.endswith("/responses"):
            if not self.responses:
                raise AssertionError("unexpected Responses API call")
            item = self.responses.pop(0)
            if callable(item) and not isinstance(item, type):
                item = item(body)
            if isinstance(item, Exception):
                raise item
            if isinstance(item, tuple):
                status, payload, extra = item
                return httpx2.Response(status, json=payload, headers={**headers, **extra})
            return httpx2.Response(200, json=item, headers=headers)
        return httpx2.Response(404, json={"error": {"message": "not stubbed"}})

    def client(self, settings: Settings):
        return build_client(settings, transport=httpx2.MockTransport(self.handler))


def live_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = dict(
        ai_mode="openai",
        openai_api_key="test-key-not-real",
        openai_max_retries=0,
        crawl_allowed_hosts="clinic.fixture.test,other.fixture.test",
        crawl_min_page_interval_seconds=0.2,
        crawl_max_attempts=2,
        egress_proxy_url=None,
    )
    values.update(overrides)
    return Settings(**values)


def cite_first(answer_text: str = "Central closes at 20:00 on weekdays.") -> Callable[[dict[str, Any]], dict[str, Any]]:
    """A Responses stub that cites the first evidence label it was given."""

    def respond(request_body: dict[str, Any]) -> dict[str, Any]:
        labels = evidence_ids(request_body)
        return response_body(answer_json("answered", f"{answer_text} [{labels[0]}]", [labels[0]]))

    return respond
