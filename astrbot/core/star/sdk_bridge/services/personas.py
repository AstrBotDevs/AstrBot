from __future__ import annotations

from dataclasses import fields
from typing import TYPE_CHECKING, Any

from astrbot_plugin.errors import InvalidRequest, NotFound
from astrbot_plugin.events import UMO
from astrbot_plugin.personas import Persona, Personality

from astrbot.core.platform.message_session import MessageSession

if TYPE_CHECKING:
    from astrbot.core.star.context import Context

# Only expose fields defined by the SDK, even if the database model grows.
_PERSONA_FIELDS = {field.name for field in fields(Persona)}


class PersonaReadService:
    """Provide read-only access to saved personas and Core's session selection."""

    capability_id = "persona.read"

    def __init__(self, context: Context) -> None:
        self._context = context

    async def handle(self, operation: str, payload: dict[str, Any]) -> Any:
        """Read a persona snapshot or resolve the current session selection.

        Args:
            operation: A supported read method on the persona manager.
            payload: Method arguments and an optional live event reference.

        Returns:
            Persona snapshots or Core's selection with private caches omitted.

        Raises:
            InvalidRequest: The persona identifier or session is invalid.
            NotFound: The requested persona or operation does not exist.
        """
        manager = self._context.persona_manager
        if operation == "get_all_personas":
            return [
                Persona(**record.model_dump(include=_PERSONA_FIELDS))
                for record in await manager.get_all_personas()
            ]
        if operation == "get_persona":
            persona_id = payload.get("persona_id")
            if not isinstance(persona_id, str) or not persona_id.strip():
                raise InvalidRequest("get_persona requires a persona_id")
            try:
                record = await manager.get_persona(persona_id)
            except ValueError as exc:
                raise NotFound(str(exc)) from exc
            return Persona(**record.model_dump(include=_PERSONA_FIELDS))
        if operation != "resolve_selected_persona":
            raise NotFound(f"unknown persona operation: {operation}")

        umo = payload.get("umo")
        platform_name = payload.get("platform_name")
        if not isinstance(platform_name, str) or not platform_name.strip():
            raise InvalidRequest("resolve_selected_persona requires a platform_name")
        if not isinstance(umo, (UMO, str)):
            raise InvalidRequest("resolve_selected_persona requires a UMO")
        try:
            session = MessageSession.from_str(str(umo))
        except ValueError as exc:
            raise InvalidRequest("invalid persona session address") from exc
        if not session.platform_id or not session.session_id:
            raise InvalidRequest("invalid persona session address")

        persona_id, selected, webchat = await manager.resolve_selected_persona(
            umo=str(session), platform_name=platform_name
        )
        public = None
        if selected is not None:
            public = {name: selected[name] for name in Personality.__required_keys__}
        return persona_id, public, webchat
