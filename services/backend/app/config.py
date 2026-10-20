"""Application settings loaded from the environment.

Hard caps are enforced here so an operator cannot configure the crawler or the
model calls beyond the bounds documented in docs/DECISIONS.md.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

HARD_MAX_PAGES = 250
HARD_MAX_DEPTH = 5
HARD_MAX_CONCURRENCY = 4
HARD_MAX_PAGE_TIMEOUT_SECONDS = 60
HARD_MAX_JOB_TIMEOUT_SECONDS = 3600

EXTRACTION_VERSION = "extract-v1"
CHUNKER_VERSION = "chunker-v1"
TOKENIZER = "cl100k_base"


def _split_csv(value: str) -> list[str]:
    return [part.strip().lower() for part in value.split(",") if part.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    app_env: str = "local"
    ai_mode: Literal["mock", "openai"] = "mock"
    database_url: str = "postgresql+psycopg://app:local_only_password@db:5432/knowledge"
    log_level: str = "INFO"
    cors_origins: str = "http://127.0.0.1:8080,http://localhost:8080"

    # OpenAI (server-side only)
    openai_api_key: SecretStr | None = None
    openai_chat_model: str = "gpt-6-luna"
    openai_rewrite_model: str | None = None
    openai_embedding_model: str = "text-embedding-3-small"
    openai_embedding_dimensions: int = 1536
    openai_reasoning_effort: str | None = None
    openai_temperature: float | None = None
    openai_max_output_tokens: int = Field(default=800, ge=64, le=4000)
    openai_rewrite_max_output_tokens: int = Field(default=200, ge=32, le=1000)
    openai_max_retries: int = Field(default=2, ge=0, le=5)
    openai_timeout_seconds: float = Field(default=30, gt=0, le=120)
    openai_embedding_batch_size: int = Field(default=64, ge=1, le=256)

    # Crawling
    crawl_allowed_hosts: str = ""
    # Opt-in: accept any public hostname (no per-host approval). The egress proxy still refuses
    # private/internal/metadata addresses at connection time; robots.txt and rate limits still apply.
    crawl_allow_any_public_host: bool = False
    crawl_subresource_allowed_hosts: str = ""
    crawl_max_pages: int = Field(default=30, ge=1)
    crawl_max_depth: int = Field(default=3, ge=0)
    crawl_concurrency: int = Field(default=2, ge=1)
    crawl_page_timeout_seconds: int = Field(default=30, ge=5)
    crawl_job_timeout_seconds: int = Field(default=1800, ge=30)
    crawl_min_page_interval_seconds: float = Field(default=1.0, ge=0.2)
    crawl_max_html_bytes: int = Field(default=5_000_000, ge=10_000, le=20_000_000)
    crawl_max_text_chars: int = Field(default=300_000, ge=1_000, le=2_000_000)
    crawl_query_variant_cap: int = Field(default=5, ge=1, le=50)
    crawl_max_attempts: int = Field(default=3, ge=1, le=3)
    crawl_user_agent: str = "WebsiteKnowledgeDemoBot/0.1 (+local demo; text-only)"
    crawl_robots_token: str = "WebsiteKnowledgeDemoBot"
    egress_proxy_url: str | None = "http://egress-proxy:4750"

    # Chunking and retrieval
    chunk_target_tokens: int = Field(default=350, ge=50)
    chunk_max_tokens: int = Field(default=450, ge=80, le=2000)
    chunk_overlap_tokens: int = Field(default=40, ge=0, le=100)
    parent_target_tokens: int = Field(default=800, ge=100)
    parent_max_tokens: int = Field(default=1200, ge=200, le=4000)
    retrieval_candidates: int = Field(default=12, ge=1, le=50)
    retrieval_max_children: int = Field(default=6, ge=1, le=12)
    retrieval_max_evidence_tokens: int = Field(default=4000, ge=500, le=16000)
    retrieval_rrf_k: int = 60

    # Chat
    chat_max_message_chars: int = 4000
    chat_max_history_turns: int = 6
    chat_history_token_budget: int = 1500
    chat_inflight_timeout_seconds: int = 120

    # Worker
    worker_lease_seconds: int = Field(default=60, ge=15)
    worker_heartbeat_seconds: int = Field(default=10, ge=1)
    worker_poll_seconds: float = Field(default=1.0, gt=0)
    job_max_attempts: int = Field(default=3, ge=1, le=10)

    # Demo / test switches
    live_tests_enabled: bool = False
    mock_scripted_fixtures: bool = False
    fixture_exception_active: bool = False

    @field_validator("openai_api_key", mode="before")
    @classmethod
    def _empty_key_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("openai_reasoning_effort", "openai_rewrite_model", mode="before")
    @classmethod
    def _empty_str_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("openai_temperature", mode="before")
    @classmethod
    def _empty_temperature_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _enforce_hard_caps(self) -> "Settings":
        checks = [
            ("CRAWL_MAX_PAGES", self.crawl_max_pages, HARD_MAX_PAGES),
            ("CRAWL_MAX_DEPTH", self.crawl_max_depth, HARD_MAX_DEPTH),
            ("CRAWL_CONCURRENCY", self.crawl_concurrency, HARD_MAX_CONCURRENCY),
            ("CRAWL_PAGE_TIMEOUT_SECONDS", self.crawl_page_timeout_seconds, HARD_MAX_PAGE_TIMEOUT_SECONDS),
            ("CRAWL_JOB_TIMEOUT_SECONDS", self.crawl_job_timeout_seconds, HARD_MAX_JOB_TIMEOUT_SECONDS),
        ]
        for name, value, cap in checks:
            if value > cap:
                raise ValueError(f"{name}={value} exceeds the hard limit of {cap}")
        if self.chunk_target_tokens >= self.chunk_max_tokens:
            raise ValueError("CHUNK_TARGET_TOKENS must be lower than CHUNK_MAX_TOKENS")
        if self.parent_target_tokens >= self.parent_max_tokens:
            raise ValueError("parent target must be lower than parent max")
        return self

    @property
    def allowed_hosts(self) -> set[str]:
        return set(_split_csv(self.crawl_allowed_hosts))

    @property
    def subresource_allowed_hosts(self) -> set[str]:
        return set(_split_csv(self.crawl_subresource_allowed_hosts))

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def key_configured(self) -> bool:
        return self.openai_api_key is not None and bool(self.openai_api_key.get_secret_value())

    @property
    def rewrite_model(self) -> str:
        return self.openai_rewrite_model or self.openai_chat_model


@lru_cache
def get_settings() -> Settings:
    return Settings()
