"""Behavioral boundaries shared by Core and registered agent runtimes."""

import asyncio
import subprocess
import sys
from contextlib import asynccontextmanager
from textwrap import dedent

import pytest

from astrbot.core.agent_permissions import (
    AgentPermissions,
    AgentRole,
    Principal,
    PrincipalType,
)
from astrbot.core.computer import computer_client
from astrbot.core.execution_services import (
    ExecutionServices,
    refresh_execution_services,
)
from astrbot.core.workspace import resolver


def test_services_without_builtin_runtime(tmp_path):
    script = dedent("""
        import asyncio
        import sys
        from unittest.mock import patch


        class NoNative:
            def find_spec(self, fullname, path=None, target=None):
                if fullname.startswith("astrbot.core.astr_agent_runtime"):
                    raise AssertionError(fullname)


        sys.meta_path.insert(0, NoNative())
        from astrbot.core.agent.runtime import AgentRuntime
        from astrbot.core.agent_permissions import (
            AgentPermissions,
            Principal,
            PrincipalType,
        )
        from astrbot.core.computer import computer_client
        from astrbot.core.execution_services import ExecutionServices, TaskSource
        from astrbot.core.workspace import resolver


        class Worker(AgentRuntime):
            async def open_session(self, **kwargs):
                raise AssertionError("No turn or chat session required")

            async def close(self):
                await self.services.close()

            async def process(self, source):
                async with self.services.open_context(source) as ctx:
                    await ctx.computer.python(
                        "from pathlib import Path;Path('result.csv').write_text('data')"
                    )
                    assert (await ctx.computer.exec("echo done > complete"))[
                        "exit_code"
                    ] == 0
                    assert await ctx.workspace.read("result.csv") == "data"
                    assert (await ctx.computer.fs.read("complete")).strip() == "done"
                    return ctx.computer


        async def denied(operation):
            try:
                await operation
            except PermissionError:
                return
            raise AssertionError("Unexpected authorization")


        async def run():
            worker = Worker()
            role = dict(
                workspace_access="read_write",
                filesystem_scope="host",
                allow_network=True,
                allow_execution=True,
            )
            settings = dict(
                computer_use_runtime="none",
                computer_use_local_permissions={"member": role},
            )
            config = dict(provider_settings=settings, agent={"runtime": "worker"})
            services = ExecutionServices(lambda umo: config, {"worker": worker})
            worker.services = services.for_runtime("worker")
            caller = AgentPermissions(principal=Principal(PrincipalType.USER, "alice"))
            umo = "test:FriendMessage:alice"
            active = True
            try:
                await denied(worker.process(TaskSource()))
                async with services.dispatch(
                    "worker", umo, caller, active=lambda: active
                ) as source:
                    async with worker.services.open_context(source) as ctx:
                        await ctx.workspace.write("a.csv", "a")
                        assert await ctx.workspace.edit("a.csv", "a", "b") == 1
                        await denied(ctx.workspace.write("../sibling", "blocked"))
                        assert computer_client.local_booter is None
                        assert not computer_client.session_booter
                        settings["computer_use_runtime"] = "local"
                        stale = await worker.process(source)
                        await denied(stale.exec("echo later"))
                        controls = await ctx.computer.sessions()
                        async with ctx.workspace.open_storage() as retained:
                            role["workspace_access"] = "read_only"
                            await denied(retained.write("a.csv", "denied"))
                            await denied(ctx.computer.exec("echo denied"))
                            await denied(controls.list_sessions())
                            assert await retained.read("a.csv") == "b"
                            active = False
                            await denied(retained.read("a.csv"))
                await denied(worker.process(source))
            finally:
                await services.close()
            assert (
                resolver.default_workspace_root(umo) / "result.csv"
            ).read_text() == "data"
            assert computer_client.local_booter is None


        with patch.object(
            resolver, "get_astrbot_workspaces_path", return_value=sys.argv[1]
        ):
            asyncio.run(run())
    """)
    subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)], check=True, timeout=60
    )


@pytest.mark.asyncio
async def test_delegation_ceiling_and_retained_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(resolver, "get_astrbot_workspaces_path", lambda: str(tmp_path))
    roles = {
        "member": {"workspace_access": "read_only"},
        "admin": {"workspace_access": "read_write"},
    }
    config = {
        "admins_id": ["alice"],
        "provider_settings": {"computer_use_local_permissions": roles},
    }
    services = ExecutionServices(lambda _: config, {"a": object(), "b": object()})
    user = Principal(PrincipalType.USER, "alice")
    umo = "test:FriendMessage:alice"
    try:
        async with services.dispatch(
            None, umo, AgentPermissions(AgentRole.ADMIN, user), active=lambda: True
        ) as source:
            async with services.open_context(source) as core:
                await core.workspace.write("report.csv", "private")
                async with core.workspace.open_storage() as storage:
                    config["admins_id"].clear()
                    with pytest.raises(PermissionError):
                        await storage.edit("report.csv", "private", "changed")
                    assert await storage.read("report.csv") == "private"
                    roles["member"]["workspace_access"] = "off"
                    with pytest.raises(PermissionError):
                        await storage.read("report.csv")
        roles["member"]["workspace_access"] = "read_only"
        config["admins_id"].append("alice")
        for principal in [user, Principal(PrincipalType.SYSTEM, "scheduler")]:
            async with services.dispatch(
                "a", umo, AgentPermissions(principal=principal), active=lambda: True
            ) as source:
                async with services.for_runtime("a").open_context(source) as ctx:
                    assert ctx.permissions.principal == principal
                    with pytest.raises(PermissionError):
                        await ctx.workspace.write("report.csv", "no elevation")
                with pytest.raises(PermissionError):
                    async with services.for_runtime("b").open_context(source):
                        pytest.fail("Borrowed another runtime's task")
        assert resolver.default_workspace_root(
            "test:friend:a/b"
        ) != resolver.default_workspace_root("test:friend:a_b")
    finally:
        await services.close()


@pytest.mark.asyncio
async def test_remote_session_reuse_switch_and_queued_revocation(tmp_path, monkeypatch):
    monkeypatch.setattr(resolver, "get_astrbot_workspaces_path", lambda: str(tmp_path))
    instances = []
    starting = asyncio.Event()
    resume = asyncio.Event()

    class Sandbox:
        capabilities = ("filesystem", "shell")
        provider_name = "shipyard_neo"

        def __init__(self):
            self.fs = self.shell = self
            self.retired = False
            self.files = {"report.csv": "remote"}
            self.commands = []
            instances.append(self)

        async def boot(self, key):
            self.key = key
            starting.set()
            await resume.wait()

        async def available(self):
            return not self.retired

        async def read_file(self, path, **options):
            return {"success": True, "content": self.files[path]}

        async def exec(self, command, **options):
            self.commands.append(command)
            return {"exit_code": 0}

        async def discard(self):
            self.retired = True

        shutdown = discard

    monkeypatch.setattr(computer_client, "create_session_booter", lambda *_: Sandbox())
    role = {"workspace_access": "read_write", "allow_sandbox_execution": True}
    config = {
        "agent": {"runtime": "a"},
        "provider_settings": {
            "computer_use_runtime": "sandbox",
            "computer_use_require_admin": False,
            "computer_use_local_permissions": {"member": role},
        },
    }
    umo = "test:FriendMessage:alice"
    services = ExecutionServices(lambda _: config, {"a": object(), "b": object()})
    caller = AgentPermissions(principal=Principal(PrincipalType.USER, "alice"))

    @asynccontextmanager
    async def task(name):
        async with services.dispatch(name, umo, caller, active=lambda: True) as source:
            async with services.for_runtime(name).open_context(source) as ctx:
                yield ctx

    try:
        async with task("a") as a:
            await a.workspace.write("report.csv", "local")
            assert not instances
            pending = asyncio.create_task(a.computer.exec("first"))
            await asyncio.wait_for(starting.wait(), 5)
            queued = asyncio.create_task(a.computer.exec("queued"))
            await asyncio.sleep(0)
            role["workspace_access"] = "read_only"
            resume.set()
            for work in (pending, queued):
                with pytest.raises(PermissionError):
                    await work
            assert not instances[0].commands
            assert await a.computer.fs.read("report.csv") == "remote"
            remote = instances[-1]
            remote.files.clear()
            with pytest.raises(KeyError):
                await a.computer.fs.read("report.csv")
            assert await a.workspace.read("report.csv") == "local"
            count = len(instances)
            role.update(workspace_access="read_write", allow_sandbox_execution=False)
            with pytest.raises(PermissionError):
                await a.computer.exec("no grant")
            role["allow_sandbox_execution"] = True
            async with task("a") as other:
                await other.computer.exec("reused")
                assert len(instances) == count
                assert remote.commands == ["reused"]
            async with task("b") as delegate:
                await delegate.computer.exec("isolated")
                assert instances[-1].key != remote.key
                assert not remote.retired
                config["agent"]["runtime"] = "b"
                await refresh_execution_services(umo)
                assert remote.retired and not instances[-1].retired
                assert await delegate.workspace.read("report.csv") == "local"
                config["agent"]["runtime"] = "a"
                await refresh_execution_services(umo)
                with pytest.raises(PermissionError):
                    await a.computer.exec("stale")
            async with task("a") as fresh:
                await fresh.computer.exec("new")
                assert instances[-1].key != remote.key
    finally:
        resume.set()
        await services.close()
    assert all(instance.retired for instance in instances)
