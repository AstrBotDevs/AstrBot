from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.builtin_stars.builtin_commands.commands import (
    conversation as conversation_module,
)
from astrbot.core.db.conversation import ConversationConflictError


def _make_reset_command(monkeypatch, update_conversation):
    stop_all = MagicMock()
    monkeypatch.setattr(conversation_module.active_event_registry, "stop_all", stop_all)
    manager = SimpleNamespace(
        get_curr_conversation_id=AsyncMock(return_value="conv-1"),
        update_conversation=update_conversation,
    )
    context = SimpleNamespace(
        get_config=MagicMock(return_value={"agent": {"runtime": "astrbot"}}),
        conversation_manager=manager,
        get_locale=AsyncMock(return_value="en-US"),
    )
    message = MagicMock()
    message.unified_msg_origin = "umo-reset"
    return conversation_module.ConversationCommands(context), message, stop_all


@pytest.mark.asyncio
async def test_clear_third_party_agent_runner_state_deletes_deerflow_thread_before_local_state(
    monkeypatch: pytest.MonkeyPatch,
):
    calls: list[object] = []

    class FakeClient:
        def __init__(self, **kwargs):
            calls.append(("init", kwargs))

        async def delete_thread(self, thread_id: str, timeout: float = 20):
            calls.append(("delete", thread_id, timeout))

        async def close(self):
            calls.append(("close",))

    async def fake_get_async(*args, **kwargs):
        _ = args, kwargs
        return "thread-123"

    async def fake_remove_async(*args, **kwargs):
        calls.append(("remove", kwargs["scope"], kwargs["scope_id"], kwargs["key"]))

    context = SimpleNamespace(
        get_config=lambda **kwargs: {
            "agent": {
                "runtime": "deerflow",
                "config": {
                    "deerflow_api_base": "http://127.0.0.1:2026",
                    "deerflow_api_key": "token",
                    "deerflow_auth_header": "",
                    "proxy": "",
                },
            }
        },
    )

    monkeypatch.setattr(conversation_module, "DeerFlowAPIClient", FakeClient)
    monkeypatch.setattr(conversation_module.sp, "get_async", fake_get_async)
    monkeypatch.setattr(conversation_module.sp, "remove_async", fake_remove_async)

    await conversation_module._clear_third_party_agent_runner_state(
        context,
        "umo-1",
        conversation_module.DEERFLOW_PROVIDER_TYPE,
    )

    assert ("delete", "thread-123", 20) in calls
    assert (
        "remove",
        "umo",
        "umo-1",
        conversation_module.DEERFLOW_THREAD_ID_KEY,
    ) in calls
    assert calls.index(("delete", "thread-123", 20)) < calls.index(
        ("remove", "umo", "umo-1", conversation_module.DEERFLOW_THREAD_ID_KEY)
    )


@pytest.mark.asyncio
async def test_clear_third_party_agent_runner_state_removes_local_state_when_deerflow_cleanup_fails(
    monkeypatch: pytest.MonkeyPatch,
):
    calls: list[object] = []

    class FakeClient:
        def __init__(self, **kwargs):
            _ = kwargs

        async def delete_thread(self, thread_id: str, timeout: float = 20):
            _ = thread_id, timeout
            raise RuntimeError("gateway down")

        async def close(self):
            calls.append(("close",))

    async def fake_get_async(*args, **kwargs):
        _ = args, kwargs
        return "thread-456"

    async def fake_remove_async(*args, **kwargs):
        calls.append(("remove", kwargs["scope"], kwargs["scope_id"], kwargs["key"]))

    context = SimpleNamespace(
        get_config=lambda **kwargs: {
            "agent": {
                "runtime": "deerflow",
                "config": {
                    "deerflow_api_base": "http://127.0.0.1:2026",
                    "deerflow_api_key": "",
                    "deerflow_auth_header": "",
                    "proxy": "",
                },
            }
        },
    )

    monkeypatch.setattr(conversation_module, "DeerFlowAPIClient", FakeClient)
    monkeypatch.setattr(conversation_module.sp, "get_async", fake_get_async)
    monkeypatch.setattr(conversation_module.sp, "remove_async", fake_remove_async)

    await conversation_module._clear_third_party_agent_runner_state(
        context,
        "umo-2",
        conversation_module.DEERFLOW_PROVIDER_TYPE,
    )

    assert (
        "remove",
        "umo",
        "umo-2",
        conversation_module.DEERFLOW_THREAD_ID_KEY,
    ) in calls


@pytest.mark.asyncio
async def test_clear_third_party_agent_runner_state_removes_local_state_when_deerflow_client_init_fails(
    monkeypatch: pytest.MonkeyPatch,
):
    calls: list[object] = []

    class FakeClient:
        def __init__(self, **kwargs):
            _ = kwargs
            raise RuntimeError("invalid deerflow config")

    async def fake_get_async(*args, **kwargs):
        _ = args, kwargs
        return "thread-789"

    async def fake_remove_async(*args, **kwargs):
        calls.append(("remove", kwargs["scope"], kwargs["scope_id"], kwargs["key"]))

    context = SimpleNamespace(
        get_config=lambda **kwargs: {
            "agent": {
                "runtime": "deerflow",
                "config": {
                    "deerflow_api_base": "http://127.0.0.1:2026",
                    "deerflow_api_key": "",
                    "deerflow_auth_header": "",
                    "proxy": "",
                },
            }
        },
    )

    monkeypatch.setattr(conversation_module, "DeerFlowAPIClient", FakeClient)
    monkeypatch.setattr(conversation_module.sp, "get_async", fake_get_async)
    monkeypatch.setattr(conversation_module.sp, "remove_async", fake_remove_async)

    await conversation_module._clear_third_party_agent_runner_state(
        context,
        "umo-3",
        conversation_module.DEERFLOW_PROVIDER_TYPE,
    )

    assert (
        "remove",
        "umo",
        "umo-3",
        conversation_module.DEERFLOW_THREAD_ID_KEY,
    ) in calls


@pytest.mark.asyncio
async def test_reset_retries_once_after_leaf_conflict(monkeypatch):
    update = AsyncMock(side_effect=[ConversationConflictError("stale"), None])
    command, message, stop_all = _make_reset_command(monkeypatch, update)

    await command.reset(message)

    stop_all.assert_called_once_with(message.unified_msg_origin, exclude=message)
    assert update.await_count == 2
    for invocation in update.await_args_list:
        assert invocation.args == (message.unified_msg_origin, "conv-1")
        assert invocation.kwargs == {"history": []}
    message.set_extra.assert_called_once_with("_clean_group_context_session", True)
    message.set_result.assert_called_once()
    result = message.set_result.call_args.args[0]
    assert result.get_plain_text() == (
        "✅ The current conversation context has been cleared."
    )


@pytest.mark.asyncio
async def test_reset_raises_after_two_leaf_conflicts(monkeypatch):
    second_conflict = ConversationConflictError("still stale")
    update = AsyncMock(
        side_effect=[ConversationConflictError("stale"), second_conflict]
    )
    command, message, stop_all = _make_reset_command(monkeypatch, update)

    with pytest.raises(ConversationConflictError) as raised:
        await command.reset(message)

    assert raised.value is second_conflict
    assert update.await_count == 2
    stop_all.assert_called_once_with(message.unified_msg_origin, exclude=message)
    message.set_extra.assert_not_called()
    message.set_result.assert_not_called()


@pytest.mark.asyncio
async def test_reset_without_conflict_clears_once(monkeypatch):
    update = AsyncMock(return_value=None)
    command, message, _ = _make_reset_command(monkeypatch, update)

    await command.reset(message)

    update.assert_awaited_once_with(
        message.unified_msg_origin,
        "conv-1",
        history=[],
    )
    message.set_result.assert_called_once()
