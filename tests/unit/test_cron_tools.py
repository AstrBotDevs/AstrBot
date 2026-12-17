"""Tests for cron tool metadata."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot.core.agent.runtime import AgentPermissions, AgentRole
from astrbot.core.agent_wakeup import wake_main_agent
from astrbot.core.astr_agent_runtime.tools.cron_tools import FutureTaskTool
from astrbot.core.cron.manager import CronJobManager
from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.platform.message_type import MessageType


def _context(
    cron_mgr,
    *,
    umo: str = "test:group:shared",
    sender_id: str = "user-1",
    tz_name: str | None = "Asia/Shanghai",
    message_type: MessageType = MessageType.GROUP_MESSAGE,
    is_admin: bool = False,
):
    return SimpleNamespace(
        context=SimpleNamespace(
            context=SimpleNamespace(
                cron_manager=cron_mgr,
                get_config=lambda umo=None: {"timezone": tz_name},
            ),
            event=SimpleNamespace(
                unified_msg_origin=umo,
                get_sender_id=lambda: sender_id,
                get_message_type=lambda: message_type,
                is_admin=lambda: is_admin,
            ),
        )
    )


def _job(job_id: str, *, umo: str = "test:group:shared", sender_id: str = "user-1"):
    return SimpleNamespace(
        job_id=job_id,
        name=f"name-{job_id}",
        job_type="active_agent",
        run_once=False,
        cron_expression="0 8 * * *",
        enabled=True,
        next_run_time=None,
        payload={
            "session": umo,
            "sender_id": sender_id,
            "note": f"note-{job_id}",
            "origin": "tool",
        },
    )


def test_future_task_schema_has_action_and_create_cron_guidance():
    """The merged tool should expose action routing and unambiguous cron guidance."""
    tool = FutureTaskTool()

    assert tool.name == "future_task"
    assert tool.parameters["required"] == ["action"]
    assert tool.parameters["properties"]["action"]["enum"] == [
        "create",
        "edit",
        "delete",
        "list",
    ]

    description = tool.parameters["properties"]["cron_expression"]["description"]

    assert "mon-fri" in description
    assert "sat,sun" in description
    assert "1-5" in description
    assert "Prefer named weekdays" in description


def test_future_task_schema_has_no_job_type_and_delete_job_id():
    """The merged tool should remove job_type and document delete requirements."""
    tool = FutureTaskTool()

    assert "job_type" not in tool.parameters["properties"]
    action_description = tool.parameters["properties"]["action"]["description"]
    job_id_description = tool.parameters["properties"]["job_id"]["description"]

    assert "'edit' requires 'job_id'" in action_description
    assert "Required for 'delete' and 'edit'" in job_id_description


@pytest.mark.asyncio
async def test_future_task_edit_requires_job_id():
    """Edit mode should require job_id."""
    tool = FutureTaskTool()
    cron_mgr = SimpleNamespace()
    context = SimpleNamespace(
        context=SimpleNamespace(
            context=SimpleNamespace(cron_manager=cron_mgr),
            event=SimpleNamespace(
                unified_msg_origin="test:private:session",
                get_sender_id=lambda: "user-1",
            ),
        )
    )

    result = await tool.call(context, action="edit")

    assert result == "error: job_id is required when action=edit."


@pytest.mark.asyncio
async def test_future_task_edit_updates_existing_job():
    """Edit mode should update note and one-time scheduling fields."""
    tool = FutureTaskTool()
    existing_job = SimpleNamespace(
        job_id="job-1",
        name="old name",
        job_type="active_agent",
        run_once=False,
        cron_expression="0 8 * * *",
        payload={
            "session": "test:private:session",
            "sender_id": "user-1",
            "note": "old note",
            "origin": "tool",
        },
    )
    updated_job = SimpleNamespace(
        job_id="job-1",
        name="new name",
        run_once=True,
        cron_expression=None,
        next_run_time=None,
    )
    cron_mgr = SimpleNamespace(
        db=SimpleNamespace(get_cron_job=AsyncMock(return_value=existing_job)),
        update_job=AsyncMock(return_value=updated_job),
    )
    context = SimpleNamespace(
        context=SimpleNamespace(
            context=SimpleNamespace(cron_manager=cron_mgr),
            event=SimpleNamespace(
                unified_msg_origin="test:private:session",
                get_sender_id=lambda: "user-1",
            ),
        )
    )

    result = await tool.call(
        context,
        action="edit",
        job_id="job-1",
        name="new name",
        note="new note",
        run_once=True,
        run_at="2026-02-02T08:00:00+08:00",
    )

    cron_mgr.update_job.assert_awaited_once_with(
        "job-1",
        name="new name",
        description="new note",
        run_once=True,
        interval_seconds=None,
        payload_patch={
            "note": "new note",
            "run_at": "2026-02-02T08:00:00+08:00",
        },
    )
    assert result == "Updated future task job-1 (new name)."


@pytest.mark.asyncio
async def test_future_task_edit_rejects_same_umo_different_sender():
    """Same-session users should not edit another sender's task."""
    tool = FutureTaskTool()
    existing_job = _job("job-1", sender_id="admin-user")
    cron_mgr = SimpleNamespace(
        db=SimpleNamespace(get_cron_job=AsyncMock(return_value=existing_job)),
        update_job=AsyncMock(),
    )

    result = await tool.call(
        _context(cron_mgr, sender_id="attacker-user"),
        action="edit",
        job_id="job-1",
        note="attacker note",
    )

    assert result == (
        "error: cron job job-1 was created by another member of this group chat, "
        "so you cannot edit it. Only the member who created it or an AstrBot "
        "admin can edit it; tell the user to ask that member."
    )
    cron_mgr.update_job.assert_not_awaited()


@pytest.mark.asyncio
async def test_future_task_delete_rejects_same_umo_different_sender():
    """Same-session users should not delete another sender's task."""
    tool = FutureTaskTool()
    existing_job = _job("job-1", sender_id="admin-user")
    cron_mgr = SimpleNamespace(
        db=SimpleNamespace(get_cron_job=AsyncMock(return_value=existing_job)),
        delete_job=AsyncMock(),
    )

    result = await tool.call(
        _context(cron_mgr, sender_id="attacker-user"),
        action="delete",
        job_id="job-1",
    )

    assert result == (
        "error: cron job job-1 was created by another member of this group chat, "
        "so you cannot delete it. Only the member who created it or an AstrBot "
        "admin can delete it; tell the user to ask that member."
    )
    cron_mgr.delete_job.assert_not_awaited()


async def _targetless_tool_context(cron_mgr, job_id: str):
    queue: asyncio.Queue = asyncio.Queue()
    star_ctx = SimpleNamespace(
        cron_manager=cron_mgr,
        get_event_queue=lambda: queue,
        get_config=lambda umo=None: {"timezone": "UTC"},
    )
    await wake_main_agent(
        star_ctx,
        umo=f"cron:OtherMessage:{job_id}",
        user_prompt="Run targetless scheduled task",
        source="cron",
        source_id=job_id,
        role="admin",
        targetless=True,
    )
    return SimpleNamespace(
        context=SimpleNamespace(context=star_ctx, event=queue.get_nowait())
    )


@pytest.mark.asyncio
async def test_targetless_nested_task_managed_by_creating_parent(tmp_path):
    """A targetless parent can list, edit, and delete the tasks it creates."""
    db = SQLiteDatabase(str(tmp_path / "cron.db"))
    await db.initialize()
    cron_mgr = CronJobManager(db)
    await cron_mgr.start(SimpleNamespace())
    cron_mgr.scheduler.pause()
    try:
        parent = await cron_mgr.add_active_job(
            name="targetless parent",
            cron_expression="0 9 * * *",
            payload={"session": "", "note": "parent", "origin": "api"},
            timezone="UTC",
        )
        tool = FutureTaskTool()
        parent_ctx = await _targetless_tool_context(cron_mgr, parent.job_id)

        created = await tool.call(
            parent_ctx,
            action="create",
            name="nested follow-up",
            cron_expression="0 10 * * *",
            note="nested prompt",
        )
        assert created.startswith("Scheduled future task ")
        nested = next(
            job for job in await cron_mgr.list_jobs() if job.name == "nested follow-up"
        )
        assert nested.payload["session"] == ""
        assert nested.payload["sender_id"] == parent.job_id

        listed = await tool.call(parent_ctx, action="list")
        assert nested.job_id in listed

        edited = await tool.call(
            parent_ctx,
            action="edit",
            job_id=nested.job_id,
            note="updated nested prompt",
        )
        assert edited == f"Updated future task {nested.job_id} (nested follow-up)."
        stored = await db.get_cron_job(nested.job_id)
        assert stored is not None
        assert stored.payload["note"] == "updated nested prompt"
        assert stored.description == "updated nested prompt"

        deleted = await tool.call(parent_ctx, action="delete", job_id=nested.job_id)
        assert deleted == f"Deleted cron job {nested.job_id}."
        assert await db.get_cron_job(nested.job_id) is None
    finally:
        await asyncio.sleep(0)
        await cron_mgr.shutdown()
        await db.engine.dispose()


@pytest.mark.asyncio
async def test_targetless_nested_task_isolated_from_other_parents_and_chats(tmp_path):
    """Another targetless parent or ordinary chat must not manage a nested task."""
    db = SQLiteDatabase(str(tmp_path / "cron.db"))
    await db.initialize()
    cron_mgr = CronJobManager(db)
    await cron_mgr.start(SimpleNamespace())
    cron_mgr.scheduler.pause()
    try:
        parent = await cron_mgr.add_active_job(
            name="targetless parent",
            cron_expression="0 9 * * *",
            payload={"session": "", "note": "parent", "origin": "api"},
            timezone="UTC",
        )
        tool = FutureTaskTool()
        parent_ctx = await _targetless_tool_context(cron_mgr, parent.job_id)
        created = await tool.call(
            parent_ctx,
            action="create",
            name="nested follow-up",
            cron_expression="0 10 * * *",
            note="owner note",
        )
        assert created.startswith("Scheduled future task ")
        nested = next(
            job for job in await cron_mgr.list_jobs() if job.name == "nested follow-up"
        )

        other_parent_ctx = await _targetless_tool_context(
            cron_mgr, "another-targetless-parent"
        )
        assert nested.job_id not in await tool.call(other_parent_ctx, action="list")
        assert "was not created by you" in await tool.call(
            other_parent_ctx, action="edit", job_id=nested.job_id, note="hijacked"
        )
        assert "was not created by you" in await tool.call(
            other_parent_ctx, action="delete", job_id=nested.job_id
        )

        # Even matching the synthetic sender ID is insufficient without targetless=True.
        ordinary_ctx = _context(
            cron_mgr,
            umo="test:FriendMessage:user-1",
            sender_id=parent.job_id,
            message_type=MessageType.FRIEND_MESSAGE,
            tz_name="UTC",
        )
        assert nested.job_id not in await tool.call(ordinary_ctx, action="list")
        assert "was not created by you" in await tool.call(
            ordinary_ctx, action="edit", job_id=nested.job_id, note="hijacked"
        )
        assert "was not created by you" in await tool.call(
            ordinary_ctx, action="delete", job_id=nested.job_id
        )

        for message_type, umo, is_admin in (
            (MessageType.FRIEND_MESSAGE, "test:FriendMessage:user-1", False),
            (MessageType.GROUP_MESSAGE, "test:GroupMessage:shared", True),
        ):
            spoofed_ctx = _context(
                cron_mgr,
                umo=umo,
                sender_id=nested.job_id,
                message_type=message_type,
                is_admin=is_admin,
                tz_name="UTC",
            )
            assert nested.job_id not in await tool.call(spoofed_ctx, action="list")
            assert "was not created by you" in await tool.call(
                spoofed_ctx, action="edit", job_id=nested.job_id, note="hijacked"
            )
            assert "was not created by you" in await tool.call(
                spoofed_ctx, action="delete", job_id=nested.job_id
            )

        stored = await db.get_cron_job(nested.job_id)
        assert stored is not None
        assert stored.payload["note"] == "owner note"
        assert (
            await tool.call(parent_ctx, action="delete", job_id=nested.job_id)
        ).startswith("Deleted cron job ")
    finally:
        await asyncio.sleep(0)
        await cron_mgr.shutdown()
        await db.engine.dispose()


@pytest.mark.asyncio
async def test_targetless_orphaned_child_can_manage_itself(tmp_path):
    """A child remains manageable when its one-shot parent is cleaned up."""
    db = SQLiteDatabase(str(tmp_path / "cron.db"))
    await db.initialize()
    cron_mgr = CronJobManager(db)
    await cron_mgr.start(SimpleNamespace())
    cron_mgr.scheduler.pause()
    try:
        parent = await cron_mgr.add_active_job(
            name="one-shot targetless parent",
            cron_expression=None,
            payload={"session": "", "note": "parent", "origin": "api"},
            timezone="UTC",
            run_once=True,
            run_at=datetime(2099, 1, 1, tzinfo=UTC),
        )
        tool = FutureTaskTool()
        parent_ctx = await _targetless_tool_context(cron_mgr, parent.job_id)
        created = await tool.call(
            parent_ctx,
            action="create",
            name="orphan follow-up",
            cron_expression="0 10 * * *",
            note="orphan prompt",
        )
        assert created.startswith("Scheduled future task ")
        child = next(
            job for job in await cron_mgr.list_jobs() if job.name == "orphan follow-up"
        )
        assert child.payload["session"] == ""
        assert child.payload["sender_id"] == parent.job_id

        # Simulate one-shot completion cleanup: the parent row disappears while
        # the child still stores the parent's job ID as its creator.
        await cron_mgr.delete_job(parent.job_id)
        assert await db.get_cron_job(parent.job_id) is None

        child_ctx = await _targetless_tool_context(cron_mgr, child.job_id)
        listed = await tool.call(child_ctx, action="list")
        assert child.job_id in listed

        other_parent_ctx = await _targetless_tool_context(
            cron_mgr, "another-targetless-parent"
        )
        assert child.job_id not in await tool.call(other_parent_ctx, action="list")
        assert "was not created by you" in await tool.call(
            other_parent_ctx, action="edit", job_id=child.job_id, note="hijacked"
        )
        assert "was not created by you" in await tool.call(
            other_parent_ctx, action="delete", job_id=child.job_id
        )

        for message_type, umo, is_admin in (
            (MessageType.FRIEND_MESSAGE, "test:FriendMessage:user-1", False),
            (MessageType.GROUP_MESSAGE, "test:GroupMessage:shared", True),
        ):
            spoofed_ctx = _context(
                cron_mgr,
                umo=umo,
                sender_id=child.job_id,
                message_type=message_type,
                is_admin=is_admin,
                tz_name="UTC",
            )
            assert child.job_id not in await tool.call(spoofed_ctx, action="list")
            assert "was not created by you" in await tool.call(
                spoofed_ctx, action="edit", job_id=child.job_id, note="hijacked"
            )
            assert "was not created by you" in await tool.call(
                spoofed_ctx, action="delete", job_id=child.job_id
            )

        stored = await db.get_cron_job(child.job_id)
        assert stored is not None and stored.payload["note"] == "orphan prompt"

        edited = await tool.call(
            child_ctx,
            action="edit",
            job_id=child.job_id,
            note="self-updated prompt",
        )
        assert edited == f"Updated future task {child.job_id} (orphan follow-up)."
        stored = await db.get_cron_job(child.job_id)
        assert stored is not None
        assert stored.payload["note"] == "self-updated prompt"
        assert stored.payload["sender_id"] == parent.job_id

        deleted = await tool.call(child_ctx, action="delete", job_id=child.job_id)
        assert deleted == f"Deleted cron job {child.job_id}."
        assert await db.get_cron_job(child.job_id) is None
    finally:
        await asyncio.sleep(0)
        await cron_mgr.shutdown()
        await db.engine.dispose()


@pytest.mark.asyncio
async def test_future_task_admin_can_delete_other_members_group_job():
    """AstrBot admins should be able to delete another member's task in the group."""
    tool = FutureTaskTool()
    existing_job = _job("job-1", sender_id="user-2")
    cron_mgr = SimpleNamespace(
        db=SimpleNamespace(get_cron_job=AsyncMock(return_value=existing_job)),
        delete_job=AsyncMock(),
    )

    result = await tool.call(
        _context(cron_mgr, sender_id="admin-user", is_admin=True),
        action="delete",
        job_id="job-1",
    )

    assert result == "Deleted cron job job-1."
    cron_mgr.delete_job.assert_awaited_once_with("job-1")


@pytest.mark.asyncio
async def test_future_task_admin_cannot_delete_job_from_another_session():
    """Admin overrides stay scoped to the current group session."""
    tool = FutureTaskTool()
    existing_job = _job("job-1", umo="test:group:other", sender_id="user-2")
    cron_mgr = SimpleNamespace(
        db=SimpleNamespace(get_cron_job=AsyncMock(return_value=existing_job)),
        delete_job=AsyncMock(),
    )

    result = await tool.call(
        _context(cron_mgr, sender_id="admin-user", is_admin=True),
        action="delete",
        job_id="job-1",
    )

    assert result == (
        "error: cron job job-1 was not created by you, so you cannot delete it. "
        "Only whoever created it can delete it."
    )
    cron_mgr.delete_job.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("creator", [{"sender_id": "user-2"}, {}])
async def test_future_task_admin_can_edit_group_job_without_changing_creator(creator):
    """Admin edits preserve the recorded creator, including its absence.

    Args:
        creator: Creator fields stored in the original job payload.
    """
    tool = FutureTaskTool()
    existing_job = _raw_job(
        "job-1", payload={"session": "test:group:shared", **creator}
    )
    cron_mgr = SimpleNamespace(
        db=SimpleNamespace(get_cron_job=AsyncMock(return_value=existing_job)),
        update_job=AsyncMock(return_value=existing_job),
    )

    result = await tool.call(
        _context(cron_mgr, sender_id="admin-user", is_admin=True),
        action="edit",
        job_id="job-1",
        note="admin note",
    )

    assert result == "Updated future task job-1 (name-job-1)."
    cron_mgr.update_job.assert_awaited_once_with(
        "job-1",
        description="admin note",
        payload_patch={"note": "admin note"},
    )


@pytest.mark.asyncio
async def test_future_task_group_admin_override_requires_a_group_message():
    """Admin overrides must not apply outside group chats."""
    tool = FutureTaskTool()
    existing_job = _job(
        "job-1",
        umo="test:private:shared",
        sender_id="user-2",
    )
    cron_mgr = SimpleNamespace(
        db=SimpleNamespace(get_cron_job=AsyncMock(return_value=existing_job)),
        delete_job=AsyncMock(),
    )

    result = await tool.call(
        _context(
            cron_mgr,
            umo="test:private:shared",
            sender_id="admin-user",
            message_type=MessageType.FRIEND_MESSAGE,
            is_admin=True,
        ),
        action="delete",
        job_id="job-1",
    )

    assert result == (
        "error: cron job job-1 was not created by you, so you cannot delete it. "
        "Only whoever created it can delete it."
    )
    cron_mgr.delete_job.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("is_admin", [False, True])
async def test_future_task_list_group_members_see_tasks_with_creator(is_admin):
    """All group members can see this group's tasks and their creators.

    Args:
        is_admin: Whether the caller is an AstrBot administrator.
    """
    tool = FutureTaskTool()
    admin_job = _job("admin-job", sender_id="admin-user")
    member_job = _job("member-job", sender_id="user-2")
    other_session_job = _job(
        "other-session-job",
        umo="test:group:other",
        sender_id="user-2",
    )
    cron_mgr = SimpleNamespace(
        list_jobs=AsyncMock(return_value=[admin_job, member_job, other_session_job])
    )

    result = await tool.call(
        _context(cron_mgr, sender_id="admin-user", is_admin=is_admin),
        action="list",
    )

    assert "admin-job" in result
    assert "member-job" in result
    assert "creator=user-2" in result
    assert "other-session-job" not in result
    assert "Note:" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("is_admin", [False, True])
async def test_future_task_list_private_chat_filters_by_umo_and_sender(is_admin):
    """Private chats retain both session and sender isolation.

    Args:
        is_admin: Whether the caller is an AstrBot administrator.
    """
    tool = FutureTaskTool()
    own_job = _job("own-job", umo="test:private:shared", sender_id="user-1")
    same_umo_other_sender = _job(
        "other-sender-job", umo="test:private:shared", sender_id="user-2"
    )
    different_umo_same_sender = _job(
        "other-umo-job",
        umo="test:group:other",
        sender_id="user-1",
    )
    cron_mgr = SimpleNamespace(
        list_jobs=AsyncMock(
            return_value=[own_job, same_umo_other_sender, different_umo_same_sender]
        )
    )

    result = await tool.call(
        _context(
            cron_mgr,
            umo="test:private:shared",
            sender_id="user-1",
            message_type=MessageType.FRIEND_MESSAGE,
            is_admin=is_admin,
        ),
        action="list",
    )

    assert "own-job" in result
    assert "other-sender-job" not in result
    assert "other-umo-job" not in result
    assert "Note: tasks in this chat that were not created by you" in result
    assert "creator=" not in result


@pytest.mark.asyncio
async def test_future_task_list_localizes_naive_utc_next_run_time_to_shanghai():
    """List mode should treat a naive DB next_run_time as UTC and convert it.

    SQLite has no tz-aware datetime column, so the real DB layer always
    returns next_run_time without tzinfo even though the stored instant is
    UTC. This must not be misread as "already in the display timezone".
    """
    tool = FutureTaskTool()
    job = _job("job-1")
    job.next_run_time = datetime(2026, 1, 1, 0, 0)
    cron_mgr = SimpleNamespace(list_jobs=AsyncMock(return_value=[job]))

    result = await tool.call(
        _context(cron_mgr, tz_name="Asia/Shanghai"),
        action="list",
    )

    assert "2026-01-01 08:00:00+08:00" in result


@pytest.mark.asyncio
async def test_future_task_list_localizes_naive_utc_next_run_time_to_new_york():
    """List mode should honor a differently configured IANA timezone."""
    tool = FutureTaskTool()
    job = _job("job-1")
    job.next_run_time = datetime(2026, 1, 1, 0, 0)
    cron_mgr = SimpleNamespace(list_jobs=AsyncMock(return_value=[job]))

    result = await tool.call(
        _context(cron_mgr, tz_name="America/New_York"),
        action="list",
    )

    assert "2025-12-31 19:00:00-05:00" in result


@pytest.mark.asyncio
async def test_future_task_list_falls_back_when_timezone_invalid():
    """An invalid configured timezone should not crash the tool."""
    tool = FutureTaskTool()
    job = _job("job-1")
    job.next_run_time = datetime(2026, 1, 1, 0, 0)
    cron_mgr = SimpleNamespace(list_jobs=AsyncMock(return_value=[job]))

    result = await tool.call(
        _context(cron_mgr, tz_name="Not/AZone"),
        action="list",
    )

    assert "job-1" in result


@pytest.mark.asyncio
async def test_future_task_create_passes_config_timezone_to_scheduler():
    """Create mode should forward the configured timezone so recurring jobs don't
    silently use the server's local timezone."""
    tool = FutureTaskTool()
    created_job = SimpleNamespace(
        job_id="job-1",
        name="active_agent_task",
        next_run_time=None,
    )
    cron_mgr = SimpleNamespace(
        add_active_job=AsyncMock(return_value=created_job),
        get_next_run_time=MagicMock(return_value=datetime(2026, 1, 1, 0, 0)),
    )

    result = await tool.call(
        _context(cron_mgr, tz_name="Asia/Shanghai"),
        action="create",
        cron_expression="0 8 * * *",
        note="daily reminder",
    )

    cron_mgr.add_active_job.assert_awaited_once()
    _, call_kwargs = cron_mgr.add_active_job.call_args
    assert call_kwargs["timezone"] == "Asia/Shanghai"
    cron_mgr.get_next_run_time.assert_called_once_with("job-1")
    assert "2026-01-01 08:00:00+08:00" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("authorization", ["restricted_key", "runtime_member", "admin"])
async def test_future_task_create_persists_permission_ceiling(authorization):
    """Scheduled tasks retain effective permissions across later execution."""
    cron_mgr = SimpleNamespace(
        add_active_job=AsyncMock(return_value=_job("job-1")),
        get_next_run_time=lambda _: None,
    )
    context = _context(cron_mgr, sender_id="admin")
    context.context.event.role = "admin"
    context.context.event.get_extra = lambda _: (
        False if authorization == "restricted_key" else None
    )
    if authorization == "runtime_member":
        context.context.permissions = AgentPermissions(AgentRole.MEMBER)
    await FutureTaskTool().call(
        context, action="create", cron_expression="0 8 * * *", note="daily reminder"
    )
    payload = cron_mgr.add_active_job.await_args.kwargs["payload"]
    assert payload["allow_admin_role"] is (authorization == "admin")


@pytest.mark.asyncio
async def test_future_task_create_localizes_next_run_for_new_york():
    """Create mode's reported next-run time should reflect a non-Shanghai tz too."""
    tool = FutureTaskTool()
    created_job = SimpleNamespace(
        job_id="job-1",
        name="active_agent_task",
        next_run_time=None,
    )
    cron_mgr = SimpleNamespace(
        add_active_job=AsyncMock(return_value=created_job),
        get_next_run_time=MagicMock(return_value=datetime(2026, 1, 1, 0, 0)),
    )

    result = await tool.call(
        _context(cron_mgr, tz_name="America/New_York"),
        action="create",
        cron_expression="0 8 * * *",
        note="daily reminder",
    )

    _, call_kwargs = cron_mgr.add_active_job.call_args
    assert call_kwargs["timezone"] == "America/New_York"
    assert "2025-12-31 19:00:00-05:00" in result


@pytest.mark.asyncio
async def test_future_task_create_falls_back_to_run_at_when_scheduler_has_no_time():
    """If the scheduler has not registered a next-run time yet (e.g. run_once
    scheduled far in the future), create mode should fall back to displaying
    the user-supplied run_at instead of the literal string 'None'."""
    tool = FutureTaskTool()
    created_job = SimpleNamespace(
        job_id="job-1",
        name="active_agent_task",
        next_run_time=None,
    )
    cron_mgr = SimpleNamespace(
        add_active_job=AsyncMock(return_value=created_job),
        get_next_run_time=MagicMock(return_value=None),
    )

    result = await tool.call(
        _context(cron_mgr, tz_name="Asia/Shanghai"),
        action="create",
        run_once=True,
        run_at="2026-02-02T08:00:00+08:00",
        note="one-time reminder",
    )

    assert "2026-02-02 08:00:00+08:00" in result


def _raw_job(
    job_id: str,
    *,
    payload: dict | None = None,
    job_type: str = "active_agent",
):
    """A job row without the convenience defaults of ``_job``."""
    return SimpleNamespace(
        job_id=job_id,
        name=f"name-{job_id}",
        job_type=job_type,
        run_once=False,
        cron_expression="0 8 * * *",
        enabled=True,
        next_run_time=None,
        payload=payload or {},
    )


@pytest.mark.asyncio
async def test_future_task_edit_reports_foreign_job_from_another_session():
    """A job from another session is still "not yours", without group wording."""
    tool = FutureTaskTool()
    existing_job = _job("job-1", umo="test:group:other", sender_id="user-1")
    cron_mgr = SimpleNamespace(
        db=SimpleNamespace(get_cron_job=AsyncMock(return_value=existing_job)),
        update_job=AsyncMock(),
    )

    result = await tool.call(
        _context(cron_mgr, sender_id="user-1"),
        action="edit",
        job_id="job-1",
        note="nope",
    )

    assert result == (
        "error: cron job job-1 was not created by you, so you cannot edit it. "
        "Only whoever created it can edit it."
    )
    cron_mgr.update_job.assert_not_awaited()


@pytest.mark.asyncio
async def test_future_task_list_includes_other_members_group_tasks():
    """Regular members see everyone's tasks in the current group."""
    tool = FutureTaskTool()
    own_job = _job("own-job", sender_id="user-1")
    other_member_job = _job("other-member-job", sender_id="user-2")
    cron_mgr = SimpleNamespace(
        list_jobs=AsyncMock(return_value=[own_job, other_member_job])
    )

    result = await tool.call(_context(cron_mgr, sender_id="user-1"), action="list")

    assert "own-job" in result
    assert "other-member-job" in result
    assert "creator=user-1" in result
    assert "creator=user-2" in result
    assert "Note:" not in result


@pytest.mark.asyncio
async def test_future_task_list_shows_group_tasks_when_none_are_owned():
    """A member without tasks can still list other members' group tasks."""
    tool = FutureTaskTool()
    other_member_job = _job("other-member-job", sender_id="user-2")
    cron_mgr = SimpleNamespace(list_jobs=AsyncMock(return_value=[other_member_job]))

    result = await tool.call(_context(cron_mgr, sender_id="user-1"), action="list")

    assert "other-member-job" in result
    assert "creator=user-2" in result
    assert "No cron jobs found." not in result
    assert "Note:" not in result


@pytest.mark.asyncio
async def test_future_task_list_has_no_note_when_nothing_is_hidden():
    """No hidden tasks -> no note, the plain answer is enough."""
    tool = FutureTaskTool()
    cron_mgr = SimpleNamespace(list_jobs=AsyncMock(return_value=[_job("own-job")]))

    result = await tool.call(_context(cron_mgr, sender_id="user-1"), action="list")

    assert "Note:" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload", [{}, {"session": "test:group:other"}, {"session": "test:private:shared"}]
)
async def test_future_task_list_excludes_jobs_outside_current_group(payload):
    """Only jobs explicitly assigned to the current group are visible.

    Args:
        payload: A job payload without the current group's session.
    """
    tool = FutureTaskTool()
    other_session_job = _raw_job("other-session-job", payload=payload)
    cron_mgr = SimpleNamespace(list_jobs=AsyncMock(return_value=[other_session_job]))

    result = await tool.call(_context(cron_mgr, sender_id="user-1"), action="list")

    assert result == "No cron jobs found."


@pytest.mark.asyncio
async def test_future_task_list_includes_basic_job_in_the_group():
    """A basic job assigned to the current group is visible to members."""
    tool = FutureTaskTool()
    basic_job = _raw_job(
        "basic-job",
        job_type="basic",
        payload={"session": "test:group:shared", "handler_arg": "x"},
    )
    cron_mgr = SimpleNamespace(list_jobs=AsyncMock(return_value=[basic_job]))

    result = await tool.call(_context(cron_mgr, sender_id="user-1"), action="list")

    assert "basic-job" in result
    assert "creator=unknown" in result
    assert "Note:" not in result


@pytest.mark.asyncio
async def test_future_task_list_includes_group_jobs_without_a_creator():
    """Dashboard or legacy jobs assigned to the group remain visible."""
    tool = FutureTaskTool()
    orphan_job = _raw_job(
        "orphan-job",
        payload={"session": "test:group:shared", "origin": "api"},
    )
    cron_mgr = SimpleNamespace(list_jobs=AsyncMock(return_value=[orphan_job]))

    result = await tool.call(_context(cron_mgr, sender_id="user-1"), action="list")

    assert "orphan-job" in result
    assert "creator=unknown" in result
    assert "Note:" not in result


@pytest.mark.asyncio
async def test_future_task_delete_explains_jobs_without_a_creator():
    """A job with no recorded creator must not be blamed on another member."""
    tool = FutureTaskTool()
    orphan_job = _raw_job(
        "orphan-job",
        payload={"session": "test:group:shared", "origin": "api"},
    )
    cron_mgr = SimpleNamespace(
        db=SimpleNamespace(get_cron_job=AsyncMock(return_value=orphan_job)),
        delete_job=AsyncMock(),
    )

    result = await tool.call(
        _context(cron_mgr, sender_id="user-1"),
        action="delete",
        job_id="orphan-job",
    )

    assert result == (
        "error: cron job orphan-job has no chat member as its creator (it was "
        "created outside this chat, e.g. from the dashboard), so you cannot "
        "delete it here."
    )
    cron_mgr.delete_job.assert_not_awaited()
