import json
import logging

from app.logging_setup import JsonFormatter, redact

# Deliberately short fake values: long enough for the log redactor, too short to look like a
# real credential to scripts/check_secrets.py.
FAKE_KEY = "sk-proj-fake1234"


def test_redacts_api_keys_bearer_tokens_and_db_passwords():
    text = (
        f"key={FAKE_KEY} Authorization: Bearer abc.def.ghi "
        "postgresql+psycopg://app:supersecret@db:5432/knowledge api_key=hunter2"
    )
    cleaned = redact(text)
    assert FAKE_KEY not in cleaned
    assert "abc.def.ghi" not in cleaned
    assert "supersecret" not in cleaned
    assert "hunter2" not in cleaned
    assert "postgresql+psycopg://app:[REDACTED]@db:5432/knowledge" in cleaned


def test_json_formatter_redacts_extra_fields():
    record = logging.makeLogRecord({"msg": "provider call", "levelname": "INFO", "name": "t", "detail": FAKE_KEY})
    payload = json.loads(JsonFormatter().format(record))
    assert payload["msg"] == "provider call"
    assert FAKE_KEY not in payload["detail"]
