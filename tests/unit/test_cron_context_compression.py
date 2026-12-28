"""Compression settings used by main-agent construction."""

from dataclasses import replace

from astrbot.core.astr_agent_runtime.main_agent import MainAgentBuildConfig
from astrbot.core.config.agent_runner import (
    resolve_context_compression_config,
)


def test_explicit_build_settings_and_per_request_overrides_are_preserved():
    """Keep direct callers and dataclasses.replace independent of raw settings."""
    defaults = MainAgentBuildConfig(tool_call_timeout=60)
    assert defaults.fallback_max_context_tokens == 128000
    assert defaults.llm_compress_keep_recent_ratio == 0.15
    direct = MainAgentBuildConfig(
        tool_call_timeout=60,
        fallback_max_context_tokens=64000,
        llm_compress_keep_recent_ratio=0.2,
    )
    assert direct.fallback_max_context_tokens == 64000
    assert direct.llm_compress_keep_recent_ratio == 0.2

    source = {
        "fallback_max_tokens": 32000,
        "keep_recent_ratio": 0.3,
        "provider_id": "summary-model",
    }
    configured = MainAgentBuildConfig(
        tool_call_timeout=60, **resolve_context_compression_config(source)
    )
    source["fallback_max_tokens"] = 99
    per_request = replace(
        configured, streaming_response=False, fallback_max_context_tokens=8192
    )
    assert configured.fallback_max_context_tokens == 32000
    assert per_request.fallback_max_context_tokens == 8192
    assert per_request.llm_compress_keep_recent_ratio == 0.3
    assert per_request.llm_compress_provider_id == "summary-model"
    assert per_request.streaming_response is False
