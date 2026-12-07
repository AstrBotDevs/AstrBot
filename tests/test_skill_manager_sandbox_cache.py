from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from astrbot.core.astr_agent_runtime.computer.booters.base import ComputerBooter
from astrbot.core.astr_agent_runtime.computer.sandbox_registry import (
    SandboxPresetSkill,
    sandbox_registry,
)
from astrbot.core.skills.skill_manager import SkillManager


def _write_skill(root: Path, name: str, description: str) -> None:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_dir.joinpath("SKILL.md").write_text(
        f"---\ndescription: {description}\n---\n# {name}\n",
        encoding="utf-8",
    )


@pytest.fixture(autouse=True)
def _isolate_plugin_skills(monkeypatch, tmp_path: Path) -> None:
    sandbox_registry.clear()
    plugins_root = tmp_path / "plugins"
    builtin_plugins_root = tmp_path / "builtin_plugins"
    plugins_root.mkdir()
    builtin_plugins_root.mkdir()
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_plugin_path",
        lambda: str(plugins_root),
    )
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_builtin_plugin_path",
        lambda: str(builtin_plugins_root),
    )
    yield
    sandbox_registry.clear()


def test_list_skills_uses_per_instance_sandbox_presets_and_ignores_stale_global_cache(
    monkeypatch, tmp_path: Path
):
    data_dir = tmp_path / "data"
    temp_dir = tmp_path / "temp"
    skills_root = tmp_path / "skills"
    data_dir.mkdir(parents=True, exist_ok=True)
    temp_dir.mkdir(parents=True, exist_ok=True)
    skills_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_data_path",
        lambda: str(data_dir),
    )
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_temp_path",
        lambda: str(temp_dir),
    )

    mgr = SkillManager(skills_root=str(skills_root))
    _write_skill(skills_root, "custom-local", "local description")

    # Stale global sandbox cache entries must never pollute URI source resolution.
    mgr.set_sandbox_skills_cache(
        [
            {
                "name": "stale-ghost",
                "description": "stale cache entry",
                "path": "/app/skills/stale-ghost/SKILL.md",
            }
        ]
    )

    fake_booter = cast(ComputerBooter, SimpleNamespace())
    sandbox_registry.register(
        "sess:a",
        fake_booter,
        sandbox_id="sbx-live01",
        preset_skills=(
            SandboxPresetSkill.from_scan_item(
                name="python-sandbox",
                description="ship built-in",
                sandbox_path="/app/skills/python-sandbox/SKILL.md",
            ),
        ),
    )

    skills = mgr.list_skills(
        runtime="sandbox", include_same_names=True, session_id="sess:a"
    )
    by_uri = {item.entry_uri: item for item in skills}

    assert set(by_uri) == {
        "astrbot://skill/data/custom-local/SKILL.md",
        "astrbot://skill/sandbox/sbx-live01/python-sandbox/SKILL.md",
    }
    assert by_uri["astrbot://skill/data/custom-local/SKILL.md"].description == (
        "local description"
    )
    assert by_uri[
        "astrbot://skill/sandbox/sbx-live01/python-sandbox/SKILL.md"
    ].path == ("/app/skills/python-sandbox/SKILL.md")


def test_sandbox_preset_skill_respects_readonly_and_active_status(
    monkeypatch,
    tmp_path: Path,
):
    data_dir = tmp_path / "data"
    temp_dir = tmp_path / "temp"
    skills_root = tmp_path / "skills"
    data_dir.mkdir(parents=True, exist_ok=True)
    temp_dir.mkdir(parents=True, exist_ok=True)
    skills_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_data_path",
        lambda: str(data_dir),
    )
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_temp_path",
        lambda: str(temp_dir),
    )

    mgr = SkillManager(skills_root=str(skills_root))
    sandbox_registry.register(
        "sess:b",
        cast(ComputerBooter, SimpleNamespace()),
        sandbox_id="sbx-live02",
        preset_skills=(
            SandboxPresetSkill.from_scan_item(
                name="browser-automation",
                description="gull built-in",
                sandbox_path="/app/skills/browser-automation/SKILL.md",
            ),
        ),
    )

    all_skills = mgr.list_skills(
        runtime="sandbox",
        active_only=False,
        show_sandbox_path=False,
        session_id="sess:b",
    )
    assert len(all_skills) == 1
    assert all_skills[0].entry_uri == (
        "astrbot://skill/sandbox/sbx-live02/browser-automation/SKILL.md"
    )
    assert all_skills[0].path == "/app/skills/browser-automation/SKILL.md"

    with pytest.raises(PermissionError):
        mgr.set_skill_active("browser-automation", False)

    active_skills = mgr.list_skills(
        runtime="sandbox", active_only=True, session_id="sess:b"
    )
    assert len(active_skills) == 1
    assert active_skills[0].name == "browser-automation"


def test_sandbox_and_local_same_named_skills_coexist_with_distinct_uris(
    monkeypatch,
    tmp_path: Path,
):
    data_dir = tmp_path / "data"
    temp_dir = tmp_path / "temp"
    skills_root = tmp_path / "skills"
    data_dir.mkdir(parents=True, exist_ok=True)
    temp_dir.mkdir(parents=True, exist_ok=True)
    skills_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_data_path",
        lambda: str(data_dir),
    )
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_temp_path",
        lambda: str(temp_dir),
    )

    mgr = SkillManager(skills_root=str(skills_root))
    _write_skill(skills_root, "custom-local", "local description")
    sandbox_registry.register(
        "sess:c",
        cast(ComputerBooter, SimpleNamespace()),
        sandbox_id="sbx-live03",
        preset_skills=(
            SandboxPresetSkill.from_scan_item(
                name="custom-local",
                description="sandbox native variant",
                sandbox_path="/app/skills/custom-local/SKILL.md",
            ),
            SandboxPresetSkill.from_scan_item(
                name="python-sandbox",
                description="ship built-in",
                sandbox_path="/app/skills/python-sandbox/SKILL.md",
            ),
        ),
    )

    skills = mgr.list_skills(
        runtime="sandbox",
        show_sandbox_path=False,
        include_same_names=True,
        session_id="sess:c",
    )
    by_uri = {item.entry_uri: item for item in skills}

    assert set(by_uri) == {
        "astrbot://skill/data/custom-local/SKILL.md",
        "astrbot://skill/sandbox/sbx-live03/custom-local/SKILL.md",
        "astrbot://skill/sandbox/sbx-live03/python-sandbox/SKILL.md",
    }
    local_skill_path = Path(by_uri["astrbot://skill/data/custom-local/SKILL.md"].path)
    assert local_skill_path == skills_root / "custom-local" / "SKILL.md"
    assert (
        by_uri["astrbot://skill/sandbox/sbx-live03/custom-local/SKILL.md"].description
        == "sandbox native variant"
    )


def test_delete_skill_rejects_traversal(monkeypatch, tmp_path: Path):
    data_dir = tmp_path / "data"
    skills_root, victim_dir = data_dir / "skills", data_dir / "victim"
    skills_root.mkdir(parents=True)
    victim_dir.mkdir()
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_data_path", lambda: str(data_dir)
    )

    mgr = SkillManager(skills_root=str(skills_root))
    _write_skill(skills_root, "skill-1.0.0", "local")
    _write_skill(skills_root, "my skill", "local")

    for bad in ("", ".", "..", ".. ", "../victim", "..\\victim", str(victim_dir)):
        with pytest.raises(ValueError, match="Invalid skill"):
            mgr.delete_skill(bad)

    assert victim_dir.exists()
    for name in ("skill-1.0.0", "my skill"):
        mgr.delete_skill(name)
        assert not (skills_root / name).exists()
