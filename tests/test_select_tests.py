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
    """Create a minimal synthetic AstrBot-like package and test tree.

    Args:
        tmp_path: Temporary directory used as the synthetic repository root.

    Returns:
        Path to the populated synthetic repository root.
    """
    _write(tmp_path, "astrbot/__init__.py", "")
    _write(tmp_path, "astrbot/core/__init__.py", "")
    _write(tmp_path, "astrbot/core/shared.py", "VALUE = 1\n")
    _write(tmp_path, "astrbot/core/conftest_dep.py", "FLAG = True\n")
    _write(tmp_path, "astrbot/core/subagent_dep.py", "SUB = True\n")
    _write(tmp_path, "astrbot/core/class_dep.py", "CLS = True\n")
    _write(
        tmp_path,
        "astrbot/core/class_holder.py",
        "class Holder:\n    from astrbot.core.class_dep import CLS\n",
    )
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

    _write(
        tmp_path,
        "tests/conftest.py",
        "def make_dep():\n    from astrbot.core.conftest_dep import FLAG\n    return FLAG\n",
    )
    _write(tmp_path, "tests/fixtures/helpers.py", "HELPER = 1\n")
    _write(
        tmp_path,
        "tests/unit/subagent/conftest.py",
        "from astrbot.core.subagent_dep import SUB\n",
    )
    _write(
        tmp_path,
        "tests/unit/subagent/test_sub_consumer.py",
        "def test_sub(): pass\n",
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
        "tests/class_holder_test.py",
        (
            "def test_match(mode=1):\n"
            "    match mode:\n"
            "        case 1:\n"
            "            import astrbot.core.class_holder\n"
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
        ["tests/unit/subagent/conftest.py"],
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


def test_unmapped_source_alongside_mapped_source_fails_open(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    result = select_tests_mod.select_tests(
        repo,
        [
            "astrbot/core/provider/sources/alpha.py",
            "astrbot/core/provider/sources/orphan.py",
        ],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert result["mode"] == "full"
    assert result["targets"] == ["./tests"]


def test_source_imported_by_root_or_nested_conftest_is_handled(tmp_path: Path) -> None:
    repo = _make_sample_repo(tmp_path)
    root_res = select_tests_mod.select_tests(
        repo,
        ["astrbot/core/conftest_dep.py"],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert root_res["mode"] == "full"

    nested_res = select_tests_mod.select_tests(
        repo,
        ["astrbot/core/subagent_dep.py"],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert nested_res["mode"] == "selective"
    assert nested_res["targets"] == [
        "tests/test_smoke.py",
        "tests/unit/subagent/test_sub_consumer.py",
    ]


def test_class_body_match_import_and_suffix_test_file_are_selected(
    tmp_path: Path,
) -> None:
    repo = _make_sample_repo(tmp_path)
    result = select_tests_mod.select_tests(
        repo,
        ["astrbot/core/class_dep.py"],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert result["mode"] == "selective"
    assert result["targets"] == [
        "tests/class_holder_test.py",
        "tests/test_smoke.py",
    ]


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


def test_cross_layer_docs_and_locales_select_exact_consumer_tests(
    tmp_path: Path,
) -> None:
    repo = _make_sample_repo(tmp_path)
    _write(repo, "tests/unit/test_openapi_scope_docs.py", "def test_o(): pass\n")
    _write(repo, "tests/test_fastapi_v1_dashboard.py", "def test_f(): pass\n")
    _write(repo, "tests/unit/test_conversation_restart.py", "def test_r(): pass\n")

    res_scope = select_tests_mod.select_tests(
        repo,
        ["docs/zh/dev/openapi-scopes.md"],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert res_scope["mode"] == "selective"
    assert res_scope["targets"] == [
        "tests/test_smoke.py",
        "tests/unit/test_openapi_scope_docs.py",
    ]

    res_locale = select_tests_mod.select_tests(
        repo,
        ["dashboard/src/i18n/locales/ja-JP/features/config-metadata.json"],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert res_locale["mode"] == "selective"
    assert res_locale["targets"] == [
        "tests/test_smoke.py",
        "tests/unit/test_conversation_restart.py",
    ]

    res_openapi = select_tests_mod.select_tests(
        repo,
        ["docs/public/openapi.json"],
        ignored_tests={"tests/test_install_script.py"},
        always_include=["tests/test_smoke.py"],
    )
    assert res_openapi["mode"] == "selective"
    assert res_openapi["targets"] == [
        "tests/test_fastapi_v1_dashboard.py",
        "tests/test_smoke.py",
        "tests/unit/test_openapi_scope_docs.py",
    ]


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
