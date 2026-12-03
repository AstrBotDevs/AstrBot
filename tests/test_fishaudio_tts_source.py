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
