from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from astrbot.core.astr_agent_runtime.computer import computer_client
from astrbot.core.astr_agent_runtime.computer.booters.base import ComputerBooter
from astrbot.core.astr_agent_runtime.computer.sandbox_registry import sandbox_registry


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

    async def available(self) -> bool:
        return True

    async def shutdown(self, **kwargs) -> None:
        _ = kwargs


@pytest.fixture(autouse=True)
def _isolate_builtin_plugin_skills(monkeypatch, tmp_path: Path) -> None:
    sandbox_registry.clear()
    builtin_plugins_root = tmp_path / "builtin_plugins"
    builtin_plugins_root.mkdir()
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_builtin_plugin_path",
        lambda: str(builtin_plugins_root),
    )
    yield
    sandbox_registry.clear()


def test_sandbox_boot_scan_keeps_builtin_presets_without_uploading_host_skills():
    booter = _FakeBooter(
        '{"managed_skills":[],"skills":[{"name":"python-sandbox","description":"ship","path":"/workspace/skills/python-sandbox/SKILL.md"}]}'
    )
    presets = asyncio.run(
        computer_client._sync_skills_to_sandbox(cast(ComputerBooter, booter))
    )

    assert booter.uploads == []
    assert len(presets) == 1
    assert presets[0].name == "python-sandbox"
    assert presets[0].description == "ship"
    assert presets[0].sandbox_path == "/workspace/skills/python-sandbox/SKILL.md"


def test_sandbox_boot_scan_does_not_upload_local_skills_and_filters_legacy_managed(
    monkeypatch,
    tmp_path: Path,
):
    skills_root = tmp_path / "skills"
    skill_dir = skills_root / "custom-agent-skill"
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_dir.joinpath("SKILL.md").write_text("# demo", encoding="utf-8")

    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_skills_path",
        lambda: str(skills_root),
    )

    booter = _FakeBooter(
        '{"managed_skills":["old-managed-skill"],"skills":['
        '{"name":"old-managed-skill","description":"stale","path":"/workspace/skills/old-managed-skill/SKILL.md"},'
        '{"name":"plugin-copy","description":"stale","path":"/workspace/skills/.astrbot-plugin-skills/abc/plugin-copy/SKILL.md","plugin_dir":"abc"},'
        '{"name":"native-browser","description":"sandbox native","path":"/workspace/skills/native-browser/SKILL.md"}]}'
    )
    presets = asyncio.run(
        computer_client._sync_skills_to_sandbox(cast(ComputerBooter, booter))
    )

    assert booter.uploads == []
    assert [preset.name for preset in presets] == ["native-browser"]


@pytest.mark.asyncio
async def test_catalog_and_persona_resolve_same_named_skills_by_uri(
    monkeypatch,
    tmp_path: Path,
):
    import astrbot.core.star.star as star_module
    from astrbot.core.astr_agent_runtime.main_agent.persona import apply_skills
    from astrbot.core.provider.entities import ProviderRequest
    from astrbot.core.skills import skill_manager
    from astrbot.core.star import agent_capabilities
    from astrbot.core.star.star import StarMetadata

    skills_root = tmp_path / "skills"
    plugins_root = tmp_path / "plugins"
    sandbox = tmp_path / "sandbox"
    sandbox_skills = sandbox / "skills"
    active_plugins = [
        StarMetadata(
            name="demo", author=author, root_dir_name=f"{author}_demo", activated=True
        )
        for author in ("alice", "bob")
    ]
    host_files = {
        skills_root / "demo-skill" / "SKILL.md": "Local skill",
        plugins_root / "alice_demo/skills/demo-skill/skill.md": "Alice skill",
        plugins_root / "bob_demo/skills/demo-skill/SKILL.md": "Bob skill",
        sandbox_skills / "builtin" / "SKILL.md": "Built-in skill",
        sandbox_skills / "old-managed-skill" / "SKILL.md": "Old managed skill",
    }
    for path, description in host_files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\ndescription: {description}\n---\n", encoding="utf-8")
    (sandbox_skills / ".astrbot_managed_skills.json").write_text(
        '{"managed_skills":["old-managed-skill"]}', encoding="utf-8"
    )

    monkeypatch.setattr(skill_manager, "get_astrbot_skills_path", lambda: skills_root)
    monkeypatch.setattr(skill_manager, "get_astrbot_plugin_path", lambda: plugins_root)
    monkeypatch.setattr(skill_manager, "get_astrbot_data_path", lambda: tmp_path)
    monkeypatch.setattr(star_module, "star_registry", active_plugins)
    monkeypatch.setattr(agent_capabilities, "star_registry", active_plugins)
    booter = _FakeBooter("")

    async def run_sandbox_command(command: str):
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

    monkeypatch.setattr(booter.shell, "exec", run_sandbox_command)

    presets = await computer_client._sync_skills_to_sandbox(
        cast(ComputerBooter, booter)
    )
    assert booter.uploads == []
    instance = computer_client.register_session_sandbox(
        "sess:1",
        cast(ComputerBooter, booter),
        preset_skills=presets,
        sandbox_id="sbx-alpha01",
    )

    manager = skill_manager.SkillManager()
    skills = manager.list_skills(
        runtime="sandbox", include_same_names=True, session_id="sess:1"
    )
    assert len(skills) == 4
    assert {skill.description for skill in skills} == {
        "Local skill",
        "Alice skill",
        "Bob skill",
        "Built-in skill",
    }
    assert len({skill.entry_uri for skill in skills}) == 4
    by_description = {skill.description: skill for skill in skills}
    assert (
        by_description["Local skill"].entry_uri
        == "astrbot://skill/data/demo-skill/SKILL.md"
    )
    assert by_description["Built-in skill"].entry_uri == (
        f"astrbot://skill/sandbox/{instance.sandbox_id}/builtin/SKILL.md"
    )

    alice = {
        "kind": "skill",
        "source": "plugin",
        "source_id": "alice/demo",
        "items": ["demo-skill"],
    }
    bob = {**alice, "source_id": "bob/demo", "items": None}
    fake_event = SimpleNamespace(unified_msg_origin="sess:1")
    cases = (
        (None, ("Local skill", "Alice skill", "Bob skill")),
        ([alice], ("Alice skill",)),
        (["demo-skill", alice, bob], ("Alice skill", "Bob skill")),
    )
    for selection, expected in cases:
        req = ProviderRequest(system_prompt="")
        catalog = await apply_skills(
            req,
            {"computer_use_runtime": "sandbox"},
            None,
            fake_event,
            allowed_skills=selection,
        )
        assert len(catalog) == len(expected) + 1
        assert req.system_prompt.count("\n  URI: ") == len(expected) + 1
        for description in (*expected, "Built-in skill"):
            skill = by_description[description]
            assert f"URI: `{skill.entry_uri}`" in req.system_prompt
        # Host absolute paths and sandbox absolute paths must never leak into prompts.
        assert str(skills_root).replace("\\", "/") not in req.system_prompt
        assert str(sandbox_skills).replace("\\", "/") not in req.system_prompt


def test_sync_skills_never_uploads_inactive_or_active_plugin_skills(
    monkeypatch,
    tmp_path: Path,
):
    import astrbot.core.star.star as star_module
    from astrbot.core.star.star import StarMetadata

    skills_root = tmp_path / "skills"
    plugins_root = tmp_path / "plugins"
    skills_root.mkdir(parents=True, exist_ok=True)
    plugin_skill = (
        plugins_root / "astrbot_plugin_disabled" / "skills" / "disabled-skill"
    )
    plugin_skill.mkdir(parents=True, exist_ok=True)
    plugin_skill.joinpath("SKILL.md").write_text(
        "---\ndescription: Disabled plugin skill\n---\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_skills_path",
        lambda: str(skills_root),
    )
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_plugin_path",
        lambda: str(plugins_root),
    )
    monkeypatch.setattr(
        star_module,
        "star_registry",
        [
            StarMetadata(
                name="disabled",
                root_dir_name="astrbot_plugin_disabled",
                activated=False,
            )
        ],
    )

    booter = _FakeBooter('{"managed_skills":[],"skills":[]}')
    presets = asyncio.run(
        computer_client._sync_skills_to_sandbox(cast(ComputerBooter, booter))
    )

    assert booter.uploads == []
    assert presets == ()
