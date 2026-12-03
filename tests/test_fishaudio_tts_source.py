import copy

from astrbot.core.config.default import CONFIG_METADATA_2
from astrbot.core.provider.sources.fishaudio_tts_api_source import (
    ProviderFishAudioTTSAPI,
)


def _provider(**config):
    return ProviderFishAudioTTSAPI(
        {"id": "fishaudio_tts", "type": "fishaudio_tts_api", "api_key": "k", **config},
        {},
    )


def test_model_defaults_to_s3_pro():
    assert _provider().headers["model"] == "s3-pro"


def test_configured_model_is_sent_as_header():
    assert _provider(model="s2-pro").headers["model"] == "s2-pro"


def test_dashboard_template_sends_s3_pro():
    templates = CONFIG_METADATA_2["provider_group"]["metadata"]["provider"][
        "config_template"
    ]
    config = copy.deepcopy(templates["FishAudio TTS(API)"])
    config["api_key"] = "k"

    assert ProviderFishAudioTTSAPI(config, {}).headers["model"] == "s3-pro"
