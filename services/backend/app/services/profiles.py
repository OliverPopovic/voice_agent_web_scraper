"""Index profiles: the unit of retrieval compatibility.

A profile combines provider, embedding model, dimensions, tokenizer and chunker
version. Versions built under one profile are never searched under another,
and vectors from different profiles are never compared.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import CHUNKER_VERSION, TOKENIZER, Settings
from app.errors import AppError
from app.models import EMBEDDING_DIMENSIONS, IndexProfile


@dataclass(frozen=True)
class ProfileSpec:
    key: str
    provider: str
    model: str | None
    dimensions: int | None
    tokenizer: str
    chunker_version: str

    @property
    def uses_vectors(self) -> bool:
        return self.provider == "openai"


def mock_profile_spec() -> ProfileSpec:
    return ProfileSpec(
        key=f"mock:lexical:{TOKENIZER}:{CHUNKER_VERSION}",
        provider="mock",
        model=None,
        dimensions=None,
        tokenizer=TOKENIZER,
        chunker_version=CHUNKER_VERSION,
    )


def openai_profile_spec(settings: Settings) -> ProfileSpec:
    if settings.openai_embedding_dimensions != EMBEDDING_DIMENSIONS:
        raise AppError(
            "INDEX_PROFILE_UNSUPPORTED",
            f"OPENAI_EMBEDDING_DIMENSIONS must be {EMBEDDING_DIMENSIONS} for this schema "
            "(the vector column is fixed); changing it requires a migration and a rebuild.",
            503,
        )
    model = settings.openai_embedding_model
    dims = settings.openai_embedding_dimensions
    return ProfileSpec(
        key=f"openai:{model}:{dims}:{TOKENIZER}:{CHUNKER_VERSION}",
        provider="openai",
        model=model,
        dimensions=dims,
        tokenizer=TOKENIZER,
        chunker_version=CHUNKER_VERSION,
    )


def current_profile_spec(settings: Settings) -> ProfileSpec:
    return openai_profile_spec(settings) if settings.ai_mode == "openai" else mock_profile_spec()


def get_or_create_profile(session: Session, spec: ProfileSpec) -> IndexProfile:
    session.execute(
        insert(IndexProfile)
        .values(
            key=spec.key,
            provider=spec.provider,
            model=spec.model,
            dimensions=spec.dimensions,
            tokenizer=spec.tokenizer,
            chunker_version=spec.chunker_version,
        )
        .on_conflict_do_nothing(index_elements=["key"])
    )
    return session.scalars(select(IndexProfile).where(IndexProfile.key == spec.key)).one()


def find_profile(session: Session, spec: ProfileSpec) -> IndexProfile | None:
    return session.scalars(select(IndexProfile).where(IndexProfile.key == spec.key)).one_or_none()
