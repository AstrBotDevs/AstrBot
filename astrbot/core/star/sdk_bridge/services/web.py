"""Web route service: replay dashboard HTTP requests to bridged plugins.

Routes declared in the Runner handshake are attached to the dashboard web
route registry. Each incoming request is sanitized (dashboard
credentials never cross the boundary), replayed to the Runner, and the
response chunks are pumped back as a starlette StreamingResponse.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, Any

from astrbot_plugin.errors import HostUnavailable, InvalidRequest, NotFound
from astrbot_plugin.file_transfer import WEB_FILE_LIMIT, FileTicket, TransferDirectory
from astrbot_plugin.web import INLINE_BODY_LIMIT, WebRequestInfo

if TYPE_CHECKING:
    from astrbot_plugin.runtime.client import PluginClient

    from astrbot.core.star.context import RegisteredWebApi

# Dashboard credentials stay on the Host.
_STRIPPED_HEADERS = frozenset(
    {"cookie", "authorization", "proxy-authorization", "x-api-key"}
)
_STRIPPED_RESPONSE_HEADERS = frozenset(
    {
        "set-cookie",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)

_BODY_TOKEN_TTL_SECONDS = 300.0
_BODY_CHUNK_SIZE = 1024 * 1024


class WebRouteService:
    """Serve the web.route capability for one bridged plugin."""

    capability_id = "web.route"

    def __init__(
        self,
        registered: list[RegisteredWebApi],
        client: Callable[[], PluginClient],
        transfer_dir: TransferDirectory = lambda: None,
    ) -> None:
        self._registered = registered
        self._client = client
        self._transfer_dir = transfer_dir
        self._owned: list[RegisteredWebApi] = []
        self._body_tokens: dict[str, tuple[bytes, float]] = {}

    def register_route(
        self,
        route: str,
        methods: list[str],
        description: str,
        *,
        module_path: str | None = None,
    ) -> None:
        """Attach a plugin route without replacing an existing handler.

        Args:
            route: Declared URL pattern.
            methods: HTTP methods for this handler.
            description: Dashboard description.
            module_path: Registration owner used for dashboard dispatch.

        Raises:
            InvalidRequest: The declaration is malformed or overlaps another route.
        """
        if (
            not isinstance(route, str)
            or not route.startswith("/")
            or not isinstance(methods, list)
            or not methods
            or not all(isinstance(method, str) and method for method in methods)
        ):
            raise InvalidRequest("A web route requires a path and HTTP methods")
        normalized = [method.upper() for method in methods]
        for existing, _, allowed, _ in self._registered:
            if route.strip() == "/" + existing.strip().lstrip("/") and any(
                method.upper() in normalized for method in allowed
            ):
                raise InvalidRequest(f"Web route already registered: {route}")
        handler = self._make_view_handler(route)
        if module_path:
            handler.__module__ = module_path
        api = (route, handler, normalized, description)
        self._registered.append(api)
        self._owned.append(api)

    def clear_requests(self) -> None:
        """Invalidate pending body tokens on Runner disconnect."""
        self._body_tokens.clear()

    def unregister_all(self) -> None:
        """Detach owned route instances, retaining any newer registrations."""
        if self._owned:
            owned = {id(api) for api in self._owned}
            self._registered[:] = [
                api for api in self._registered if id(api) not in owned
            ]
            self._owned.clear()
        self.clear_requests()

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Serve runner-initiated operations."""
        if operation == "read_body":
            token = payload.get("token")
            offset = payload.get("offset", 0)
            if not isinstance(token, str) or not isinstance(offset, int):
                raise InvalidRequest("read_body requires token and offset")
            entry = self._body_tokens.get(token)
            if entry is None or entry[1] < time.monotonic():
                self._body_tokens.pop(token, None)
                raise NotFound("body token expired or unknown")
            body = entry[0]
            chunk = body[offset : offset + _BODY_CHUNK_SIZE]
            done = offset + len(chunk) >= len(body)
            if done:
                self._body_tokens.pop(token, None)
            return {"chunk": chunk, "done": done}
        raise NotFound(f"unknown web.route operation: {operation}")

    def _make_view_handler(self, route: str) -> Any:
        """Build the dashboard view handler replaying requests to the Runner."""
        service = self

        async def view_handler(**path_values: str) -> Any:
            from astrbot.api.web import request as plugin_request

            method = plugin_request.method
            headers = {
                key.lower(): value
                for key, value in plugin_request.headers.items()
                if key.lower() not in _STRIPPED_HEADERS
            }
            client = service._client()
            body = await plugin_request.body()
            if service._client() is not client:
                raise HostUnavailable("Runner disconnected while reading request body")
            inline_body = None
            body_token = None
            if len(body) <= INLINE_BODY_LIMIT:
                inline_body = body
            else:
                body_token = uuid.uuid4().hex
                service._body_tokens[body_token] = (
                    body,
                    time.monotonic() + _BODY_TOKEN_TTL_SECONDS,
                )
            auth_header = plugin_request.headers.get("authorization", "").strip()
            scheme, _, credentials = auth_header.partition(" ")
            has_auth_header = scheme.lower() in {"bearer", "apikey"} and bool(
                credentials.strip()
            )
            has_api_key_query = bool(
                str(plugin_request.query.get("api_key") or "").strip()
            )
            strip_key_query = not has_auth_header and not has_api_key_query
            query_pairs = tuple(
                (str(key), str(value))
                for key, value in plugin_request.query.items()
                if str(key) != "api_key" and not (strip_key_query and str(key) == "key")
            )
            directory = service._transfer_dir()
            ticket = FileTicket.issue(directory) if directory is not None else None
            request = WebRequestInfo(
                route=route,
                method=method.upper(),
                path=plugin_request.path,
                path_params={str(k): str(v) for k, v in path_values.items()},
                query=query_pairs,
                headers=headers,
                body=inline_body,
                body_size=len(body),
                body_token=body_token,
                username=plugin_request.username,
                client_host=plugin_request.client_host,
                file_ticket=ticket.path.name if ticket else None,
            )
            stream = client.invoke_web(request)
            reader = None
            try:
                first = await anext(stream)
                info = first.get("info")
                if info is None:
                    raise InvalidRequest(
                        "web route stream must start with response info"
                    )
                if first.get("local_file") is True:
                    if ticket is None or await anext(stream, None) is not None:
                        raise InvalidRequest("unexpected file handoff")
                    reader = ticket.open(WEB_FILE_LIMIT, consume=True)
                    if body_token is not None:
                        service._body_tokens.pop(body_token, None)
            except BaseException:
                if ticket:
                    ticket.discard()
                if body_token is not None:
                    service._body_tokens.pop(body_token, None)
                await stream.aclose()
                raise

            async def chunks() -> AsyncIterator[bytes]:
                try:
                    if reader is not None:
                        remaining = WEB_FILE_LIMIT
                        while remaining and (
                            chunk := await asyncio.to_thread(
                                reader.read, min(remaining, _BODY_CHUNK_SIZE)
                            )
                        ):
                            remaining -= len(chunk)
                            yield chunk
                        return
                    async for item in stream:
                        chunk = item.get("chunk")
                        if chunk:
                            yield chunk
                finally:
                    if reader is not None:
                        reader.close()
                    if body_token is not None:
                        service._body_tokens.pop(body_token, None)
                    await stream.aclose()

            from starlette.responses import StreamingResponse

            response_headers = {
                str(k): str(v)
                for k, v in info.headers.items()
                if str(k).lower() not in _STRIPPED_RESPONSE_HEADERS
            }
            return StreamingResponse(
                chunks(),
                status_code=info.status,
                headers=response_headers,
            )

        return view_handler
