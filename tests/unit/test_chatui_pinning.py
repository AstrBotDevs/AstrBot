import asyncio

import pytest
import pytest_asyncio

from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.dashboard.services.chat_service import ChatService
from astrbot.dashboard.services.chatui_project_service import ChatUIProjectService
from astrbot.dashboard.services.open_api_service import OpenApiService


@pytest_asyncio.fixture
async def db(tmp_path):
    """Yield a database with three conversations of user ``alice``.

    Args:
        tmp_path: Temporary directory holding the database.
    """
    database = SQLiteDatabase(str(tmp_path / "pins.db"))
    await database.initialize()
    # Created oldest first, so "new" leads a list ordered by activity.
    for session_id in ("old", "mid", "new"):
        await database.create_platform_session(creator="alice", session_id=session_id)
        await asyncio.sleep(0.01)
    try:
        yield database
    finally:
        await database.engine.dispose()


async def listed(database, **kwargs) -> list[str]:
    """Return the session IDs of alice's first page of conversations.

    Args:
        database: Database to list from.
        **kwargs: Extra arguments of the paginated listing.

    Returns:
        Session IDs in listing order.
    """
    rows, _ = await database.get_platform_sessions_by_creator_paginated(
        creator="alice", **kwargs
    )
    return [row["session"].session_id for row in rows]


@pytest.mark.asyncio
async def test_pinned_conversation_is_listed_first_without_counting_as_activity(db):
    service = object.__new__(ChatService)
    service.db = db
    assert await listed(db) == ["new", "mid", "old"]
    before = (await db.get_platform_session_by_id("old")).updated_at

    await service.update_session_display_name("alice", "old", None, pinned=True)
    session = await db.get_platform_session_by_id("old")
    assert session.pinned is True
    # Pinning must not look like a new message.
    assert session.updated_at == before
    assert await listed(db, with_pins=True) == ["old", "new", "mid"]
    # The pin survives paging: it leads the first page.
    assert await listed(db, with_pins=True, page_size=1) == ["old"]
    # Without with_pins the order stays by activity alone.
    assert await listed(db) == ["new", "mid", "old"]

    # Unpinned, it goes back to its place by activity.
    await service.update_session_display_name("alice", "old", None, pinned=False)
    assert await listed(db, with_pins=True) == ["new", "mid", "old"]


@pytest.mark.asyncio
async def test_pinned_conversation_leads_its_project(db):
    projects = ChatUIProjectService(db)
    project = await projects.create_project("alice", {"title": "P"})
    for session_id in ("old", "mid", "new"):
        await db.add_session_to_project(session_id, project["project_id"])
    await db.update_platform_session("mid", pinned=True)

    sessions = await projects.get_project_sessions("alice", project["project_id"])
    assert [session["session_id"] for session in sessions] == ["mid", "new", "old"]
    assert [session["pinned"] for session in sessions] == [True, False, False]


@pytest.mark.asyncio
async def test_pinned_project_conversation_is_listed_for_chatui_only(db):
    projects = ChatUIProjectService(db)
    project = await projects.create_project("alice", {"title": "Docs"})
    await db.add_session_to_project("old", project["project_id"])
    await db.add_session_to_project("mid", project["project_id"])
    await db.update_platform_session("old", pinned=True)
    service = object.__new__(OpenApiService)
    service.db = db

    async def sessions(**kwargs) -> list[dict]:
        result = await service.get_chat_sessions(
            username="alice", page_raw=1, page_size_raw=20, platform_id=None, **kwargs
        )
        return result["sessions"]

    # ChatUI's sidebar list keeps the pinned conversation of a project, first
    # and with its project, so the sidebar can show it in the pinned group.
    assert [
        (s["session_id"], s["pinned"], s["project_id"], s["project_title"])
        for s in await sessions(with_pins=True)
    ] == [("old", True, project["project_id"], "Docs"), ("new", False, None, None)]
    # The open API list is unchanged: no project conversations, no pin fields.
    open_api = await sessions()
    assert [s["session_id"] for s in open_api] == ["new"]
    assert "pinned" not in open_api[0]


@pytest.mark.asyncio
async def test_pinned_project_is_listed_first_without_counting_as_activity(db):
    projects = ChatUIProjectService(db)
    first = await projects.create_project("alice", {"title": "First"})
    await asyncio.sleep(0.01)
    await projects.create_project("alice", {"title": "Second"})
    assert first["pinned"] is False
    assert [p["title"] for p in await projects.list_projects("alice")] == [
        "Second",
        "First",
    ]

    await projects.update_project(
        "alice", {"project_id": first["project_id"], "pinned": True}
    )
    listed_projects = await projects.list_projects("alice")
    assert [p["title"] for p in listed_projects] == ["First", "Second"]
    assert listed_projects[0]["pinned"] is True
    assert listed_projects[0]["updated_at"] == first["updated_at"]

    await projects.update_project(
        "alice", {"project_id": first["project_id"], "pinned": False}
    )
    assert [p["title"] for p in await projects.list_projects("alice")] == [
        "Second",
        "First",
    ]
