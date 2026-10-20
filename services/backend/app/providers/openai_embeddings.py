"""OpenAI embeddings adapter (live profile only)."""

from __future__ import annotations

from dataclasses import dataclass

import openai
from openai import OpenAI

from app.config import Settings
from app.errors import AppError
from app.providers.openai_client import map_openai_error


@dataclass
class EmbeddingBatch:
    vectors: list[list[float]]
    input_tokens: int
    request_id: str | None
    model: str


class OpenAIEmbedder:
    def __init__(self, settings: Settings, client: OpenAI) -> None:
        self.settings = settings
        self.client = client

    def embed(self, texts: list[str]) -> EmbeddingBatch:
        if not texts:
            return EmbeddingBatch([], 0, None, self.settings.openai_embedding_model)
        try:
            response = self.client.embeddings.create(
                model=self.settings.openai_embedding_model,
                input=texts,
                dimensions=self.settings.openai_embedding_dimensions,
                encoding_format="float",
            )
        except openai.OpenAIError as exc:
            raise map_openai_error(exc) from exc
        items = sorted(response.data, key=lambda item: item.index)
        if len(items) != len(texts):
            raise AppError("INVALID_PROVIDER_RESPONSE", "Embedding count does not match the input count.", 502)
        vectors = [list(item.embedding) for item in items]
        if any(len(vector) != self.settings.openai_embedding_dimensions for vector in vectors):
            raise AppError("INVALID_PROVIDER_RESPONSE", "Embedding dimensions do not match the index profile.", 502)
        usage = getattr(response, "usage", None)
        return EmbeddingBatch(
            vectors=vectors,
            input_tokens=int(getattr(usage, "total_tokens", 0) or 0),
            request_id=getattr(response, "_request_id", None),
            model=getattr(response, "model", self.settings.openai_embedding_model),
        )
