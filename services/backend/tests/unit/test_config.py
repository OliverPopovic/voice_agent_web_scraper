import pytest
from pydantic import ValidationError

from app.config import Settings


def test_defaults_are_offline_and_within_caps():
    settings = Settings(_env_file=None)
    assert settings.ai_mode == "mock"
    assert settings.key_configured is False
    assert settings.crawl_max_pages == 30
    assert settings.crawl_max_depth == 3
    assert settings.crawl_concurrency == 2
    assert settings.chunk_target_tokens == 350 and settings.chunk_max_tokens == 450
    assert settings.retrieval_max_evidence_tokens == 4000


def test_empty_api_key_counts_as_not_configured():
    assert Settings(openai_api_key="").key_configured is False
    assert Settings(openai_api_key="   ").key_configured is False


def test_secret_is_not_rendered_in_repr():
    settings = Settings(openai_api_key="test-value-not-a-real-key")
    assert settings.key_configured is True
    assert "test-value-not-a-real-key" not in repr(settings)
    assert "test-value-not-a-real-key" not in str(settings.model_dump())


@pytest.mark.parametrize(
    "field,value",
    [
        ("crawl_max_pages", 251),
        ("crawl_max_depth", 6),
        ("crawl_concurrency", 5),
        ("crawl_page_timeout_seconds", 61),
        ("crawl_job_timeout_seconds", 3601),
    ],
)
def test_hard_caps_are_enforced(field, value):
    with pytest.raises(ValidationError):
        Settings(**{field: value})


def test_page_limit_up_to_250_is_allowed_and_any_host_mode_is_opt_in():
    assert Settings(crawl_max_pages=250).crawl_max_pages == 250
    assert Settings(_env_file=None).crawl_allow_any_public_host is False


def test_allowed_hosts_are_parsed_exactly():
    settings = Settings(crawl_allowed_hosts=" Clinic.Fixture.Test, www.example.org ,")
    assert settings.allowed_hosts == {"clinic.fixture.test", "www.example.org"}


def test_optional_model_parameters_blank_means_unset():
    settings = Settings(openai_temperature="", openai_reasoning_effort="")
    assert settings.openai_temperature is None
    assert settings.openai_reasoning_effort is None
