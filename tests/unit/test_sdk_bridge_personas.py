from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.core.astrbot_config_mgr import AstrBotConfigManager
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.config.runtime import MessageConfig, current_message_config
from astrbot.core.config.snapshot import AstrBotConfigSnapshot
from astrbot.core.i18n import get_config_locale
from astrbot.core.persona_mgr import PersonaManager
from astrbot.core.pipeline.context import PipelineContext
from tests.unit.sdk_runtime import SDKTestPlugin, core_event, write_sdk_plugin


@pytest.mark.asyncio
async def test_personas_over_stdio(tmp_path, database, monkeypatch):
    """Keep stored snapshots and per-message WebChat selection distinct across RPC."""
    root = tmp_path / "personas"
    write_sdk_plugin(
        root,
        """
from datetime import datetime
from astrbot_plugin import MessageEvent, Star, on
from astrbot_plugin.personas import Persona

class TestPlugin(Star):
    @on.command("saved")
    async def saved(self, event: MessageEvent):
        personas = self.context.personas
        (record,) = await personas.get_all_personas()
        assert isinstance(record, Persona) and isinstance(record.created_at, datetime)
        assert record == await personas.get_persona("default")
        assert record.tools is None and record.skills == []
        try:
            await personas.get_persona("missing")
        except ValueError:
            yield event.plain_result(record.system_prompt)

    @on.command("selected")
    async def selected(self, event: MessageEvent):
        result = await self.context.personas.resolve_selected_persona(
            umo=event.umo, platform_name=event.platform.type
        )
        assert isinstance(result, tuple)
        key, persona, special = result
        if persona is not None:
            assert not any(k.startswith("_") for k in persona)
            assert persona["name"] == key and persona["prompt"] == "saved prompt"
        language = await self.context.get_locale()
        yield event.plain_result(f"{key}:{persona is not None}:{special}:{language}")
""",
        capabilities=[{"id": "persona.read"}],
    )
    await database.insert_persona("default", "saved prompt", skills=[])
    config = AstrBotConfig(str(tmp_path / "profile.json"))
    acm = AstrBotConfigManager(config, MagicMock(), MagicMock())
    acm.abconf_data = {}
    acm.sp.get.return_value = {}
    monkeypatch.setattr(
        "astrbot.core.persona_mgr.get_overrides", AsyncMock(return_value={})
    )
    context = MagicMock(
        astrbot_config_mgr=acm, persona_manager=PersonaManager(database, acm)
    )
    context.get_locale = AsyncMock(
        side_effect=lambda umo: get_config_locale(acm.get_conf(umo))
    )
    await context.persona_manager.initialize()
    bridge = SDKTestPlugin(root, context)
    pipeline = PipelineContext(config, bridge.manager, "default")
    try:
        await bridge.start()
        saved = core_event("saved")
        await bridge.invoke("saved", saved)
        assert saved.get_result().chain[0].text == "saved prompt"
        for selected, expected in (
            ("default", "default:True:False:en-US"),
            ("[%None]", "[%None]:False:False:en-US"),
            (None, "_chatui_default_:False:True:zh-CN"),
        ):
            event = core_event("selected")
            scope = None
            if selected is not None:
                overrides = {
                    "agent.config.persona.persona_id": selected,
                    "platform_settings.locale": "en-US",
                }
                scope = MessageConfig(
                    event.unified_msg_origin,
                    AstrBotConfigSnapshot(config, overrides),
                    pipeline,
                    frozenset(overrides),
                )
            token = current_message_config.set(scope)
            try:
                await bridge.invoke("selected", event)
                assert event.get_result().chain[0].text == expected
            finally:
                current_message_config.reset(token)
    finally:
        await bridge.stop()
