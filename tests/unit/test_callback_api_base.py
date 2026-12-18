from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot.core.message.components import Image, Plain, Video
from astrbot.core.message.message_event_result import (
    MessageEventResult,
    ResultContentType,
)
from astrbot.core.pipeline.result_decorate import stage as stage_module
from astrbot.core.utils import webhook_utils
from astrbot.core.utils.webhook_utils import get_callback_api_base


@pytest.mark.parametrize(
    ("configured", "expected_url"),
    [
        (
            " HTTPS://bot-hook.example:8443/ ",
            "https://bot-hook.example:8443/api/platform/webhook/abc",
        ),
        (
            "　https://bot-hook.example:8443//　",
            "https://bot-hook.example:8443/api/platform/webhook/abc",
        ),
        (
            "bot-hook.example:8443",
            "http(s)://bot-hook.example:8443/api/platform/webhook/abc",
        ),
        (
            "",
            "http(s)://<your-astrbot-domain>/api/platform/webhook/abc",
        ),
        (
            123,
            "http(s)://<your-astrbot-domain>/api/platform/webhook/abc",
        ),
    ],
)
def test_log_webhook_info_normalizes_callback_base(
    monkeypatch, configured, expected_url
):
    messages: list[str] = []
    monkeypatch.setattr(
        webhook_utils,
        "astrbot_config",
        {"callback_api_base": configured, "dashboard": {"port": 6185}},
    )
    monkeypatch.setattr(webhook_utils.logger, "info", messages.append)

    webhook_utils.log_webhook_info("lark", "abc")

    assert f"   ➜  {expected_url}\n" in messages[0]


def test_get_callback_api_base_uses_supplied_config(monkeypatch):
    monkeypatch.setattr(webhook_utils, "astrbot_config", {"callback_api_base": ""})

    base = get_callback_api_base({"callback_api_base": " https://message.example/ "})

    assert base == "https://message.example"


@pytest.mark.asyncio
async def test_result_decorate_uses_message_config_for_file_service(monkeypatch):
    async def render_t2i(*args, **kwargs):
        return "/tmp/rendered.png"

    async def register_file(*args, **kwargs):
        return "token"

    monkeypatch.setattr(
        webhook_utils,
        "astrbot_config",
        {"callback_api_base": "https://global-profile.example"},
    )
    monkeypatch.setattr(stage_module.html_renderer, "render_t2i", render_t2i)
    monkeypatch.setattr(stage_module.file_token_service, "register_file", register_file)

    message_config = {
        "provider_tts_settings": {"enable": False, "use_file_service": False},
        "t2i": True,
        "t2i_use_file_service": True,
        "callback_api_base": " HTTPS://message-profile.example/ ",
    }
    stage = stage_module.ResultDecorateStage()
    stage.reply_prefix = ""
    stage.reply_with_mention = False
    stage.reply_with_quote = False
    stage.t2i_word_threshold = 1
    stage.t2i_use_network = False
    stage.t2i_active_template = "default"
    stage.enable_segmented_reply = False
    stage.only_llm_result = False
    stage.words_count_threshold = 1000
    stage.split_mode = "words"
    stage.content_cleanup_rule = ""
    stage.tts_trigger_probability = 0
    stage.show_reasoning = False
    stage.forward_threshold = 1000
    stage.content_safe_check_reply = False
    stage.content_safe_check_stage = None
    stage.ctx = SimpleNamespace(
        astrbot_config=message_config,
        plugin_manager=SimpleNamespace(
            context=SimpleNamespace(
                get_config=lambda **_: message_config,
                get_using_tts_provider_async=AsyncMock(return_value=None),
            )
        ),
    )

    result = MessageEventResult(
        chain=[Plain("x" * 60)],
        result_content_type=ResultContentType.LLM_RESULT,
    )
    event = SimpleNamespace(
        plugins_name=None,
        unified_msg_origin="test:FriendMessage:user",
        get_result=lambda: result,
        get_platform_name=lambda: "test",
        is_stopped=lambda: False,
        get_extra=lambda *_args, **_kwargs: None,
    )

    processed = stage.process(event)
    if hasattr(processed, "__aiter__"):
        async for _ in processed:
            pass
    else:
        result_iter = await processed
        if result_iter is not None:
            async for _ in result_iter:
                pass

    assert len(result.chain) == 1 and isinstance(result.chain[0], Image)
    assert result.chain[0].file == "https://message-profile.example/api/file/token"


@pytest.mark.asyncio
async def test_video_link_normalizes_callback_base(monkeypatch):
    async def register_file(*args, **kwargs):
        return "token"

    monkeypatch.setattr(
        webhook_utils,
        "astrbot_config",
        {"callback_api_base": " HTTPS://hook.example/ "},
    )
    monkeypatch.setattr(stage_module.file_token_service, "register_file", register_file)

    payload = await Video(file="/tmp/clip.mp4").to_dict()

    assert payload["data"]["file"] == "https://hook.example/api/file/token"
