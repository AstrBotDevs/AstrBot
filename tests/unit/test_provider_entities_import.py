import json
import subprocess
import sys

from astrbot.core.provider.entities import LLMResponse


def test_importing_provider_entities_defers_heavyweight_sdks():
    """Importing entities must not eagerly load optional LLM provider SDKs."""
    probe = (
        "import json, sys; "
        "import astrbot.core.provider.entities; "
        "loaded = [m for m in ('anthropic', 'openai', 'google.genai') if m in sys.modules]; "
        "print(json.dumps(loaded))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(proc.stdout) == []


def test_llm_response_instantiation_without_runtime_sdk_imports():
    """LLMResponse initializes and exposes text fields without SDK types loaded."""
    resp = LLMResponse(role="assistant", completion_text="ok")
    assert resp.role == "assistant"
    assert resp.completion_text == "ok"
    assert resp.raw_completion is None
