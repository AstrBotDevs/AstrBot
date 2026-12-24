"""Regression tests for API-key redaction in log and error text."""

from astrbot.core.utils.error_redaction import redact_sensitive_text, safe_error


def test_redacts_modern_openai_and_anthropic_api_keys():
    keys = (
        "sk-abcdefghijklmnopqrstuvwxyz",
        "sk-proj-abcdefghijklmnopqrstuvwxyz123456",
        "sk-ant-api03-abcdefghijklmnopqrstuvwxyz",
    )
    for key in keys:
        redacted = redact_sensitive_text(f"request failed with key {key}")
        assert key not in redacted
        assert "[REDACTED]" in redacted


def test_redacts_bearer_tokens_in_and_after_query_values():
    message = safe_error("", "api_key=Bearer first-secret&key=value\nBearer second-secret")
    assert "first-secret" not in message
    assert "second-secret" not in message
    assert "\nBearer [REDACTED]" in message


def test_short_sk_prefix_is_not_treated_as_a_secret():
    text = "sk-abc is a short token"
    assert redact_sensitive_text(text) == text


def test_safe_error_redacts_modern_api_keys():
    key = "sk-proj-abcdefghijklmnopqrstuvwxyz123456"
    message = safe_error("provider error: ", RuntimeError(f"rejected key {key}"))
    assert key not in message
    assert message.startswith("provider error: ")
