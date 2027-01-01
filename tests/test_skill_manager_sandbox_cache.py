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


@pytest.mark.parametrize(
    (
        "show_sandbox_path",
        "local_cache_path",
        "local_cache_description",
        "sandbox_entry_first",
    ),
    [
        pytest.param(
            None,
            "skills/custom-local/SKILL.md",
            "should be ignored by local override",
            True,
            id="default",
        ),
        pytest.param(
            False,
            "/app/skills/custom-local/SKILL.md",
            "cached description should be overridden",
            False,
            id="hide_sandbox_path",
        ),
    ],
)
def test_list_skills_merges_local_and_sandbox_cache(
    monkeypatch,
    tmp_path: Path,
    show_sandbox_path,
    local_cache_path,
    local_cache_description,
    sandbox_entry_first,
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

    sandbox_entry = {
        "name": "python-sandbox",
        "description": "ship built-in",
        "path": "/app/skills/python-sandbox/SKILL.md",
    }
    local_entry = {
        "name": "custom-local",
        "description": local_cache_description,
        "path": local_cache_path,
    }
    mgr.set_sandbox_skills_cache(
        [sandbox_entry, local_entry]
        if sandbox_entry_first
        else [local_entry, sandbox_entry]
    )

    list_kwargs = {"runtime": "sandbox"}
    if show_sandbox_path is not None:
        list_kwargs["show_sandbox_path"] = show_sandbox_path
    skills = mgr.list_skills(**list_kwargs)
    by_name = {item.name: item for item in skills}

    assert sorted(by_name) == ["custom-local", "python-sandbox"]
    assert by_name["custom-local"].description == "local description"
    if show_sandbox_path is None:
        assert by_name["custom-local"].path == "skills/custom-local/SKILL.md"
    else:
        local_skill_path = Path(by_name["custom-local"].path)
        assert local_skill_path.is_relative_to(skills_root)
        assert local_skill_path == skills_root / "custom-local" / "SKILL.md"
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
