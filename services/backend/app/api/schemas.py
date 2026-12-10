from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.config import HARD_MAX_PAGES


class SourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=2048)
    scope: Literal["page", "site"] = "site"
    excluded_paths: list[str] = Field(default_factory=list, max_length=20)
    max_pages: int | None = Field(default=None, ge=1, le=HARD_MAX_PAGES)
    stay_under_start_path: bool = False

    @field_validator("excluded_paths")
    @classmethod
    def _paths(cls, value: list[str]) -> list[str]:
        for path in value:
            if len(path) > 200:
                raise ValueError("excluded path prefixes must be at most 200 characters")
        return value


class SourcePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    enabled: bool | None = None


class ConversationCreated(BaseModel):
    conversation_id: str
    token: str
    mode: str


class MessageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_message_id: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9._:-]+$")
    text: str = Field(min_length=1, max_length=4000)
    retry_of: str | None = Field(default=None, max_length=100, pattern=r"^[A-Za-z0-9._:-]+$")

    @field_validator("text")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message text must not be blank")
        return value
