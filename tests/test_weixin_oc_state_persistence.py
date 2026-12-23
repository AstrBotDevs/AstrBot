import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from astrbot.core.platform.manager import PlatformManager
from astrbot.core.platform.sources.weixin_oc.weixin_oc_adapter import WeixinOCAdapter


@pytest.mark.asyncio
async def test_save_account_state_uses_async_config_persistence(
    astrbot_config, temp_config_file, monkeypatch, database
):
    account = {"id": "weixin-test", "type": "weixin_oc", "enable": True}
    other = {"id": "other", "type": "weixin_oc", "weixin_oc_token": "other-token"}
    astrbot_config["platform"] = [other.copy(), account]
    save = AsyncMock(wraps=astrbot_config.save_config_async)
    monkeypatch.setattr(type(astrbot_config), "save_config_async", save)
    manager = PlatformManager(astrbot_config, asyncio.Queue(), db=database)
    monkeypatch.setattr(manager, "_start_platform_task", lambda *_: None)
    await manager.load_platform(account)
    adapter = manager.get_insts()[0]
    assert isinstance(adapter, WeixinOCAdapter)
    adapter.token = "token"
    adapter.account_id = "account"
    adapter._sync_buf = "sync-buffer"
    adapter.base_url = "https://example.com"
    adapter._context_tokens = {"user": "context-token"}
    adapter._context_tokens_dirty = True

    await adapter._save_account_state()

    save.assert_awaited_once_with()
    saved = json.loads(temp_config_file.read_text(encoding="utf-8-sig"))
    assert saved["platform"] == [
        other,
        {
            "id": "weixin-test",
            "type": "weixin_oc",
            "enable": True,
            "weixin_oc_token": "token",
            "weixin_oc_account_id": "account",
            "weixin_oc_sync_buf": "sync-buffer",
            "weixin_oc_base_url": "https://example.com",
            "weixin_oc_context_tokens": {"user": "context-token"},
        },
    ]
    assert adapter._context_tokens_dirty is False

    # Reloading the same row must revoke the old instance's write access.
    await manager.reload(account)
    adapter.token = "stale-token"
    adapter._context_tokens_dirty = True
    await adapter._save_account_state()
    assert adapter._context_tokens_dirty is True
    assert account["weixin_oc_token"] == "token"
    save.assert_awaited_once_with()

    # Dashboard updates replace the config entry before terminating the old adapter.
    adapter = manager.get_insts()[0]
    assert isinstance(adapter, WeixinOCAdapter)
    replacement = {**account, "weixin_oc_token": "new-token"}
    astrbot_config["platform"][1] = replacement
    adapter._context_tokens_dirty = True
    await adapter._save_account_state()
    assert adapter._context_tokens_dirty is True
    assert replacement["weixin_oc_token"] == "new-token"
    save.assert_awaited_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "updates",
    [
        pytest.param(["context-b"], id="new-token"),
        pytest.param(["context-b", "context-a"], id="token-aba"),
    ],
)
async def test_save_account_state_keeps_dirty_flag_for_concurrent_changes(updates):
    save_started = asyncio.Event()
    finish_save = asyncio.Event()

    async def persist(state):
        save_started.set()
        await finish_save.wait()
        assert state["weixin_oc_context_tokens"] == {"user": "context-a"}
        return True

    adapter = WeixinOCAdapter(
        {"id": "weixin-test", "type": "weixin_oc"},
        {},
        asyncio.Queue(),
    )
    adapter.persist_state = persist
    adapter._context_tokens = {"user": "context-a"}
    adapter._context_tokens_dirty = True

    save_task = asyncio.create_task(adapter._save_account_state())
    await asyncio.wait_for(save_started.wait(), timeout=5)
    for token in updates:
        adapter._context_tokens["user"] = token
        adapter._context_tokens_revision += 1
        adapter._context_tokens_dirty = True
    finish_save.set()
    await save_task

    assert adapter._context_tokens_dirty is True
