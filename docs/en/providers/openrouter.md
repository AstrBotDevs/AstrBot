# Connecting OpenRouter (STT / TTS / Embedding)

AstrBot supports OpenRouter Speech-to-Text (STT), Text-to-Speech (TTS), and Embeddings using a single OpenRouter API Key.

## Get an API Key

Sign in to [OpenRouter](https://openrouter.ai/) and create an API Key in your Keys page.

## Speech-to-Text (OpenRouter STT)

1. Open the AstrBot WebUI and go to **Providers → Speech-to-Text → Add**.
2. Select **OpenRouter STT(API)**.
3. Fill in the settings, save, and enable the provider:

| Setting | Description |
|---------|-------------|
| API Key | Your OpenRouter API Key |
| API Base URL | Defaults to `https://openrouter.ai/api/v1`. Do **not** append `/audio/transcriptions` |
| Model | Must be an OpenRouter transcription model (such as `openai/whisper-large-v3`, `openai/gpt-4o-transcribe`, or `qwen/qwen3-asr-1.7b`), not a chat/omni model |
| Timeout, Proxy, Custom Headers | Optional transport settings |

## Text-to-Speech (OpenRouter TTS)

1. Open the AstrBot WebUI and go to **Providers → Text-to-Speech → Add**.
2. Select **OpenRouter TTS(API)**.
3. Fill in the settings, save, and enable the provider:

| Setting | Description |
|---------|-------------|
| API Key | Your OpenRouter API Key |
| API Base URL | Defaults to `https://openrouter.ai/api/v1`. Do **not** append `/audio/speech` |
| Model | Defaults to `qwen/qwen3-tts-1.7b`, or choose another OpenRouter speech model (such as `google/gemini-2.5-flash-tts`, `deepgram/aura-2`, or `elevenlabs/eleven-multilingual-v2`) |
| Voice | Model-specific voice ID (for example `vivian` for `qwen/qwen3-tts-1.7b`). Leave empty only when the provider supports a default voice |
| Output format | `auto` prefers `mp3`, then `wav`, then `pcm`. If the catalog provides no format, AstrBot requests `pcm`. PCM audio is saved as a WAV file. |
| Speed, Style instructions | Optional parameters supported by select models; leave empty to omit |

## Embeddings (OpenRouter Embedding)

1. Open the AstrBot WebUI and go to **Providers → Embedding → Add**.
2. Select **OpenRouter Embedding**.
3. Fill in the settings and save:

| Setting | Description |
|---------|-------------|
| API Key | Your OpenRouter API Key |
| API Base URL | Defaults to `https://openrouter.ai/api/v1`. Do **not** append `/embeddings` |
| Embedding model | Defaults to `openai/text-embedding-3-small`, or choose another OpenRouter embeddings model such as `google/gemini-embedding-001` or `qwen/qwen3-embedding-8b` |
| Embedding dimensions | Defaults to `1536`; keep aligned with the model's actual output dimension |
| Dimensions send mode | Defaults to `auto` (sends `dimensions` for `text-embedding-3`, `gemini-embedding`, and `qwen3-embedding` models); use `always` or `never` if needed |
