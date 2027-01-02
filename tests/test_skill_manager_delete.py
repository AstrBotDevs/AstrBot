"""Tests for SkillManager.delete_skill with same-named plugin skills."""

from __future__ import annotations

from pathlib import Path

import pytest

from astrbot.core.skills.skill_manager import SkillManager


@pytest.fixture(autouse=True)
def _isolate_paths(monkeypatch, tmp_path: Path) -> None:
    for name in ("plugins", "builtin_plugins", "data", "temp"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_plugin_path",
        lambda: str(tmp_path / "plugins"),
    )
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_builtin_plugin_path",
        lambda: str(tmp_path / "builtin_plugins"),
    )
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_data_path",
        lambda: str(tmp_path / "data"),
    )
    monkeypatch.setattr(
        "astrbot.core.skills.skill_manager.get_astrbot_temp_path",
        lambda: str(tmp_path / "temp"),
    )


def test_delete_local_skill_sharing_name_with_plugin_skill(monkeypatch, tmp_path: Path):
    # Regression for #12220: a local skill uploaded under the same name as a
    # plugin-provided skill could not be deleted from local skill management.
    skills_root = tmp_path / "skills"
    skill_dir = skills_root / "pdf"
    skill_dir.mkdir(parents=True)
    skill_dir.joinpath("SKILL.md").write_text("# pdf\n", encoding="utf-8")

    mgr = SkillManager(skills_root=str(skills_root))
    monkeypatch.setattr(mgr, "is_plugin_skill", lambda name: name == "pdf")

    mgr.delete_skill("pdf")
    assert not skill_dir.exists()


def test_delete_plugin_only_skill_still_rejected(monkeypatch, tmp_path: Path):
    skills_root = tmp_path / "skills"
    skills_root.mkdir()

    mgr = SkillManager(skills_root=str(skills_root))
    monkeypatch.setattr(mgr, "is_plugin_skill", lambda name: name == "pdf")

    with pytest.raises(PermissionError, match="Plugin-provided skill"):
        mgr.delete_skill("pdf")
