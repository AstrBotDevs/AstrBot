# OpenAI Realtime TTS Integration

OpenAI has deprecated `tts-1`, `tts-1-hd`, and `gpt-4o-mini-tts` on `/v1/audio/speech` with shutdown scheduled for **2027-01-06**, and recommends migrating to `gpt-realtime-2.1-mini` via the Realtime API.

AstrBot provides a dedicated **OpenAI Realtime TTS(API)** (`openai_realtime_tts_api`) provider that synthesizes 24 kHz WAV speech over the GA OpenAI Realtime WebSocket API. The existing **OpenAI TTS(API)** (`openai_tts_api`) provider remains available for OpenAI-compatible `/v1/audio/speech` gateways.

## Get an API Key

Sign in to the [OpenAI Platform](https://platform.openai.com/) and create a key on the API Keys page.

## Add the Provider

1. Open the AstrBot dashboard and go to **Providers → Text to Speech → Add**.
2. Select **OpenAI Realtime TTS(API)**.
3. Fill in and save the following settings, then enable the provider:

| Setting | Description |
|---------|-------------|
| API Key | The key created on the OpenAI Platform |
| API Base URL | Defaults to `https://api.openai.com/v1`. AstrBot converts the scheme to WebSocket and appends `/realtime` unless the URL already ends with it. Remote hosts require `https://` or `wss://`; `http://` and `ws://` are only permitted for loopback addresses |
| Model | Defaults to `gpt-realtime-2.1-mini`; any supported OpenAI Realtime model ID can be specified |
| Voice | Defaults to `alloy`. Supported built-in Realtime voices: `alloy`, `ash`, `ballad`, `coral`, `echo`, `sage`, `shimmer`, `verse`, `marin`, `cedar` |
| Timeout, proxy, custom headers | Optional network settings |

> [!NOTE]
> Legacy Speech-only voices (`fable`, `nova`, `onyx`) are not supported by the OpenAI Realtime API. Choose one of the built-in Realtime voices listed above.

## Enable Voice Replies

1. Open **Config Files** and select the configuration to use.
2. Under **AI → Models**, enable **Voice Replies**.
3. Select the new OpenAI Realtime TTS provider as the **Default Text-to-Speech Model** and save.

AstrBot will then use its existing voice-reply flow to synthesize and send WAV audio through OpenAI Realtime TTS.

## Error Handling and Notes

- Input text must not be blank. Each synthesis opens a dedicated Realtime session and closes it on completion.
- Audio chunks are streamed incrementally as 24 kHz mono PCM16 into a local WAV file. Handshake failures, session errors, timeouts, premature disconnects, or non-completed responses fail the request and remove any incomplete temporary file.
- See [OpenAI Deprecations](https://developers.openai.com/api/docs/deprecations) and the [OpenAI Realtime API guide](https://developers.openai.com/api/docs/guides/realtime) for current model support and usage details.
