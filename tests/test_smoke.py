"""Smoke tests for critical startup and import paths."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from astrbot.core.pipeline.bootstrap import ensure_builtin_stages_registered
from astrbot.core.pipeline.process_stage.method.agent_sub_stages.internal import (
    InternalAgentSubStage,
)
from astrbot.core.pipeline.process_stage.method.agent_sub_stages.third_party import (
    ThirdPartyAgentSubStage,
)
from astrbot.core.pipeline.stage import Stage, registered_stages
from astrbot.core.pipeline.stage_order import STAGES_ORDER

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_code_in_fresh_interpreter(code: str, failure_message: str) -> None:
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"{failure_message}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}\n"
    )


def test_smoke_critical_imports_in_fresh_interpreter() -> None:
    code = (
        "import importlib, sys;"
        "mods=["
        "'astrbot.core.core_lifecycle',"
        "'astrbot.core.astr_agent_runtime.main_agent',"
        "'astrbot.core.pipeline.scheduler',"
        "'astrbot.core.pipeline.process_stage.method.agent_sub_stages.internal',"
        "'astrbot.core.pipeline.process_stage.method.agent_request'"
        "];"
        "[importlib.import_module(m) for m in mods];"
        "loaded = {'jieba', 'pypdf', 'openai', 'dashscope'} & sys.modules.keys();"
        "assert not loaded, f'unexpected startup imports: {loaded}';"
        "import astrbot.core.pipeline.process_stage.method.agent_sub_stages.third_party"
    )
    _run_code_in_fresh_interpreter(code, "Smoke import check failed.")


def test_plugin_import_does_not_load_or_repair_host_config(tmp_path, monkeypatch):
    """Plugin imports must not depend on a readable host configuration."""
    config = tmp_path / "data" / "cmd_config.json"
    config.parent.mkdir()
    config.write_text("{", encoding="utf-8")
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    monkeypatch.setenv("ASTRBOT_RESET_DASHBOARD_PASSWORD", "1")

    _run_code_in_fresh_interpreter(
        "import os; from astrbot.api.star import Star; "
        "from astrbot.api.event import AstrMessageEvent; "
        "assert os.environ['ASTRBOT_RESET_DASHBOARD_PASSWORD'] == '1'",
        "Plugin imports consumed host configuration.",
    )
    assert config.read_text(encoding="utf-8") == "{"


def test_early_plugin_storage_import_uses_selected_root(tmp_path, monkeypatch):
    """An early plugin reference must keep queued writes and use the host database."""
    monkeypatch.setenv("ASTRBOT_ROOT", str(tmp_path))
    _run_code_in_fresh_interpreter(
        """
import asyncio
import os
from pathlib import Path
from astrbot.core import db_helper, sp
from astrbot.api import sp as api_sp
from astrbot.core import storage

assert db_helper is storage.db_helper is sp.db_helper
assert sp is api_sp is storage.sp
sp.put("theme", "dark", scope="global", scope_id="global")
root = Path(os.environ["ASTRBOT_ROOT"]) / "selected"
os.environ["ASTRBOT_ROOT"] = str(root)

async def start():
    await storage.db_helper.initialize()
    try:
        await storage.sp.initialize()
        row = await db_helper.get_preference("global", "global", "theme")
        assert row.value == {"val": "dark"}
    finally:
        await sp.close()
        await db_helper.engine.dispose()

asyncio.run(start())
""",
        "Legacy plugin storage diverged from the running host.",
    )
    assert (tmp_path / "selected" / "data" / "data_v4.db").is_file()
    assert not (tmp_path / "data" / "data_v4.db").exists()


def test_smoke_pipeline_stage_registration_matches_order() -> None:
    ensure_builtin_stages_registered()
    stage_names = {cls.__name__ for cls in registered_stages}

    assert set(STAGES_ORDER).issubset(stage_names)
    assert len(stage_names) == len(registered_stages)


def test_smoke_agent_sub_stages_are_stage_subclasses() -> None:
    assert issubclass(InternalAgentSubStage, Stage)
    assert issubclass(ThirdPartyAgentSubStage, Stage)


def test_pipeline_package_exports_remain_compatible() -> None:
    import astrbot.core.pipeline as pipeline

    assert pipeline.ProcessStage is not None
    assert pipeline.RespondStage is not None
    assert isinstance(pipeline.STAGES_ORDER, list)
    assert "ProcessStage" in pipeline.STAGES_ORDER


def test_builtin_stage_bootstrap_is_idempotent() -> None:
    ensure_builtin_stages_registered()
    before_count = len(registered_stages)
    stage_names = {cls.__name__ for cls in registered_stages}

    expected_stage_names = {
        "WakingCheckStage",
        "WhitelistCheckStage",
        "SessionStatusCheckStage",
        "RateLimitStage",
        "ContentSafetyCheckStage",
        "PreProcessStage",
        "ProcessStage",
        "ResultDecorateStage",
        "RespondStage",
    }

    assert expected_stage_names.issubset(stage_names)

    ensure_builtin_stages_registered()
    assert len(registered_stages) == before_count


def test_provider_entities_import_defers_heavyweight_sdks() -> None:
    """Regression: importing provider entities should not load optional LLM SDKs."""
    code = (
        "import sys;"
        "import astrbot.core.provider.entities;"
        "loaded = [m for m in ('anthropic', 'openai', 'google.genai') if m in sys.modules];"
        "assert loaded == [], f'unexpectedly loaded SDKs: {loaded}'"
    )
    _run_code_in_fresh_interpreter(
        code,
        "Importing astrbot.core.provider.entities should defer optional provider SDKs.",
    )
