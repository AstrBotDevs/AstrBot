from pathlib import Path

from astrbot.core.config.default import CONFIG_METADATA_2


def test_inference_net_provider_config_template():
    templates = CONFIG_METADATA_2["provider_group"]["metadata"]["provider"][
        "config_template"
    ]

    assert "Inference.net" in templates
    template = templates["Inference.net"]
    assert template["id"] == "inference_net"
    assert template["provider"] == "inference_net"
    assert template["type"] == "openai_chat_completion"
    assert template["provider_type"] == "chat_completion"
    assert template["api_base"] == "https://api.inference.net/v1"
    assert template["enable"] is True


def test_inference_net_provider_icon_registered():
    utils_path = (
        Path(__file__).resolve().parent.parent
        / "dashboard"
        / "src"
        / "utils"
        / "providerUtils.js"
    )
    source = utils_path.read_text(encoding="utf-8")
    assert "'inference_net': 'https://inference.net/favicon.ico'" in source
