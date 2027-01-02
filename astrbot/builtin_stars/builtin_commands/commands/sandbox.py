"""Sandbox workspace inspection and reset command."""

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, MessageEventResult
from astrbot.core.computer.computer_client import (
    create_session_booter,
    get_cached_booter,
    reset_session_sandbox,
    session_key,
)
from astrbot.core.computer.providers.registry import DEFAULT_SANDBOX

from ..i18n import translate


class SandboxCommand:
    """Built-in /sandbox command for inspecting or resetting a session workspace."""

    def __init__(self, context: star.Context) -> None:
        self.context = context

    async def sandbox(self, event: AstrMessageEvent, action: str = "") -> None:
        """Inspect or reset the current session's sandbox and persistent workspace."""
        umo = event.unified_msg_origin
        locale = await self.context.get_locale(umo)
        config = self.context.get_config(umo=umo)
        ps = config.get("provider_settings", {})
        key = session_key(config.get("agent", {}).get("runtime", "astrbot"), umo)
        normalized = str(action or "").strip().lower()

        if ps.get("computer_use_runtime", "none") != "sandbox":
            msg = translate("sandbox_not_enabled", locale)
        elif ps.get("computer_use_require_admin", True) and not event.is_admin():
            msg = translate("sandbox_admin_required", locale)
        elif normalized in {"", "status"}:
            sandbox_cfg = ps.get("sandbox", {})
            provider = sandbox_cfg.get("booter", DEFAULT_SANDBOX).lower()
            active_booter = get_cached_booter(key, provider)
            booter = active_booter or create_session_booter(sandbox_cfg, key)
            meta = await booter.get_workspace_status(key)
            empty = translate("empty", locale)
            msg = translate(
                "sandbox_status",
                locale,
                booter=provider,
                profile=meta.get("profile") or empty,
                state=translate(
                    "sandbox_state_active" if active_booter else "sandbox_state_idle",
                    locale,
                ),
                sandbox_id=meta.get("sandbox_id") or empty,
                workspace_id=meta.get("workspace_id") or empty,
            )
        elif normalized == "reset":
            try:
                had_any, workspace_id = await reset_session_sandbox(
                    self.context, key, umo=umo
                )
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                logger.warning(
                    "[Computer] Failed to reset sandbox for %s: %s (status=%s)",
                    umo,
                    type(exc).__name__,
                    status,
                )
                detail = (
                    str(exc)
                    if isinstance(exc, (ValueError, NotImplementedError))
                    else (
                        f"HTTP {status}" if status is not None else type(exc).__name__
                    )
                )
                msg = translate("sandbox_reset_failed", locale, error=detail)
            else:
                if not had_any:
                    msg = translate("sandbox_reset_empty", locale)
                elif workspace_id:
                    msg = translate(
                        "sandbox_reset_with_workspace",
                        locale,
                        workspace_id=workspace_id,
                    )
                else:
                    msg = translate("sandbox_reset_done", locale)
        else:
            msg = translate("sandbox_usage", locale)

        event.set_result(MessageEventResult().message(msg).use_t2i(False))
