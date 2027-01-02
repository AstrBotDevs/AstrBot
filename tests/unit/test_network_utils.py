import ssl
from unittest.mock import MagicMock

import pytest

from astrbot.core.utils import network_utils


def test_connection_error_stops_at_repeated_cause() -> None:
    original = ValueError("invalid response")
    wrapper = RuntimeError("provider failed")
    wrapper.__cause__ = original
    original.__cause__ = wrapper

    assert not network_utils.is_connection_error(wrapper)

    original.__cause__ = TimeoutError()
    assert network_utils.is_connection_error(wrapper)


def test_connection_failure_reports_proxy_settings_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages: list[str] = []
    monkeypatch.setattr(network_utils.logger, "error", messages.append)
    proxy = "http://alice:secret@proxy.example:8080"
    monkeypatch.setenv("http_proxy", proxy)
    monkeypatch.setenv("no_proxy", "api.example")

    network_utils.log_connection_failure(
        "Demo", OSError("http://proxy.example:8080 connection refused")
    )
    network_utils.log_connection_failure(
        "Demo", OSError(f"cannot reach {proxy}"), proxy
    )

    environment, explicit = messages
    assert "Proxy environment variables set" in environment
    assert "HTTP_PROXY" in environment and "NO_PROXY" in environment
    assert "connection refused" in environment
    assert "Provider proxy configured" in explicit
    assert "OSError" in explicit and "cannot reach" in explicit
    for sensitive in ("alice", "secret", "proxy.example", "8080"):
        assert sensitive not in environment + explicit


def test_create_proxy_client_reuses_shared_ssl_context(
    monkeypatch: pytest.MonkeyPatch,
):
    captured_calls: list[dict] = []
    headers = {"X-Test-Header": "value"}

    class _FakeAsyncClient:
        def __init__(self, **kwargs):
            captured_calls.append(kwargs)

    monkeypatch.setattr(network_utils.httpx, "AsyncClient", _FakeAsyncClient)

    network_utils.create_proxy_client("OpenAI")
    network_utils.create_proxy_client("OpenAI", proxy="http://127.0.0.1:7890")
    network_utils.create_proxy_client("OpenAI", headers=headers)
    network_utils.create_proxy_client("OpenAI", proxy="")

    assert len(captured_calls) == 4
    assert "proxy" not in captured_calls[0]
    assert captured_calls[1]["proxy"] == "http://127.0.0.1:7890"
    assert captured_calls[2]["headers"] is headers
    assert "proxy" not in captured_calls[3]
    assert isinstance(captured_calls[0]["verify"], ssl.SSLContext)
    assert captured_calls[0]["verify"] is captured_calls[1]["verify"]
    assert captured_calls[1]["verify"] is captured_calls[2]["verify"]
    assert captured_calls[2]["verify"] is captured_calls[3]["verify"]


def test_create_proxy_client_allows_verify_override(
    monkeypatch: pytest.MonkeyPatch,
):
    captured_calls: list[dict] = []
    custom_verify = ssl.create_default_context()

    class _FakeAsyncClient:
        def __init__(self, **kwargs):
            captured_calls.append(kwargs)

    monkeypatch.setattr(network_utils.httpx, "AsyncClient", _FakeAsyncClient)

    network_utils.create_proxy_client("OpenAI", verify=custom_verify)

    assert len(captured_calls) == 1
    assert captured_calls[0]["verify"] is custom_verify


def test_create_proxy_client_does_not_log_proxy_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages: list[str] = []
    monkeypatch.setattr(network_utils.logger, "info", messages.append)
    monkeypatch.setattr(network_utils.httpx, "AsyncClient", MagicMock())

    network_utils.create_proxy_client(
        "OpenAI", proxy="http://alice:secret@proxy.example:8080"
    )

    assert len(messages) == 1
    assert "OpenAI" in messages[0] and "proxy" in messages[0].lower()
    for sensitive in ("alice", "secret", "proxy.example", "8080"):
        assert sensitive not in messages[0]
