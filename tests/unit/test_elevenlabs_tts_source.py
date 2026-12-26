"""Tests for ElevenLabs TTS output-format validation."""

import pytest

from astrbot.core.provider.sources.elevenlabs_tts_source import _validate_output_format


@pytest.mark.parametrize(
    ("output_format", "error_fragment"),
    [
        ("mp3", None),
        ("wav", None),
        ("opus", None),
        ("mp3_44100_128", None),
        ("wav_44100", None),
        ("opus_48000_128", None),
        ("mp3evil", "Unsupported ElevenLabs output format"),
        ("wavwhatever", "Unsupported ElevenLabs output format"),
        ("opusX", "Unsupported ElevenLabs output format"),
        ("mp3_", "Unsupported ElevenLabs output format"),
        ("mp3__", "Unsupported ElevenLabs output format"),
        ("mp3_abc", "Unsupported ElevenLabs output format"),
        ("mp3_44100_abc", "Unsupported ElevenLabs output format"),
        ("wav_0", "Unsupported ElevenLabs output format"),
        ("opus_-1", "Unsupported ElevenLabs output format"),
        ("pcm", "raw audio output formats are not supported"),
        ("ulaw", "raw audio output formats are not supported"),
        ("alaw", "raw audio output formats are not supported"),
    ],
)
def test_validate_output_format(output_format: str, error_fragment: str | None):
    if error_fragment is None:
        _validate_output_format(output_format)
    else:
        with pytest.raises(ValueError, match=error_fragment):
            _validate_output_format(output_format)
