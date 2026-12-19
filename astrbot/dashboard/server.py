import asyncio
import functools
import ipaddress
import mimetypes
import os
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast

import jwt
import psutil
from fastapi import Request
from fastapi.responses import JSONResponse
from hypercorn.asyncio import serve
from hypercorn.config import Config as HyperConfig
from hypercorn.logging import AccessLogAtoms
from hypercorn.logging import Logger as HypercornLogger

from astrbot.core import LogManager, logger
from astrbot.core.config.default import VERSION
from astrbot.core.core_lifecycle import AstrBotCoreLifecycle
from astrbot.core.dashboard_assets import resolve_dashboard_dist
from astrbot.core.db import BaseDatabase
from astrbot.core.utils.io import get_local_ip_addresses
from astrbot.dashboard.asgi_runtime import (
    DashboardRequestState,
    FastAPIAppAdapter,
)
from astrbot.dashboard.responses import error
from astrbot.dashboard.services.backup_service import CHUNK_SIZE
from astrbot.dashboard.services.chat_service import MAX_UPLOAD_FILE_SIZE_BYTES
from astrbot.dashboard.services.config_service import MAX_FILE_BYTES

from .api.app import create_dashboard_asgi_app
from .plugin_page_auth import PluginPageAuth
from .services.auth_service import DASHBOARD_JWT_COOKIE_NAME

try:  # Mirror starlette.requests so media type detection matches the parser.
    from python_multipart.multipart import parse_options_header
except ImportError:  # pragma: no cover
    try:
        from multipart.multipart import parse_options_header
    except ImportError:
        parse_options_header = None

if os.name == "nt":
    # Windows 的 mimetypes 会把 .svg 映射成非标准的 image/svg,这里强制覆盖为标准类型
    mimetypes.add_type("image/svg+xml", ".svg", strict=True)

# Multipart framing (boundaries, part headers) rides on top of the file
# payload, so whole-file upload routes get slack beyond the file size limit;
# otherwise a file exactly at the limit would be rejected with 413.
_MULTIPART_OVERHEAD_BYTES = 1024 * 1024

# Per-route request body limits overriding the default MAX_CONTENT_LENGTH.
# More specific prefixes must come first. Routes not listed here fall back
# to the default; requests without a Content-Length header pass through and
# are bounded by the per-endpoint max_bytes checks at save time.
_BODY_LIMIT_OVERRIDES: tuple[tuple[str, int], ...] = (
    ("/api/v1/backups/upload/chunk", CHUNK_SIZE * 2),
    ("/api/backup/upload/chunk", CHUNK_SIZE * 2),
    ("/api/v1/files/upload/chunk", CHUNK_SIZE * 2),
    ("/api/v1/files", MAX_UPLOAD_FILE_SIZE_BYTES + _MULTIPART_OVERHEAD_BYTES),
    (
        "/api/chat/post_file",
        MAX_UPLOAD_FILE_SIZE_BYTES + _MULTIPART_OVERHEAD_BYTES,
    ),
    ("/api/v1/plugins/config-files", MAX_FILE_BYTES + _MULTIPART_OVERHEAD_BYTES),
    (
        "/api/v1/knowledge-bases/",
        MAX_UPLOAD_FILE_SIZE_BYTES + _MULTIPART_OVERHEAD_BYTES,
    ),
)


# Methods with request-body semantics; the 411 stopgap only applies to
# these, since form parsing (and its disk spooling) cannot trigger
# for body-less methods like GET.
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


def _check_body_limit(
    path: str,
    content_length: int | None,
    content_type: str,
    *,
    method: str = "POST",
    default_limit: int,
) -> tuple[int, str] | None:
    """Decide whether an /api request body must be rejected up front.

    Returns:
        A (status_code, message) rejection, or None to pass through.

    Note:
        The 411 rule is a stopgap scoped to multipart uploads on methods
        with body semantics: their form parsing spools large bodies to
        disk before any per-file size check can run, so they must declare
        a length that can be bounded before parsing. Body-less methods
        (GET etc.) never trigger form parsing and pass even with a bogus
        multipart Content-Type header. Other lengthless bodies are still
        bounded only at save time; closing that gap fully requires
        counting bytes as they arrive, which is out of scope here.
    """
    if not path.startswith("/api"):
        return None
    if content_length is None:
        if method not in _BODY_METHODS:
            return None
        # Identify the media type by the same rule the form parser uses:
        # parse_options_header strips surrounding whitespace, so a leading-
        # space Content-Type that startswith() would miss is still caught.
        media_type = (
            parse_options_header(content_type)[0] if parse_options_header else b""
        )
        if media_type == b"multipart/form-data":
            return 411, "Content-Length header is required for uploads"
        return None
    limit = default_limit
    for prefix, route_limit in _BODY_LIMIT_OVERRIDES:
        if path.startswith(prefix):
            limit = route_limit
            break
    if content_length > limit:
        return 413, f"Request body exceeds the {limit} bytes limit"
    return None


_RATE_LIMITED_ENDPOINTS: frozenset = frozenset(
    {
        "/api/config/astrbot/update",
        "/api/auth/totp/setup",
        "/api/v1/auth/totp/setup",
        "/api/auth/login",
        "/api/v1/auth/login",
        "/api/v1/auth/desktop-session",
    }
)


class _AuthRateLimiter:
    def __init__(self, capacity: int, refill_rate: float):
        self.capacity = capacity
        self.refill_rate = refill_rate
        self.tokens = float(capacity)
        self.last_refill = time.monotonic()
        self.last_accessed = time.monotonic()
        self.lock = asyncio.Lock()

    async def acquire(self) -> bool:
        async with self.lock:
            now = time.monotonic()
            elapsed = now - self.last_refill
            self.tokens = min(self.capacity, self.tokens + elapsed * self.refill_rate)
            self.last_refill = now
            self.last_accessed = now
            if self.tokens >= 1:
                self.tokens -= 1
                return True
            return False


class _RateLimiterRegistry:
    """Per-IP token-bucket rate limiter registry. Idle entries expire after 1 hour."""

    _ENTRY_TTL: float = 3600.0
    _INTERVAL: float = 1800.0

    def __init__(self) -> None:
        self._limiters: dict[str, _AuthRateLimiter] = {}
        self._last_eviction = time.monotonic()

    def get_or_create(
        self, key: str, capacity: int, refill_rate: float
    ) -> _AuthRateLimiter:
        self._evict_expired()
        limiter = self._limiters.get(key)
        if limiter is None:
            limiter = _AuthRateLimiter(capacity=capacity, refill_rate=refill_rate)
            self._limiters[key] = limiter
        return limiter

    def _evict_expired(self) -> None:
        now = time.monotonic()
        if now - self._last_eviction < self._INTERVAL:
            return
        self._last_eviction = now
        cutoff = now - self._ENTRY_TTL
        stale = [k for k, v in self._limiters.items() if v.last_accessed < cutoff]
        for k in stale:
            del self._limiters[k]

    def clear(self) -> None:
        self._limiters.clear()

    def __len__(self) -> int:
        return len(self._limiters)

    def __contains__(self, key: str) -> bool:
        return key in self._limiters


class _AddrWithPort(Protocol):
    port: int


APP: FastAPIAppAdapter | None = None


def _parse_env_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_ip(value: object) -> str | None:
    """Return a canonical IP string for the given value, or None when invalid.

    IPv4-mapped IPv6 addresses (``::ffff:1.2.3.4``) are normalized to IPv4 so that
    they match IPv4 CIDRs such as ``127.0.0.0/8`` in ``trusted_proxies``.
    """
    text = str(value or "").strip()
    if not text or text.lower() == "unknown":
        return None
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return str(ip)


def _header_lines(headers: object, name: str) -> list[str] | None:
    """Return all lines for a header, or None when the header is absent.

    HTTP allows a header to appear multiple times (RFC 9110); some proxies
    (e.g. HAProxy ``option forwardfor``) append ``X-Forwarded-For`` as a new
    header line instead of extending the existing one. Reading only the first
    line would drop the values written by the trusted proxy. An absent header
    and a header present with an empty value are kept distinct, because an
    empty ``X-Forwarded-For`` must not fall back to client-controlled
    ``X-Real-IP``.
    """
    getlist = getattr(headers, "getlist", None)
    if callable(getlist):
        values = getlist(name)
        if values:
            return [str(value) for value in values]
        return None
    items = getattr(headers, "items", None)
    if callable(items):
        wanted = name.lower()
        values = [str(value) for key, value in items() if str(key).lower() == wanted]
        if values:
            return values
    getter = getattr(headers, "get", None)
    if callable(getter):
        value = getter(name)
        if value is not None:
            return [str(value)]
    return None


def _header_value(headers: object, name: str) -> str:
    """Join repeated header lines, trimming and dropping empty lines."""
    lines = _header_lines(headers, name)
    if not lines:
        return ""
    return ", ".join(value.strip() for value in lines if value.strip())


@functools.lru_cache(maxsize=8)
def _cached_trusted_networks(
    raw_items: tuple[str, ...],
) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """Parse and cache a tuple of CIDR strings; invalid entries warn once."""
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in raw_items:
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            logger.warning("dashboard.trusted_proxies: ignoring invalid CIDR %r", item)
    return tuple(networks)


def _trusted_proxy_networks(
    dashboard_config: dict,
) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """Parse the ``dashboard.trusted_proxies`` CIDR list.

    An empty, missing, or malformed list means no proxy is trusted, i.e.
    forwarded headers are never used. Non-string entries are ignored so a
    hand-edited config fails closed. Parsing is cached per CIDR tuple, so the
    list is only re-parsed when the configured value changes.
    """
    raw = dashboard_config.get("trusted_proxies")
    if not isinstance(raw, list):
        return ()
    items = tuple(
        item.strip() for item in raw if isinstance(item, str) and item.strip()
    )
    if not items:
        return ()
    return _cached_trusted_networks(items)


def _trust_proxy_headers_enabled(dashboard_config: dict) -> bool:
    """Return whether forwarded headers may be trusted at all.

    Only an explicit boolean ``True`` enables trust. A malformed persisted
    value such as the string ``"false"`` must not be treated as truthy and
    silently turn on forwarded-header trust.
    """
    return dashboard_config.get("trust_proxy_headers") is True


def _ip_in_networks(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    for network in networks:
        if ip.version == network.version and ip in network:
            return True
    return False


@dataclass(frozen=True)
class _ClientIPResolution:
    """Result of resolving a client IP, with an optional one-off hint."""

    address: str
    warning_key: str | None = None
    warning: str | None = None


def _truncate_header_value(value: str, limit: int = 160) -> str:
    """Bound untrusted header text included in log messages."""
    if len(value) <= limit:
        return value
    return f"{value[:limit]}..."


def _resolve_client_ip_details(
    peer: object,
    headers: object,
    dashboard_config: dict,
) -> _ClientIPResolution:
    """Resolve the client IP used for auth rate limiting and logging.

    Forwarded headers are honoured only when ``dashboard.trust_proxy_headers`` is
    explicitly ``True`` *and* the direct TCP peer belongs to
    ``dashboard.trusted_proxies``. Otherwise the peer address is returned, so a
    client that can reach the dashboard directly cannot rotate bucket keys by
    spoofing headers.

    ``X-Forwarded-For`` is appended from left to right by each hop, so everything
    but the right-most hops can be supplied by the client. Walking it from the
    right and skipping trusted proxies yields the nearest address a trusted hop
    actually vouched for. If any hop cannot be parsed (for example a proxy that
    writes ``ip:port``) or the header is present but empty, the chain is not
    trusted at all and the peer address is used instead of falling back to
    client-controlled values. ``X-Real-IP`` is only consulted when
    ``X-Forwarded-For`` is absent, because proxies that do not overwrite it
    would otherwise let clients supply it.
    """
    peer_ip = _parse_ip(peer)
    if peer_ip is None:
        return _ClientIPResolution("unknown")

    forwarded_for_lines = _header_lines(headers, "X-Forwarded-For")
    real_ip_lines = _header_lines(headers, "X-Real-IP")
    headers_present = forwarded_for_lines is not None or real_ip_lines is not None

    if not _trust_proxy_headers_enabled(dashboard_config):
        if not headers_present:
            return _ClientIPResolution(peer_ip)
        return _ClientIPResolution(
            peer_ip,
            warning_key="trust-disabled",
            warning=(
                "Received X-Forwarded-For/X-Real-IP but "
                "dashboard.trust_proxy_headers is disabled: every client behind a "
                "reverse proxy shares one auth rate-limit bucket. Enable it and list "
                "the proxy in dashboard.trusted_proxies when this dashboard is only "
                "reachable through a proxy."
            ),
        )

    trusted_networks = _trusted_proxy_networks(dashboard_config)
    peer_is_trusted = _ip_in_networks(ipaddress.ip_address(peer_ip), trusted_networks)
    if not peer_is_trusted:
        if not trusted_networks:
            if not headers_present:
                return _ClientIPResolution(peer_ip)
            return _ClientIPResolution(
                peer_ip,
                warning_key="no-trusted-proxies",
                warning=(
                    "dashboard.trust_proxy_headers is enabled but "
                    "dashboard.trusted_proxies is empty or has no valid CIDR "
                    "entries: forwarded headers are ignored. Add the reverse proxy "
                    "address/CIDR to dashboard.trusted_proxies."
                ),
            )
        if not headers_present:
            return _ClientIPResolution(peer_ip)
        return _ClientIPResolution(
            peer_ip,
            warning_key="untrusted-peer",
            warning=(
                f"Ignoring X-Forwarded-For/X-Real-IP from peer {peer_ip!r}: it is "
                "not in dashboard.trusted_proxies. Add the proxy address/CIDR, or "
                "disable dashboard.trust_proxy_headers when the dashboard port is "
                "directly reachable."
            ),
        )

    if forwarded_for_lines is not None:
        forwarded_for = _header_value(headers, "X-Forwarded-For")
        if not forwarded_for:
            return _ClientIPResolution(
                peer_ip,
                warning_key="malformed-forwarded-for",
                warning=(
                    f"Ignoring empty X-Forwarded-For from trusted proxy {peer_ip}: "
                    "falling back to the proxy address for auth rate limiting. "
                    "Check the proxy's forwarded-header configuration."
                ),
            )
        for hop in reversed(forwarded_for.split(",")):
            hop_ip = _parse_ip(hop)
            if hop_ip is None:
                return _ClientIPResolution(
                    peer_ip,
                    warning_key="malformed-forwarded-for",
                    warning=(
                        "Ignoring malformed X-Forwarded-For from trusted proxy "
                        f"{peer_ip}: {_truncate_header_value(forwarded_for)!r}. "
                        "Falling back to the proxy address for auth rate limiting; "
                        "check the proxy's forwarded-header configuration."
                    ),
                )
            if not _ip_in_networks(ipaddress.ip_address(hop_ip), trusted_networks):
                return _ClientIPResolution(hop_ip)
        # Every hop is a trusted proxy: the client cannot be identified.
        return _ClientIPResolution(
            peer_ip,
            warning_key="all-trusted-hops",
            warning=(
                "X-Forwarded-For from trusted proxy "
                f"{peer_ip} contains only trusted proxy addresses "
                f"({_truncate_header_value(forwarded_for)!r}); falling back to the "
                "proxy address for auth rate limiting. List only the reverse proxy "
                "addresses in dashboard.trusted_proxies."
            ),
        )

    if real_ip_lines is not None:
        real_ip_value = _header_value(headers, "X-Real-IP")
        real_ip = _parse_ip(real_ip_value)
        if real_ip is None:
            return _ClientIPResolution(
                peer_ip,
                warning_key="malformed-real-ip",
                warning=(
                    f"Ignoring malformed X-Real-IP from trusted proxy {peer_ip}: "
                    f"{_truncate_header_value(real_ip_value)!r}. "
                    "Falling back to the proxy address for auth rate limiting; check "
                    "the proxy's forwarded-header configuration."
                ),
            )
        return _ClientIPResolution(real_ip)

    return _ClientIPResolution(peer_ip)


def _resolve_client_ip(
    peer: object,
    headers: object,
    dashboard_config: dict,
) -> str:
    """Return the client IP used for auth rate limiting."""
    return _resolve_client_ip_details(peer, headers, dashboard_config).address


class _DashboardHyperConfig(HyperConfig):
    """Hypercorn config carrying the dashboard config to its logger."""

    dashboard_config_provider: Callable[[], dict] | None = None


class _ProxyAwareHypercornLogger(HypercornLogger):
    """Hypercorn logger resolving client IPs with the auth rate-limit rules."""

    _FORWARDED_HEADERS = {
        "x-forwarded-for": "X-Forwarded-For",
        "x-real-ip": "X-Real-IP",
    }

    def __init__(self, config: HyperConfig) -> None:
        provider = getattr(config, "dashboard_config_provider", None)
        self._dashboard_config_provider: Callable[[], dict] = (
            provider if callable(provider) else (lambda: {})
        )
        super().__init__(config)

    def _get_request_log_host(self, request_scope) -> str | None:
        forwarded: dict[str, list[str]] = {}
        for raw_name, raw_value in request_scope.get("headers", []):
            canonical = self._FORWARDED_HEADERS.get(raw_name.decode("latin1").lower())
            if canonical is not None:
                forwarded.setdefault(canonical, []).append(raw_value.decode("latin1"))

        # Keep the keys only for headers that were sent, so an empty
        # X-Forwarded-For is distinguishable from an absent one.
        headers = {
            key: ", ".join(value.strip() for value in values if value.strip())
            for key, values in forwarded.items()
        }
        client = request_scope.get("client")
        peer = str(client[0]) if client else ""
        dashboard_config = self._dashboard_config_provider()
        host = _resolve_client_ip(peer, headers, dashboard_config)
        return None if host == "unknown" else host

    def atoms(self, request, response, request_time):
        atoms = AccessLogAtoms(request, response, request_time)
        client_host = self._get_request_log_host(request)
        if client_host:
            atoms["h"] = client_host
        return atoms


class AstrBotDashboard:
    def __init__(
        self,
        core_lifecycle: AstrBotCoreLifecycle,
        db: BaseDatabase,
        shutdown_event: asyncio.Event,
        webui_dir: str | None = None,
    ) -> None:
        self.core_lifecycle = core_lifecycle
        self.config = core_lifecycle.astrbot_config
        # One-shot warnings for forwarded-header misconfiguration; emitting them on
        # every rate-limited request would flood the log.
        self._client_ip_warnings: set[str] = set()
        self.db = db

        dashboard_dist = resolve_dashboard_dist(webui_dir)
        self.data_path = str(dashboard_dist) if dashboard_dist else None

        self._rate_limiter_registry = _RateLimiterRegistry()
        self._init_jwt_secret()
        self.asgi_app = create_dashboard_asgi_app(
            core_lifecycle=core_lifecycle,
            db=db,
            jwt_secret=self._jwt_secret,
            static_folder=self.data_path,
        )
        self.app = FastAPIAppAdapter(self.asgi_app, static_folder=self.data_path)
        self.asgi_app.state.dashboard_app_adapter = self.app
        self.app._dashboard_server = self
        global APP
        APP = self.app
        self.app.config["MAX_CONTENT_LENGTH"] = (
            128 * 1024 * 1024
        )  # 将 Flask 允许的最大上传文件体大小设置为 128 MB

        @self.asgi_app.middleware("http")
        async def dashboard_auth_middleware(request_, call_next):
            request_.state.dashboard_g = DashboardRequestState()
            auth_response = await self.auth_middleware(request_)
            if auth_response is not None:
                return auth_response
            return await call_next(request_)

        @self.asgi_app.middleware("http")
        async def dashboard_body_limit_middleware(request_, call_next):
            # Registered after the auth middleware so it runs outermost and
            # can reject oversized bodies before any parsing happens.
            raw_length = request_.headers.get("content-length")
            try:
                content_length = int(raw_length) if raw_length else None
            except ValueError:
                content_length = None
            rejection = _check_body_limit(
                request_.url.path,
                content_length,
                request_.headers.get("content-type", ""),
                method=request_.method,
                default_limit=self.app.config["MAX_CONTENT_LENGTH"],
            )
            if rejection is not None:
                status_code, message = rejection
                return JSONResponse(error(message), status_code=status_code)
            return await call_next(request_)

        self.shutdown_event = shutdown_event

    async def auth_middleware(self, current_request: Request):
        path = current_request.url.path
        if not path.startswith("/api"):
            return None
        rate_limit_response = await self._apply_auth_rate_limit(current_request, path)
        if rate_limit_response is not None:
            return rate_limit_response
        if path.startswith("/api/v1"):
            return None

        allowed_exact_endpoints = {
            "/api/auth/login",
            "/api/auth/logout",
            "/api/auth/setup-status",
            "/api/auth/setup",
            "/api/stat/versions",
        }
        allowed_endpoint_prefixes = [
            "/api/file",
            "/api/v1/files/tokens",
            "/api/platform/webhook",
            "/api/stat/start-time",
            "/api/backup/download",  # 备份下载使用 URL 参数传递 token
        ]
        if path in allowed_exact_endpoints or any(
            path.startswith(prefix) for prefix in allowed_endpoint_prefixes
        ):
            return None
        is_plugin_page_path = PluginPageAuth.is_protected_path(path)
        dashboard_token = self._extract_dashboard_jwt(current_request)
        asset_token = (
            PluginPageAuth.extract_asset_token(current_request.query_params)
            if is_plugin_page_path
            else None
        )
        token_candidates = []
        if dashboard_token:
            token_candidates.append(dashboard_token)
        if asset_token and asset_token != dashboard_token:
            token_candidates.append(asset_token)
        if not token_candidates:
            r = JSONResponse(error("未授权"))
            r.status_code = 401
            return r

        token_errors: list[str] = []
        for token in token_candidates:
            payload, token_error = self._validate_dashboard_token(token, path)
            if payload is not None:
                current_request.state.dashboard_g.username = cast(
                    str, payload["username"]
                )
                return None
            token_errors.append(token_error)

        error_message = (
            "Token 过期"
            if token_errors and all(item == "Token 过期" for item in token_errors)
            else "Token 无效"
        )
        r = JSONResponse(error(error_message))
        r.status_code = 401
        return r

    def _validate_dashboard_token(
        self,
        token: str,
        path: str,
    ) -> tuple[dict[str, Any] | None, str]:
        """Validate a dashboard JWT or scoped plugin page asset token.

        Args:
            token: JWT value from the Authorization header, cookie, or query string.
            path: Current request path used for plugin page asset token scope checks.

        Returns:
            A tuple of the decoded payload and an error message. The payload is
            present only when the token is valid for the current request path.
        """
        try:
            payload = jwt.decode(token, self._jwt_secret, algorithms=["HS256"])
        except jwt.ExpiredSignatureError:
            return None, "Token 过期"
        except jwt.InvalidTokenError:
            return None, "Token 无效"

        if PluginPageAuth.is_asset_token(payload):
            if not PluginPageAuth.is_scope_valid(payload, path):
                return None, "Token 无效"
        elif "token_type" in payload:
            return None, "Token 无效"

        username = payload.get("username")
        if not isinstance(username, str) or not username.strip():
            return None, "Token 无效"

        return payload, ""

    async def _apply_auth_rate_limit(
        self,
        current_request: Request,
        path: str,
    ) -> JSONResponse | None:
        if (
            os.environ.get("ASTRBOT_TEST_MODE") != "true"
            and path in _RATE_LIMITED_ENDPOINTS
        ):
            rl_config = self.config.get("dashboard", {}).get("auth_rate_limit", {})
            rl_enabled = rl_config.get("enable", True)
            if rl_enabled:
                average_interval = float(rl_config.get("average_interval", 1.0))
                max_burst = int(rl_config.get("max_burst", 3))
                if average_interval <= 0:
                    average_interval = 1.0
                if max_burst <= 0:
                    max_burst = 3
                refill_rate = 1.0 / average_interval
                client_ip = self._get_request_client_ip(current_request)
                limiter = self._rate_limiter_registry.get_or_create(
                    client_ip, capacity=max_burst, refill_rate=refill_rate
                )
                if not await limiter.acquire():
                    r = JSONResponse(
                        error("验证尝试过于频繁，系统可能正在遭受暴力破解")
                    )
                    r.status_code = 429
                    return r
        return None

    def _get_request_client_ip(self, current_request) -> str:
        """Return the client IP used as the auth rate-limit bucket key.

        Resolution and diagnostic warnings are produced together so forwarded
        headers are parsed only once per request.
        """
        peer = (
            str(current_request.client.host).strip()
            if current_request.client is not None
            else ""
        )
        dashboard_config = self.config.get("dashboard", {})
        resolution = _resolve_client_ip_details(
            peer,
            current_request.headers,
            dashboard_config,
        )
        if resolution.warning_key and resolution.warning:
            if resolution.warning_key not in self._client_ip_warnings:
                self._client_ip_warnings.add(resolution.warning_key)
                logger.warning(resolution.warning)
        return resolution.address

    @staticmethod
    def _extract_dashboard_jwt(current_request: Request) -> str | None:
        auth_header = current_request.headers.get("Authorization", "").strip()
        scheme, _, credentials = auth_header.partition(" ")
        if scheme.lower() == "bearer":
            token = credentials.strip()
            if token:
                return token

        cookie_token = current_request.cookies.get(
            DASHBOARD_JWT_COOKIE_NAME,
            "",
        ).strip()
        if cookie_token:
            return cookie_token
        return None

    def check_port_in_use(self, port: int) -> bool:
        """跨平台检测端口是否被占用"""
        try:
            # 创建 IPv4 TCP Socket
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            # 设置超时时间
            sock.settimeout(2)
            result = sock.connect_ex(("127.0.0.1", port))
            sock.close()
            # result 为 0 表示端口被占用
            return result == 0
        except Exception as e:
            logger.warning(f"检查端口 {port} 时发生错误: {e!s}")
            # 如果出现异常，保守起见认为端口可能被占用
            return True

    def get_process_using_port(self, port: int) -> str:
        """获取占用端口的进程详细信息"""
        try:
            for conn in psutil.net_connections(kind="inet"):
                if cast(_AddrWithPort, conn.laddr).port == port:
                    try:
                        process = psutil.Process(conn.pid)
                        # 获取详细信息
                        proc_info = [
                            f"进程名: {process.name()}",
                            f"PID: {process.pid}",
                            f"执行路径: {process.exe()}",
                            f"工作目录: {process.cwd()}",
                            f"启动命令: {' '.join(process.cmdline())}",
                        ]
                        return "\n           ".join(proc_info)
                    except (psutil.NoSuchProcess, psutil.AccessDenied) as e:
                        return f"无法获取进程详细信息(可能需要管理员权限): {e!s}"
            return "未找到占用进程"
        except Exception as e:
            return f"获取进程信息失败: {e!s}"

    def _init_jwt_secret(self) -> None:
        if not self.config.get("dashboard", {}).get("jwt_secret", None):
            # 如果没有设置 JWT 密钥，则生成一个新的密钥
            jwt_secret = os.urandom(32).hex()
            self.config["dashboard"]["jwt_secret"] = jwt_secret
            self.config.save_config()
            logger.info("Initialized random JWT secret for dashboard.")
        self._jwt_secret = self.config["dashboard"]["jwt_secret"]

    def _build_dashboard_credentials_display(self) -> str:
        username = self.config["dashboard"].get("username", "astrbot")
        generated_password = getattr(self.config, "_generated_dashboard_password", None)
        if not generated_password:
            if self.config.get("dashboard", {}).get("password_change_required", False):
                # The initial password was generated by another process (an import,
                # --help, or an interrupted start) that never reached this banner,
                # so only its hash is left on disk. Point the user at the reset flag.
                return (
                    f"   ➜  Username: {username}\n"
                    "   ➜  Initial password unavailable; restart with --reset-password to set a new one\n"
                    "      (e.g. `uv run main.py --reset-password` or `astrbot run --reset-password`).\n"
                    " ✨✨✨\n"
                )
            return f"   ➜  Username: {username}\n ✨✨✨\n"

        credentials_display = (
            f"   ➜  Initial username: {username}\n"
            f"   ➜  Initial password: {generated_password}\n"
            "   ➜  Change it after logging in\n ✨✨✨\n"
        )
        object.__setattr__(self.config, "_generated_dashboard_password", None)
        return credentials_display

    @staticmethod
    def _resolve_dashboard_ssl_config(
        ssl_config: dict,
    ) -> tuple[bool, dict[str, str]]:
        cert_file = (
            os.environ.get("DASHBOARD_SSL_CERT")
            or os.environ.get("ASTRBOT_DASHBOARD_SSL_CERT")
            or ssl_config.get("cert_file", "")
        )
        key_file = (
            os.environ.get("DASHBOARD_SSL_KEY")
            or os.environ.get("ASTRBOT_DASHBOARD_SSL_KEY")
            or ssl_config.get("key_file", "")
        )
        ca_certs = (
            os.environ.get("DASHBOARD_SSL_CA_CERTS")
            or os.environ.get("ASTRBOT_DASHBOARD_SSL_CA_CERTS")
            or ssl_config.get("ca_certs", "")
        )

        if not cert_file or not key_file:
            logger.warning(
                "dashboard.ssl.enable is set, but cert_file or key_file is missing. SSL disabled.",
            )
            return False, {}

        cert_path = Path(cert_file).expanduser()
        key_path = Path(key_file).expanduser()
        if not cert_path.is_file():
            logger.warning(
                f"dashboard.ssl.enable is set, but cert file is missing: {cert_path}. SSL disabled.",
            )
            return False, {}
        if not key_path.is_file():
            logger.warning(
                f"dashboard.ssl.enable is set, but key file is missing: {key_path}. SSL disabled.",
            )
            return False, {}

        resolved_ssl_config = {
            "certfile": str(cert_path.resolve()),
            "keyfile": str(key_path.resolve()),
        }

        if ca_certs:
            ca_path = Path(ca_certs).expanduser()
            if not ca_path.is_file():
                logger.warning(
                    f"dashboard.ssl.enable is set, but CA cert file is missing: {ca_path}. SSL disabled.",
                )
                return False, {}
            resolved_ssl_config["ca_certs"] = str(ca_path.resolve())

        return True, resolved_ssl_config

    def run(self):
        ip_addr = []
        dashboard_config = self.core_lifecycle.astrbot_config.get("dashboard", {})
        # Environment beats config for both. Each accepts two names -- the unprefixed one first,
        # then the ASTRBOT_-prefixed one -- so DASHBOARD_HOST wins over ASTRBOT_DASHBOARD_HOST if
        # both are set. Unset everywhere, the dashboard binds 0.0.0.0:6185, i.e. every interface.
        #
        # The host chain is also read by AuthService.can_skip_default_password_auth, which only
        # allows that skip when the resolved host is 127.0.0.1, localhost or ::1. So these
        # variables decide where the dashboard listens and, indirectly, whether the default
        # password gate can be waived.
        port = (
            os.environ.get("DASHBOARD_PORT")
            or os.environ.get("ASTRBOT_DASHBOARD_PORT")
            or dashboard_config.get("port", 6185)
        )
        host = (
            os.environ.get("DASHBOARD_HOST")
            or os.environ.get("ASTRBOT_DASHBOARD_HOST")
            or dashboard_config.get("host", "0.0.0.0")
        )
        enable = dashboard_config.get("enable", True)
        ssl_config = dashboard_config.get("ssl", {})
        if not isinstance(ssl_config, dict):
            ssl_config = {}
        ssl_enable = _parse_env_bool(
            os.environ.get("DASHBOARD_SSL_ENABLE")
            or os.environ.get("ASTRBOT_DASHBOARD_SSL_ENABLE"),
            bool(ssl_config.get("enable", False)),
        )
        resolved_ssl_config: dict[str, str] = {}
        if ssl_enable:
            ssl_enable, resolved_ssl_config = self._resolve_dashboard_ssl_config(
                ssl_config,
            )
        scheme = "https" if ssl_enable else "http"

        if not enable:
            logger.info("WebUI disabled.")
            return None

        logger.info("Starting WebUI at %s://%s:%s", scheme, host, port)
        if host == "0.0.0.0":
            logger.info(
                "WebUI listens on all interfaces. Check security. Set dashboard.host in data/cmd_config.json to change it.",
            )

        if host not in ["localhost", "127.0.0.1"]:
            try:
                ip_addr = get_local_ip_addresses()
            except Exception as _:
                pass
        if isinstance(port, str):
            port = int(port)

        if self.check_port_in_use(port):
            process_info = self.get_process_using_port(port)
            logger.error(
                f"错误：端口 {port} 已被占用\n"
                f"占用信息: \n           {process_info}\n"
                f"请确保：\n"
                f"1. 没有其他 AstrBot 实例正在运行\n"
                f"2. 端口 {port} 没有被其他程序占用\n"
                f"3. 如需使用其他端口，请修改配置文件",
            )

            raise Exception(f"端口 {port} 已被占用")

        if self.data_path and (Path(self.data_path) / "index.html").is_file():
            webui_status = "WebUI is ready"
        else:
            webui_status = (
                f"WebUI is NOT ready: static files are missing at {self.data_path}"
            )
        parts = [f"\n ✨✨✨\n  AstrBot v{VERSION} {webui_status}\n\n"]
        parts.append(f"   ➜  Local: {scheme}://localhost:{port}\n")
        for ip in ip_addr:
            parts.append(f"   ➜  Network: {scheme}://{ip}:{port}\n")
        parts.append(self._build_dashboard_credentials_display())
        display = "".join(parts)

        if not ip_addr:
            display += (
                "Set dashboard.host in data/cmd_config.json to enable remote access.\n"
            )

        logger.info(display)

        # 配置 Hypercorn
        config = _DashboardHyperConfig()
        config.bind = [f"{host}:{port}"]
        # Hypercorn's default handlers write synchronously to the console.
        # Use AstrBot's bounded writer so console backpressure cannot stall the loop.
        config.errorlog = LogManager.GetLogger("hypercorn.error")
        # Always install the proxy-aware logger. The provider is attached to
        # this Hypercorn config, so each dashboard instance resolves against
        # its own current settings and runtime trust toggles take effect
        # without a restart.
        config.dashboard_config_provider = lambda: self.config.get("dashboard", {})
        config.logger_class = _ProxyAwareHypercornLogger
        if _trust_proxy_headers_enabled(dashboard_config) and not (
            _trusted_proxy_networks(dashboard_config)
        ):
            logger.warning(
                "dashboard.trust_proxy_headers is enabled but "
                "dashboard.trusted_proxies is empty or has no valid CIDR entries; "
                "forwarded headers are ignored.",
            )
        if ssl_enable:
            config.certfile = resolved_ssl_config["certfile"]
            config.keyfile = resolved_ssl_config["keyfile"]
            if "ca_certs" in resolved_ssl_config:
                config.ca_certs = resolved_ssl_config["ca_certs"]

        # 根据配置决定是否禁用访问日志
        disable_access_log = dashboard_config.get("disable_access_log", True)
        if disable_access_log:
            config.accesslog = None
        else:
            # Do not log request targets: file and plugin routes can carry
            # access tokens in their paths, and queries may contain credentials.
            config.accesslog = LogManager.GetLogger("hypercorn.access")
            config.access_log_format = "%(h)s %(m)s %(s)s %(b)s %(D)s"

        return serve(
            cast(Any, self.asgi_app), config, shutdown_trigger=self.shutdown_trigger
        )

    async def shutdown_trigger(self) -> None:
        await self.shutdown_event.wait()
        logger.info("AstrBot WebUI 已经被关闭")
