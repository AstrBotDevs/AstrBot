from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock

import pytest

from astrbot.core.astr_agent_runtime.computer import computer_client
from astrbot.core.astr_agent_runtime.computer.booters.base import ComputerBooter
from tests.test_plugin_manager import resource_preferences as resource_preferences


def _extract_embedded_python(command: str) -> str:
    start_marker = "$PYBIN - <<'PY'\n"
    end_marker = "\nPY"
    start = command.find(start_marker)
    assert start != -1
    start += len(start_marker)
    end = command.rfind(end_marker)
    assert end != -1
    return command[start:end]


class _FakeShell:
    def __init__(self, sync_payload_json: str):
        self.sync_payload_json = sync_payload_json
        self.commands: list[str] = []

    async def exec(self, command: str, **kwargs):
        _ = kwargs
        self.commands.append(command)
        if "PYBIN" in command and "managed_skills" in command:
            return {
                "success": True,
                "stdout": self.sync_payload_json,
                "stderr": "",
                "exit_code": 0,
            }
        return {"success": True, "stdout": "", "stderr": "", "exit_code": 0}


class _FakeBooter:
    def __init__(self, sync_payload_json: str):
        self.shell = _FakeShell(sync_payload_json)
        self.uploads: list[tuple[str, str]] = []

    async def upload_file(self, path: str, file_name: str) -> dict:
        self.uploads.append((path, file_name))
        return {"success": True}


@pytest.fixture(autouse=True)
def _isolate_builtin_plugin_skills(monkeypatch, tmp_path: Path) -> None:
    builtin_plugins_root = tmp_path / "builtin_plugins"
    builtin_plugins_root.mkdir()
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_builtin_plugin_path",
        lambda: str(builtin_plugins_root),
    )


def test_sync_skills_keeps_builtin_skills_when_local_is_empty(
    monkeypatch, tmp_path: Path
):
    skills_root = tmp_path / "skills"
    plugins_root = tmp_path / "plugins"
    temp_root = tmp_path / "temp"
    skills_root.mkdir(parents=True, exist_ok=True)
    plugins_root.mkdir(parents=True, exist_ok=True)
    temp_root.mkdir(parents=True, exist_ok=True)

    captured = {"skills": None}

    def _fake_set_cache(self, skills):
        captured["skills"] = skills

    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.computer.computer_client.get_astrbot_skills_path",
        lambda: str(skills_root),
    )
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_plugin_path",
        lambda: str(plugins_root),
    )
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.computer.computer_client.get_astrbot_temp_path",
        lambda: str(temp_root),
    )
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.computer.computer_client.SkillManager.set_sandbox_skills_cache",
        _fake_set_cache,
    )

    booter = _FakeBooter(
        '{"skills":[{"name":"python-sandbox","description":"ship","path":"skills/python-sandbox/SKILL.md"}]}'
    )
    asyncio.run(computer_client._sync_skills_to_sandbox(cast(ComputerBooter, booter)))

    assert booter.uploads == []
    assert any(cmd == "rm -f skills/skills.zip" for cmd in booter.shell.commands)
    assert captured["skills"] == [
        {
            "name": "python-sandbox",
            "description": "ship",
            "path": "skills/python-sandbox/SKILL.md",
        }
    ]


def test_sync_skills_uses_managed_strategy_instead_of_wiping_all(
    monkeypatch,
    tmp_path: Path,
):
    skills_root = tmp_path / "skills"
    temp_root = tmp_path / "temp"
    skill_dir = skills_root / "custom-agent-skill"
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_dir.joinpath("SKILL.md").write_text("# demo", encoding="utf-8")
    temp_root.mkdir(parents=True, exist_ok=True)

    captured = {"skills": None}

    def _fake_set_cache(self, skills):
        captured["skills"] = skills

    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.computer.computer_client.get_astrbot_skills_path",
        lambda: str(skills_root),
    )
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.computer.computer_client.get_astrbot_temp_path",
        lambda: str(temp_root),
    )
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.computer.computer_client.SkillManager.set_sandbox_skills_cache",
        _fake_set_cache,
    )

    booter = _FakeBooter(
        '{"skills":[{"name":"custom-agent-skill","description":"","path":"skills/custom-agent-skill/SKILL.md"}]}'
    )
    asyncio.run(computer_client._sync_skills_to_sandbox(cast(ComputerBooter, booter)))

    assert len(booter.uploads) == 1
    assert booter.uploads[0][1] == "skills/skills.zip"
    assert not any(
        "find skills -mindepth 1 -delete" in cmd for cmd in booter.shell.commands
    )
    assert captured["skills"] == [
        {
            "name": "custom-agent-skill",
            "description": "",
            "path": "skills/custom-agent-skill/SKILL.md",
        }
    ]


@pytest.mark.asyncio
async def test_sync_and_persona_resolve_same_named_skills_by_source(
    monkeypatch,
    tmp_path: Path,
    resource_preferences,
):
    import astrbot.core.star.star as star_module
    from astrbot.core.astr_agent_runtime.main_agent.persona import apply_skills
    from astrbot.core.provider.entities import ProviderRequest
    from astrbot.core.skills import skill_manager
    from astrbot.core.star import agent_capabilities
    from astrbot.core.star.star import PluginRuntimeKind, StarMetadata
    from astrbot.dashboard.services.skills_service import SkillsService

    skills_root = tmp_path / "skills"
    plugins_root = tmp_path / "plugins"
    temp_root = tmp_path / "temp"
    sandbox = tmp_path / "sandbox"
    sandbox_skills = sandbox / "skills"
    active_plugins = [
        StarMetadata(
            name="demo", author=author, root_dir_name=f"{author}_demo", activated=True
        )
        for author in ("alice", "bob")
    ]
    cached = tmp_path.resolve() / "cache" / "verified"
    remote = StarMetadata(
        name="demo",
        author="carol",
        root_dir_name="remote",
        runtime_kind=PluginRuntimeKind.SDK,
        _external=True,
        skills={"demo-skill": cached},
    )
    active_plugins.append(remote)
    host_files = {
        cached / "SKILL.md": "Remote skill",
        skills_root / "demo-skill" / "SKILL.md": "Local skill",
        plugins_root / "alice_demo/skills/demo-skill/skill.md": "Alice skill",
        plugins_root / "bob_demo/skills/demo-skill/SKILL.md": "Bob skill",
        sandbox_skills / "builtin" / "SKILL.md": "Built-in skill",
        sandbox_skills / "old-managed-skill" / "SKILL.md": "Old managed skill",
    }
    for path, description in host_files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\ndescription: {description}\n---\n", encoding="utf-8")
    (cached / "scripts").mkdir()
    (cached / "scripts" / "run.py").write_bytes(b"print(1)")
    (sandbox_skills / ".astrbot_managed_skills.json").write_text(
        '{"managed_skills":["old-managed-skill"]}', encoding="utf-8"
    )

    monkeypatch.setattr(computer_client, "get_astrbot_skills_path", lambda: skills_root)
    monkeypatch.setattr(computer_client, "get_astrbot_temp_path", lambda: temp_root)
    monkeypatch.setattr(skill_manager, "get_astrbot_skills_path", lambda: skills_root)
    monkeypatch.setattr(skill_manager, "get_astrbot_plugin_path", lambda: plugins_root)
    monkeypatch.setattr(skill_manager, "get_astrbot_data_path", lambda: tmp_path)
    monkeypatch.setattr(skill_manager, "sp", resource_preferences)
    monkeypatch.setattr(star_module, "star_registry", active_plugins)
    monkeypatch.setattr(agent_capabilities, "star_registry", active_plugins)
    booter = _FakeBooter("")

    async def run_sandbox_command(command: str):
        if command == "mkdir -p skills":  # already created by the sandbox fixture
            return {"success": True}
        result = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", _extract_embedded_python(command)],
            cwd=sandbox,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        return {"success": True, "stdout": result.stdout}

    async def upload_bundle(path: str, file_name: str):
        shutil.copyfile(path, sandbox / file_name)
        return {"success": True}

    monkeypatch.setattr(booter.shell, "exec", run_sandbox_command)
    monkeypatch.setattr(booter, "upload_file", upload_bundle)
    manager = skill_manager.SkillManager()
    Path(manager.sandbox_skills_cache_path).write_text(
        '{"version":1,"skills":[{"name":"demo-skill","path":"skills/demo-skill/SKILL.md"}]}',
        encoding="utf-8",
    )
    legacy_skills = manager.list_skills(runtime="sandbox", include_same_names=True)
    assert len(legacy_skills) == 4
    assert all(not skill.sandbox_exists for skill in legacy_skills if skill.plugin_id)

    await computer_client._sync_skills_to_sandbox(cast(ComputerBooter, booter))

    skills = manager.list_skills(runtime="sandbox", include_same_names=True)
    assert len(skills) == 5
    assert all(skill.sandbox_exists for skill in skills)
    assert not (sandbox_skills / "old-managed-skill").exists()
    assert {skill.description for skill in skills} == {
        "Local skill",
        "Alice skill",
        "Bob skill",
        "Remote skill",
        "Built-in skill",
    }
    by_description = {skill.description: skill for skill in skills}
    for skill in by_description.values():
        assert skill.description in Path(skill.path).read_text(encoding="utf-8")

    remote_skill = by_description["Remote skill"]
    script = Path(remote_skill.path).parent / "scripts" / "run.py"
    assert script.read_bytes() == b"print(1)"

    alice = {
        "kind": "skill",
        "source": "plugin",
        "source_id": "alice/demo",
        "items": ["demo-skill"],
    }
    bob = {**alice, "source_id": "bob/demo", "items": None}
    cases = (
        (None, ("Local skill", "Alice skill", "Bob skill", "Remote skill")),
        ([alice], ("Alice skill",)),
        ([{**alice, "source_id": "carol/demo"}], ("Remote skill",)),
        (["demo-skill", alice, bob], ("Alice skill", "Bob skill")),
    )
    for selection, expected in cases:
        req = ProviderRequest(system_prompt="")
        await apply_skills(
            req,
            {"computer_use_runtime": "sandbox"},
            None,
            None,
            allowed_skills=selection,
        )
        assert req.system_prompt.count("\n  File: ") == len(expected) + 1
        for description in (*expected, "Built-in skill"):
            skill = by_description[description]
            duplicate = skill.name == "demo-skill" and len(expected) > 1
            label = f" ({skill.plugin_id or 'local'})" if duplicate else ""
            assert (
                f"**{skill.name}{label}**: {description}\n  File: `{skill.path}`"
                in req.system_prompt
            )

    active_plugins[0].activated = False
    await computer_client._sync_skills_to_sandbox(cast(ComputerBooter, booter))
    selected = by_description["Alice skill"]
    assert not Path(selected.path).exists()
    assert all(Path(skill.path).exists() for skill in skills if skill != selected)

    # A dashboard switch affects already running sandboxes, not only new boots.
    monkeypatch.setattr(booter, "available", AsyncMock(return_value=True), raising=False)
    monkeypatch.setattr(computer_client, "session_booter", {"session": booter})
    service = SkillsService(None, demo_mode=False)
    for active in (False, True):
        await service.update_skill({
            "name": remote_skill.name,
            "resource_key": remote_skill.resource_ref.key,
            "active": active,
        })
        assert script.is_file() is active

    # A reconnect can revoke a Skill after the current turn was prepared.
    remote.skills = None
    await computer_client._sync_skills_to_sandbox(cast(ComputerBooter, booter))
    assert not script.exists()
    req = ProviderRequest(system_prompt="")
    await apply_skills(
        req,
        {"computer_use_runtime": "sandbox"},
        None,
        None,
        plugin_skills=[remote_skill],
    )
    assert "Remote skill" not in req.system_prompt


def test_sync_skills_skips_inactive_plugin_provided_skills(
    monkeypatch,
    tmp_path: Path,
):
    import astrbot.core.star.star as star_module
    from astrbot.core.star.star import StarMetadata

    skills_root = tmp_path / "skills"
    plugins_root = tmp_path / "plugins"
    temp_root = tmp_path / "temp"
    skills_root.mkdir(parents=True, exist_ok=True)
    temp_root.mkdir(parents=True, exist_ok=True)
    plugin_skill_dir = plugins_root / "astrbot_plugin_demo" / "skills" / "demo-skill"
    plugin_skill_dir.mkdir(parents=True)
    plugin_skill_dir.joinpath("SKILL.md").write_text("# demo", encoding="utf-8")

    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.computer.computer_client.get_astrbot_skills_path",
        lambda: str(skills_root),
    )
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_plugin_path",
        lambda: str(plugins_root),
    )
    monkeypatch.setattr(
        "astrbot.core.astr_agent_runtime.computer.computer_client.get_astrbot_temp_path",
        lambda: str(temp_root),
    )
    monkeypatch.setattr(
        star_module,
        "star_registry",
        [
            StarMetadata(
                name="demo",
                root_dir_name="astrbot_plugin_demo",
                activated=False,
            )
        ],
    )

    booter = _FakeBooter('{"skills":[]}')
    asyncio.run(computer_client._sync_skills_to_sandbox(cast(ComputerBooter, booter)))

    assert booter.uploads == []
    assert any(cmd == "rm -f skills/skills.zip" for cmd in booter.shell.commands)


def test_build_scan_command_embedded_python_is_syntax_valid():
    command = computer_client._build_scan_command()
    script = _extract_embedded_python(command)

    compile(script, "<scan_script>", "exec")
