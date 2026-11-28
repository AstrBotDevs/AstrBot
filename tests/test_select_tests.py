"""Unit tests for AST-based selective pytest target selection."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "select_tests.py"
_SPEC = importlib.util.spec_from_file_location("select_tests", _SCRIPT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
select_tests_mod = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(select_tests_mod)


def _write(root: Path, rel: str, content: str = "") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _make_sample_repo(tmp_path: Path) -> Path:
    """Create a minimal synthetic AstrBot-like package and test tree."""
    _write(tmp_path, "astrbot/__init__.py", "")
    _write(tmp_path, "astrbot/core/__init__.py", "")
    _write(tmp_path, "astrbot/core/shared.py", "VALUE = 1\n")
    _write(
        tmp_path,
        "astrbot/core/provider/__init__.py",
        "",
    )
    _write(
        tmp_path,
        "astrbot/core/provider/manager.py",
        (
            "from astrbot.core.shared import VALUE\n"
            "def load(kind: str):\n"
            "    if kind == 'a':\n"
            "        from .sources.alpha import Alpha\n"
            "        return Alpha\n"
            "    from .sources.beta import Beta\n"
            "    return Beta\n"
        ),
    )
    _write(tmp_path, "astrbot/core/provider/sources/__init__.py", "")
    _write(
        tmp_path,
        "astrbot/core/provider/sources/alpha.py",
        "from astrbot.core.shared import VALUE\nclass Alpha: pass\n",
    )
    _write(
        tmp_path,
        "astrbot/core/provider/sources/beta.py",
        "from astrbot.core.shared import VALUE\nclass Beta: pass\n",
    )
    _write(
        tmp_path,
        "astrbot/core/provider/sources/orphan.py",
        "class Orphan: pass\n",
    )
    _write(
        tmp_path,
        "astrbot/core/type_only_consumer.py",
        (
            "from typing import TYPE_CHECKING\n"
            "if TYPE_CHECKING:\n"
            "    from astrbot.core.provider.sources.alpha import Alpha\n"
        ),
    )

    _write(tmp_path, "tests/test_smoke.py", "def test_smoke(): assert True\n")
    _write(
        tmp_path,
        "tests/test_alpha.py",
        "from astrbot.core.provider.sources.alpha import Alpha\ndef test_a(): pass\n",
    )
    _write(
        tmp_path,
        "tests/test_beta_patch.py",
        (
            "from unittest.mock import patch\n"
            "def test_b():\n"
            "    patch('astrbot.core.provider.sources.beta.Beta')\n"
        ),
    )
    _write(
        tmp_path,
        "tests/test_type_consumer.py",
        "import astrbot.core.type_only_consumer\ndef test_tc(): pass\n",
    )
    _write(
        tmp_path,
        "tests/test_shared_1.py",
        "from astrbot.core.shared import VALUE\ndef test_s1(): pass\n",
    )
    _write(
        tmp_path,
        "tests/test_shared_2.py",
        "from astrbot.core.shared import VALUE\ndef test_s2(): pass\n",
    )
    _write(
        tmp_path,
        "tests/test_shared_3.py",
        "from astrbot.core.shared import VALUE\ndef test_s3(): pass\n",
    )
    _write(
        tmp_path,
        "tests/test_install_script.py",
        "def test_install(): pass\n",
    )
    return tmp_path


def test_ignored_only_changes_skip_tests(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    result = select_tests_mod.select_tests(
        repo,
        [
            "README.md",
            "dashboard/src/App.vue",
            "docs/zh/guide/intro.md",
            "changelogs/v4.30.md",
            "tests/test_install_script.py",
            ".github/workflows/dashboard_ci.yml",
        ],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert result["run_tests"] is False
    assert result["mode"] == "skip"
    assert result["targets"] == []


def test_selective_source_skips_lazy_dispatcher_and_type_checking(
    tmp_path: Path,
) -> None:
    repo = _make_sample_repo(tmp_path)
    result = select_tests_mod.select_tests(
        repo,
        ["astrbot/core/provider/sources/alpha.py"],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert result["run_tests"] is True
    assert result["mode"] == "selective"
    assert result["targets"] == ["tests/test_alpha.py", "tests/test_smoke.py"]


def test_string_patch_reference_in_test_is_detected(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    result = select_tests_mod.select_tests(
        repo,
        ["astrbot/core/provider/sources/beta.py"],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert result["mode"] == "selective"
    assert result["targets"] == ["tests/test_beta_patch.py", "tests/test_smoke.py"]


def test_package_init_change_impacts_submodules(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    result = select_tests_mod.select_tests(
        repo,
        ["astrbot/core/provider/sources/__init__.py"],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert result["mode"] == "selective"
    assert result["targets"] == [
        "tests/test_alpha.py",
        "tests/test_beta_patch.py",
        "tests/test_smoke.py",
    ]


def test_high_fanout_falls_back_to_full_suite(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    result = select_tests_mod.select_tests(
        repo,
        ["astrbot/core/shared.py"],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
        max_ratio=0.5,
    )
    assert result["run_tests"] is True
    assert result["mode"] == "full"
    assert result["targets"] == ["./tests"]


def test_uncovered_source_module_fails_open_to_full_suite(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    result = select_tests_mod.select_tests(
        repo,
        ["astrbot/core/provider/sources/orphan.py"],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert result["mode"] == "full"
    assert result["targets"] == ["./tests"]


def test_shared_fixtures_deleted_source_and_special_docs_fail_open(
    tmp_path: Path,
) -> None:
    repo = _make_sample_repo(tmp_path)
    for changed in (
        ["tests/conftest.py"],
        ["tests/fixtures/helpers.py"],
        ["astrbot/core/deleted_module.py"],
        ["astrbot/core/config/i18n/en-US.json"],
        ["docs/public/openapi.json"],
        ["docs/zh/use/command.md"],
        ["docs/scripts/sync_docs_to_wiki.py"],
        [".github/workflows/tests.yml"],
        ["pyproject.toml"],
    ):
        result = select_tests_mod.select_tests(
            repo,
            changed,
            ignored_tests={"tests/test_install_script.py"},
            always_include=["tests/test_smoke.py"],
        )
        assert result["run_tests"] is True, changed
        assert result["mode"] == "full", changed


def test_test_only_change_selects_only_changed_test_and_baseline(
    tmp_path: Path,
) -> None:
    repo = _make_sample_repo(tmp_path)
    result = select_tests_mod.select_tests(
        repo,
        ["tests/test_alpha.py"],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert result["mode"] == "selective"
    assert result["targets"] == ["tests/test_alpha.py", "tests/test_smoke.py"]


def test_cli_writes_github_output_and_summary(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    nul_file = tmp_path / "changed.z"
    nul_file.write_bytes(b"astrbot/core/provider/sources/alpha.py\0README.md\0")
    gh_out = tmp_path / "github_output"
    gh_summary = tmp_path / "summary.md"

    rc = select_tests_mod.main(
        [
            "--root",
            str(repo),
            "--changed-files-nul",
            str(nul_file),
            "--ignore",
            "tests/test_install_script.py",
            "--always-include",
            "tests/test_smoke.py",
            "--github-output",
            str(gh_out),
            "--github-step-summary",
            str(gh_summary),
        ]
    )
    assert rc == 0
    outputs = dict(
        line.split("=", 1) for line in gh_out.read_text(encoding="utf-8").splitlines()
    )
    assert outputs["run_tests"] == "true"
    assert outputs["test_mode"] == "selective"
    assert outputs["test_targets"] == "tests/test_alpha.py tests/test_smoke.py"
    summary_text = gh_summary.read_text(encoding="utf-8")
    assert "tests/test_alpha.py" in summary_text
    assert "`selective`" in summary_text
