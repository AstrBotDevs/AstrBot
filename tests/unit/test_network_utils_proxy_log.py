import httpx
import pytest

from astrbot.core.utils import network_utils

PROXY_URL = "http://127.0.0.1:48038"


@pytest.fixture
def captured(monkeypatch):
    messages = []
    monkeypatch.setattr(network_utils.logger, "error", messages.append)
    for name in (
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
    ):
        monkeypatch.delenv(name, raising=False)
    return messages


def test_log_connection_failure_names_proxy_source_without_address(captured):
    failure = httpx.ConnectError("All connection attempts failed")

    network_utils.log_connection_failure("Demo", failure, proxy=PROXY_URL)

    assert "A proxy is configured for this provider" in captured[0]
    assert "127.0.0.1" not in captured[0]


def test_log_connection_failure_does_not_claim_environment_proxy_was_used(
    captured, monkeypatch
):
    monkeypatch.setenv("http_proxy", PROXY_URL)
    failure = httpx.ConnectError("All connection attempts failed")

    network_utils.log_connection_failure("Demo", failure)

    assert "Environment proxy variables are set" in captured[0]
    assert "127.0.0.1" not in captured[0]
    assert "used" not in captured[0].lower()


@pytest.mark.parametrize("name", ["HTTP_PROXY", "ALL_PROXY"])
def test_log_connection_failure_detects_proxy_variable_variants(
    captured, monkeypatch, name
):
    monkeypatch.setenv(name, PROXY_URL)

    network_utils.log_connection_failure(
        "Demo", httpx.ConnectError("All connection attempts failed")
    )

    assert "Environment proxy variables are set" in captured[0]


def test_log_connection_failure_ignores_empty_http_proxy(captured, monkeypatch):
    monkeypatch.setenv("http_proxy", "")
    monkeypatch.setenv("https_proxy", PROXY_URL)

    network_utils.log_connection_failure(
        "Demo", httpx.ConnectError("All connection attempts failed")
    )

    assert "Environment proxy variables are set" in captured[0]


def test_log_connection_failure_redacts_proxy_url_in_error(captured):
    failure = httpx.ProxyError(f"Unable to connect through {PROXY_URL}")

    network_utils.log_connection_failure("Demo", failure, proxy=PROXY_URL)

    assert "127.0.0.1" not in captured[0]
    assert "<redacted>" in captured[0]


def test_log_connection_failure_without_proxy(captured):
    network_utils.log_connection_failure(
        "Demo", httpx.ConnectError("All connection attempts failed")
    )

    assert "Network connection failed" in captured[0]
    assert "proxy" not in captured[0].lower()
