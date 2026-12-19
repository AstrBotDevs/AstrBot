"""Tests for dashboard forwarded client IP resolution and access logging."""

from types import SimpleNamespace

import pytest
from hypercorn.logging import AccessLogAtoms
from starlette.datastructures import Headers

from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.dashboard import server as dashboard_server
from astrbot.dashboard.server import (
    AstrBotDashboard,
    _cached_trusted_networks,
    _DashboardHyperConfig,
    _ProxyAwareHypercornLogger,
    _resolve_client_ip,
)

_LOOPBACK_PROXIES = ["127.0.0.0/8", "::1/128"]


@pytest.fixture(autouse=True)
def _clear_trusted_network_cache():
    _cached_trusted_networks.cache_clear()
    yield
    _cached_trusted_networks.cache_clear()


def _dashboard_config(
    *,
    trust: object = True,
    proxies: object = _LOOPBACK_PROXIES,
) -> dict:
    return {"trust_proxy_headers": trust, "trusted_proxies": proxies}


@pytest.mark.parametrize(
    ("peer", "headers", "dashboard_config", "expected"),
    [
        # A direct client outside trusted_proxies cannot choose its bucket key.
        (
            "203.0.113.9",
            {"X-Forwarded-For": "198.51.100.1"},
            _dashboard_config(proxies=["10.0.0.0/8"]),
            "203.0.113.9",
        ),
        # A trusted proxy's X-Forwarded-For supplies the client address.
        (
            "127.0.0.1",
            {"X-Forwarded-For": "198.51.100.1"},
            _dashboard_config(),
            "198.51.100.1",
        ),
        # Client-supplied entries left of the trusted hop are ignored.
        (
            "127.0.0.1",
            {"X-Forwarded-For": "6.6.6.6, 198.51.100.7, 127.0.0.1"},
            _dashboard_config(),
            "198.51.100.7",
        ),
        # A chain containing only trusted proxies cannot identify the client.
        (
            "127.0.0.1",
            {"X-Forwarded-For": "127.0.0.5"},
            _dashboard_config(),
            "127.0.0.1",
        ),
        # X-Real-IP does not override an all-trusted X-Forwarded-For chain.
        (
            "127.0.0.1",
            {"X-Forwarded-For": "127.0.0.5", "X-Real-IP": "198.51.100.8"},
            _dashboard_config(),
            "127.0.0.1",
        ),
        # An unparsable hop fails closed.
        (
            "127.0.0.1",
            {"X-Forwarded-For": "6.6.6.6, 1.2.3.4:80"},
            _dashboard_config(),
            "127.0.0.1",
        ),
        # A proxy that only sends X-Real-IP still resolves the client.
        (
            "127.0.0.1",
            {"X-Real-IP": "198.51.100.8"},
            _dashboard_config(),
            "198.51.100.8",
        ),
        # X-Forwarded-For wins over X-Real-IP when both are valid.
        (
            "127.0.0.1",
            {"X-Forwarded-For": "198.51.100.30", "X-Real-IP": "203.0.113.30"},
            _dashboard_config(),
            "198.51.100.30",
        ),
        # Garbage headers fall back to the peer.
        (
            "127.0.0.1",
            {"X-Forwarded-For": "unknown, not-an-ip"},
            _dashboard_config(),
            "127.0.0.1",
        ),
        (
            "127.0.0.1",
            {"X-Real-IP": "not-an-ip"},
            _dashboard_config(),
            "127.0.0.1",
        ),
        # Empty trusted_proxies trusts no proxy at all (fail-closed).
        (
            "127.0.0.1",
            {"X-Forwarded-For": "198.51.100.1"},
            _dashboard_config(proxies=[]),
            "127.0.0.1",
        ),
        # A malformed trusted_proxies value is ignored (fail-closed).
        (
            "127.0.0.1",
            {"X-Forwarded-For": "198.51.100.1"},
            _dashboard_config(proxies="127.0.0.0/8"),
            "127.0.0.1",
        ),
        # Invalid CIDRs are ignored while valid entries keep working.
        (
            "127.0.0.1",
            {"X-Forwarded-For": "198.51.100.1"},
            _dashboard_config(proxies=["127.0.0.1/32", "bad-cidr"]),
            "198.51.100.1",
        ),
        # Hand-edited CIDRs with host bits must not expand to a whole subnet.
        (
            "192.0.2.17",
            {"X-Forwarded-For": "198.51.100.1"},
            _dashboard_config(proxies=["192.0.2.17/24"]),
            "192.0.2.17",
        ),
        # IPv4-mapped IPv6 peers match IPv4 CIDRs after normalization.
        (
            "::ffff:127.0.0.1",
            {"X-Forwarded-For": "198.51.100.9"},
            _dashboard_config(),
            "198.51.100.9",
        ),
        (
            "::ffff:203.0.113.10",
            {"X-Forwarded-For": "198.51.100.10"},
            _dashboard_config(),
            "203.0.113.10",
        ),
        # IPv6 loopback and explicitly trusted ULA proxies.
        (
            "::1",
            {"X-Forwarded-For": "2001:db8::1"},
            _dashboard_config(),
            "2001:db8::1",
        ),
        (
            "fd00::1",
            {"X-Forwarded-For": "198.51.100.11"},
            _dashboard_config(proxies=["fc00::/7"]),
            "198.51.100.11",
        ),
        # Without trust_proxy_headers, headers are ignored.
        (
            "127.0.0.1",
            {"X-Forwarded-For": "198.51.100.1"},
            _dashboard_config(trust=False),
            "127.0.0.1",
        ),
        # Non-boolean trust flags must not enable forwarded-header trust.
        (
            "127.0.0.1",
            {"X-Forwarded-For": "198.51.100.1"},
            _dashboard_config(trust="true"),
            "127.0.0.1",
        ),
        (
            "127.0.0.1",
            {"X-Forwarded-For": "198.51.100.1"},
            _dashboard_config(trust=1),
            "127.0.0.1",
        ),
        # A present-but-empty X-Forwarded-For must not fall back to X-Real-IP.
        (
            "127.0.0.1",
            {"X-Forwarded-For": "", "X-Real-IP": "198.51.100.20"},
            _dashboard_config(),
            "127.0.0.1",
        ),
        (
            "127.0.0.1",
            Headers(
                raw=[
                    (b"x-forwarded-for", b""),
                    (b"x-real-ip", b"198.51.100.20"),
                ]
            ),
            _dashboard_config(),
            "127.0.0.1",
        ),
        (
            "127.0.0.1",
            {"X-Forwarded-For": "", "X-Real-IP": "198.51.100.20"},
            _dashboard_config(trust=False),
            "127.0.0.1",
        ),
        # A present-but-empty X-Real-IP falls back to the peer.
        ("127.0.0.1", {"X-Real-IP": ""}, _dashboard_config(), "127.0.0.1"),
        # Repeated X-Forwarded-For header lines are joined in order.
        (
            "127.0.0.1",
            Headers(
                raw=[
                    (b"x-forwarded-for", b"6.6.6.6"),
                    (b"x-forwarded-for", b"198.51.100.12"),
                ]
            ),
            _dashboard_config(),
            "198.51.100.12",
        ),
        # An empty final line must not promote an earlier address.
        (
            "127.0.0.1",
            Headers(
                raw=[
                    (b"x-forwarded-for", b"198.51.100.12"),
                    (b"x-forwarded-for", b"  "),
                ]
            ),
            _dashboard_config(),
            "127.0.0.1",
        ),
        # Missing headers keep the peer.
        ("127.0.0.1", {}, _dashboard_config(), "127.0.0.1"),
    ],
)
def test_resolve_client_ip(peer, headers, dashboard_config, expected):
    """Forwarded headers are only honoured for explicitly trusted peers."""
    assert _resolve_client_ip(peer, headers, dashboard_config) == expected


def test_default_dashboard_config_fails_closed():
    """Default settings trust no proxy implicitly, even if the switch is on."""
    headers = {"X-Forwarded-For": "198.51.100.1", "X-Real-IP": "198.51.100.2"}
    defaults = DEFAULT_CONFIG["dashboard"]
    for peer in ("127.0.0.1", "172.17.0.1", "fd00::1"):
        assert _resolve_client_ip(peer, headers, defaults) == peer

    switch_only = {**defaults, "trust_proxy_headers": True}
    for peer in ("127.0.0.1", "172.17.0.1", "fd00::1"):
        assert _resolve_client_ip(peer, headers, switch_only) == peer


class _Request:
    def __init__(self, peer: str, headers):
        self.client = SimpleNamespace(host=peer)
        self.headers = headers


def _make_dashboard(dashboard_config: dict) -> AstrBotDashboard:
    server = AstrBotDashboard.__new__(AstrBotDashboard)
    server.config = {"dashboard": dashboard_config}
    server._client_ip_warnings = set()
    return server


def _capture_warnings(monkeypatch) -> list[str]:
    messages: list[str] = []

    def capture(message, *args):
        messages.append(message % args if args else str(message))

    monkeypatch.setattr(dashboard_server.logger, "warning", capture)
    return messages


def test_warns_once_when_trust_disabled_but_forwarded_headers_present(monkeypatch):
    """Forwarded headers without trust get one diagnostic hint."""
    messages = _capture_warnings(monkeypatch)
    server = _make_dashboard(_dashboard_config(trust=False))
    request = _Request("127.0.0.1", {"X-Forwarded-For": "198.51.100.60"})
    for _ in range(3):
        assert server._get_request_client_ip(request) == "127.0.0.1"
    hints = [m for m in messages if "trust_proxy_headers is disabled" in m]
    assert len(hints) == 1, hints


def test_warns_once_when_peer_is_not_in_trusted_proxies(monkeypatch):
    """A peer missing from trusted_proxies gets one diagnostic hint."""
    messages = _capture_warnings(monkeypatch)
    server = _make_dashboard(_dashboard_config(proxies=["10.0.0.0/8"]))
    request = _Request("127.0.0.1", {"X-Forwarded-For": "198.51.100.61"})
    for _ in range(3):
        assert server._get_request_client_ip(request) == "127.0.0.1"
    hints = [m for m in messages if "not in dashboard.trusted_proxies" in m]
    assert len(hints) == 1, hints


def test_warns_once_when_trust_enabled_without_trusted_proxies(monkeypatch):
    """Enabling trust with an empty proxy list is reported once."""
    messages = _capture_warnings(monkeypatch)
    server = _make_dashboard(_dashboard_config(proxies=[]))
    request = _Request("127.0.0.1", {"X-Forwarded-For": "198.51.100.62"})
    for _ in range(3):
        assert server._get_request_client_ip(request) == "127.0.0.1"
    hints = [m for m in messages if "no valid CIDR entries" in m]
    assert len(hints) == 1, hints


def test_warns_when_trusted_proxy_sends_malformed_forwarded_for(monkeypatch):
    """A malformed XFF from a trusted peer is reported, not silently ignored."""
    messages = _capture_warnings(monkeypatch)
    server = _make_dashboard(_dashboard_config())
    request = _Request(
        "127.0.0.1",
        {"X-Forwarded-For": "1.2.3.4:80", "X-Real-IP": "198.51.100.63"},
    )
    for _ in range(3):
        assert server._get_request_client_ip(request) == "127.0.0.1"
    hints = [m for m in messages if "malformed X-Forwarded-For" in m]
    assert len(hints) == 1, hints
    assert "1.2.3.4:80" in hints[0]


def test_warns_when_trusted_proxy_sends_empty_forwarded_for(monkeypatch):
    """An empty XFF from a trusted peer is reported and does not use X-Real-IP."""
    messages = _capture_warnings(monkeypatch)
    server = _make_dashboard(_dashboard_config())
    request = _Request(
        "127.0.0.1",
        Headers(
            raw=[
                (b"x-forwarded-for", b""),
                (b"x-real-ip", b"198.51.100.64"),
            ]
        ),
    )
    for _ in range(3):
        assert server._get_request_client_ip(request) == "127.0.0.1"
    hints = [m for m in messages if "empty X-Forwarded-For" in m]
    assert len(hints) == 1, hints


def test_warns_when_trusted_forwarded_chain_cannot_identify_client(monkeypatch):
    """A chain of only trusted proxies is reported once."""
    messages = _capture_warnings(monkeypatch)
    server = _make_dashboard(_dashboard_config())
    request = _Request("127.0.0.1", {"X-Forwarded-For": "127.0.0.5"})
    for _ in range(3):
        assert server._get_request_client_ip(request) == "127.0.0.1"
    hints = [m for m in messages if "contains only trusted proxy addresses" in m]
    assert len(hints) == 1, hints


def test_invalid_trusted_proxy_cidr_warns_once(monkeypatch):
    """Invalid CIDRs are reported once, not on every rate-limited request."""
    messages = _capture_warnings(monkeypatch)
    config = _dashboard_config(proxies=["127.0.0.1/32", "10.9.9.9/33-not-a-network"])
    for _ in range(3):
        assert (
            _resolve_client_ip(
                "127.0.0.1", {"X-Forwarded-For": "198.51.100.50"}, config
            )
            == "198.51.100.50"
        )
    warnings = [m for m in messages if "ignoring invalid CIDR" in m]
    assert len(warnings) == 1, warnings


def _make_logger(provider) -> _ProxyAwareHypercornLogger:
    config = _DashboardHyperConfig()
    config.accesslog = None
    config.errorlog = None
    config.dashboard_config_provider = provider
    return _ProxyAwareHypercornLogger(config)


def _scope(peer: str, headers: list[tuple[bytes, bytes]]) -> dict:
    return {
        "type": "http",
        "scheme": "https",
        "method": "GET",
        "path": "/",
        "query_string": b"",
        "client": (peer, 45678),
        "headers": headers,
    }


def test_proxy_aware_logger_applies_runtime_trust_toggle():
    """The access-log client IP follows config changes without a restart."""
    config = _dashboard_config(trust=False)
    logger = _make_logger(lambda: config)
    scope = _scope(
        "127.0.0.1",
        [
            (b"x-forwarded-for", b"6.6.6.6, 198.51.100.13, 127.0.0.1"),
            (b"x-real-ip", b"203.0.113.11"),
        ],
    )

    native_host = AccessLogAtoms(scope, None, 0.1)["h"]
    assert logger.atoms(scope, None, 0.1)["h"] == native_host
    config["trust_proxy_headers"] = True
    assert logger.atoms(scope, None, 0.1)["h"] == "198.51.100.13"
    config["trust_proxy_headers"] = False
    assert logger.atoms(scope, None, 0.1)["h"] == native_host


def test_proxy_aware_logger_instances_are_isolated():
    """Each logger resolves against the config supplied to its own instance."""
    trusted_config = _dashboard_config()
    untrusted_config = _dashboard_config(trust=False)
    trusted_logger = _make_logger(lambda: trusted_config)
    untrusted_logger = _make_logger(lambda: untrusted_config)
    scope = _scope("127.0.0.1", [(b"x-forwarded-for", b"198.51.100.14")])

    assert trusted_logger.atoms(scope, None, 0.1)["h"] == "198.51.100.14"
    assert (
        untrusted_logger.atoms(scope, None, 0.1)["h"]
        == AccessLogAtoms(scope, None, 0.1)["h"]
    )


def test_proxy_aware_logger_keeps_xff_presence_semantics():
    """An empty XFF line in the raw scope must not fall back to X-Real-IP."""
    logger = _make_logger(_dashboard_config)
    scope = _scope(
        "127.0.0.1",
        [
            (b"x-forwarded-for", b""),
            (b"x-real-ip", b"198.51.100.15"),
        ],
    )

    assert logger.atoms(scope, None, 0.1)["h"] == "127.0.0.1"


def test_proxy_aware_logger_joins_repeated_forwarded_for_lines():
    """Repeated header lines are joined, matching the rate-limit path."""
    logger = _make_logger(_dashboard_config)
    scope = _scope(
        "127.0.0.1",
        [
            (b"x-forwarded-for", b"6.6.6.6"),
            (b"x-forwarded-for", b"198.51.100.16"),
        ],
    )

    assert logger.atoms(scope, None, 0.1)["h"] == "198.51.100.16"


def test_proxy_aware_logger_ignores_forged_headers_from_direct_client():
    """A direct client cannot choose the host written to the access log."""
    logger = _make_logger(_dashboard_config)
    scope = _scope("203.0.113.12", [(b"x-forwarded-for", b"1.2.3.4")])

    assert logger.atoms(scope, None, 0.1)["h"] == "203.0.113.12"
