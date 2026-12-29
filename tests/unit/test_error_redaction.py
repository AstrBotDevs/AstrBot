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
    message = safe_error(
        "", "api_key=Bearer first-secret&key=value\nBearer second-secret"
    )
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


def test_redacts_header_style_secret_fields():
    for text in (
        "x-api-key: VALUEONE",
        "api_key: VALUETWO",
        "Authorization: Basic VALUETHREE",
    ):
        redacted = redact_sensitive_text(text)
        assert "VALUE" not in redacted
        assert "[REDACTED]" in redacted


def test_redacts_url_userinfo_and_numeric_json_secret():
    redacted = redact_sensitive_text(
        'POST https://user:VALUEFOUR@example.com/v1 {"api_key": 123456789}'
    )
    assert "VALUEFOUR" not in redacted
    assert "123456789" not in redacted


def test_redacts_json_secret_with_escaped_quote():
    redacted = redact_sensitive_text(r'{"password": "head\"VALUEFIVE"}')
    assert "VALUEFIVE" not in redacted


def test_redacts_entire_url_userinfo():
    for text in (
        "POST https://VALUEONE@example.com/v1",
        "POST https://:VALUETWO@example.com/v1",
        "POST https://user:VALUETHREE@example.com/v1",
    ):
        redacted = redact_sensitive_text(text)
        assert "VALUE" not in redacted
        assert "user" not in redacted
        assert "@example.com" in redacted


def test_redacts_numeric_json_secret_with_exponent():
    for text in ('{"api_key": 123456e789}', '{"api_key": -1.23E-45}'):
        redacted = redact_sensitive_text(text)
        assert "789" not in redacted
        assert "45" not in redacted
        assert "[REDACTED]" in redacted


def test_redacts_serialized_header_fields():
    for text in (
        '{"x-api-key": "VALUEONE"}',
        "{'x-api-key': 'VALUETWO'}",
        '{"Authorization": "Basic VALUETHREE"}',
        "{'Authorization': 'ApiKey VALUEFOUR'}",
    ):
        redacted = redact_sensitive_text(text)
        assert "VALUE" not in redacted
        assert "[REDACTED]" in redacted


def test_redacts_header_values_with_whitespace():
    for text in (
        'x-api-key: "VALUE ONE"',
        "x-api-key: 'VALUE TWO'",
        "x-api-key: VALUE THREE",
    ):
        redacted = redact_sensitive_text(text)
        assert "VALUE" not in redacted
        assert "ONE" not in redacted
        assert "TWO" not in redacted
        assert "THREE" not in redacted


def test_redacts_apikey_authorization_header():
    redacted = redact_sensitive_text("Authorization: ApiKey VALUEONE")
    assert "VALUEONE" not in redacted
    assert "[REDACTED]" in redacted
