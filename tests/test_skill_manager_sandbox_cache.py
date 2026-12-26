from __future__ import annotations

from pathlib import Path

import pytest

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


def test_list_skills_merges_local_and_sandbox_cache(monkeypatch, tmp_path: Path):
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

    mgr.set_sandbox_skills_cache(
        [
            {
                "name": "python-sandbox",
                "description": "ship built-in",
                "path": "/app/skills/python-sandbox/SKILL.md",
            },
            {
                "name": "custom-local",
                "description": "should be ignored by local override",
                "path": "skills/custom-local/SKILL.md",
            },
        ]
    )

    skills = mgr.list_skills(runtime="sandbox")
    by_name = {item.name: item for item in skills}

    assert sorted(by_name) == ["custom-local", "python-sandbox"]
    assert by_name["custom-local"].description == "local description"
    assert by_name["custom-local"].path == "skills/custom-local/SKILL.md"
    assert by_name["python-sandbox"].description == "ship built-in"
    assert by_name["python-sandbox"].path == "/app/skills/python-sandbox/SKILL.md"


def test_sandbox_cached_skill_respects_active_and_display_path(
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
    mgr.set_sandbox_skills_cache(
        [
            {
                "name": "browser-automation",
                "description": "gull built-in",
                "path": "/app/skills/browser-automation/SKILL.md",
            }
        ]
    )

    all_skills = mgr.list_skills(
        runtime="sandbox",
        active_only=False,
        show_sandbox_path=False,
    )
    assert len(all_skills) == 1
    assert all_skills[0].path == "/app/skills/browser-automation/SKILL.md"

    with pytest.raises(PermissionError):
        mgr.set_skill_active("browser-automation", False)

    active_skills = mgr.list_skills(runtime="sandbox", active_only=True)
    assert len(active_skills) == 1
    assert active_skills[0].name == "browser-automation"


def test_sandbox_and_local_path_resolution_with_show_sandbox_path_false(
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
    mgr.set_sandbox_skills_cache(
        [
            {
                "name": "custom-local",
                "description": "cached description should be overridden",
                "path": "/app/skills/custom-local/SKILL.md",
            },
            {
                "name": "python-sandbox",
                "description": "ship built-in",
                "path": "/app/skills/python-sandbox/SKILL.md",
            },
        ]
    )

    skills = mgr.list_skills(runtime="sandbox", show_sandbox_path=False)
    by_name = {item.name: item for item in skills}

    assert sorted(by_name) == ["custom-local", "python-sandbox"]
    assert by_name["custom-local"].description == "local description"
    local_skill_path = Path(by_name["custom-local"].path)
    assert local_skill_path.is_relative_to(skills_root)
    assert local_skill_path == skills_root / "custom-local" / "SKILL.md"
    assert by_name["python-sandbox"].path == "/app/skills/python-sandbox/SKILL.md"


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


def test_delete_and_archive_local_skill_sharing_name_with_plugin(
    monkeypatch,
    tmp_path: Path,
):
    from astrbot.core.resource_settings import SETTINGS_SCOPE, ResourceRef
    from astrbot.core.storage import sp
    from astrbot.dashboard.services.skills_service import (
        SkillsService,
        SkillsServiceError,
    )

    data_dir = tmp_path / "data"
    temp_dir = tmp_path / "temp"
    skills_root = data_dir / "skills"
    plugins_root = tmp_path / "plugins"
    data_dir.mkdir(parents=True, exist_ok=True)
    temp_dir.mkdir(parents=True, exist_ok=True)
    skills_root.mkdir(parents=True, exist_ok=True)
    plugins_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_data_path",
        lambda: str(data_dir),
    )
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_temp_path",
        lambda: str(temp_dir),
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
        "astrbot.dashboard.services.skills_service.get_astrbot_temp_path",
        lambda: str(temp_dir),
    )

    plugin_skills_root = plugins_root / "sample_plugin" / "skills"
    _write_skill(plugin_skills_root, "pdf", "plugin pdf")
    _write_skill(skills_root, "pdf", "local pdf")

    plugin_cache_dir = "a" * 64
    mgr = SkillManager(skills_root=str(skills_root), plugins_root=str(plugins_root))
    mgr.set_sandbox_skills_cache(
        [
            {"name": "pdf", "description": "local pdf", "path": "skills/pdf/SKILL.md"},
            {
                "name": "pdf",
                "description": "plugin pdf",
                "path": f"skills/{plugin_cache_dir}/pdf/SKILL.md",
                "plugin_dir": plugin_cache_dir,
            },
        ]
    )
    local_ref = ResourceRef("skill", "local", None, "pdf")
    plugin_ref = ResourceRef("skill", "plugin", "sample_plugin", "pdf")
    mgr.save_skill_switch(local_ref, False)
    mgr.save_skill_switch(plugin_ref, True)

    svc = SkillsService(core_lifecycle=None, demo_mode=False)
    archive = svc.prepare_skill_archive("pdf")
    try:
        assert archive.path.exists()
    finally:
        archive.path.unlink(missing_ok=True)

    mgr.delete_skill("pdf")

    assert not (skills_root / "pdf").exists()
    assert (plugin_skills_root / "pdf" / "SKILL.md").exists()
    assert sp.get(local_ref.key, scope=SETTINGS_SCOPE, scope_id="global") is None
    assert sp.get(plugin_ref.key, scope=SETTINGS_SCOPE, scope_id="global") == {
        "enabled": True
    }
    cached = mgr._load_sandbox_skills_cache()["skills"]
    assert len(cached) == 1 and cached[0]["plugin_dir"] == plugin_cache_dir

    with pytest.raises(PermissionError, match="Plugin-provided skill"):
        mgr.delete_skill("pdf")
    with pytest.raises(SkillsServiceError, match="Plugin-provided skill"):
        svc.prepare_skill_archive("pdf")
