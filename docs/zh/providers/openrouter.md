# 接入 OpenRouter（STT / TTS / Embedding）

AstrBot 支持通过同一 OpenRouter API Key 接入 OpenRouter 的语音识别（STT）、语音合成（TTS）与文本嵌入（Embedding）服务。

## 获取 API Key

登录 [OpenRouter](https://openrouter.ai/)，在 Keys 页面创建并复制 API Key。

## 语音转文字（OpenRouter STT）

1. 打开 AstrBot 管理面板，进入 **模型提供商 → 语音转文字 → 新增**。
2. 选择 **OpenRouter STT(API)**。
3. 填写配置并保存后启用：

| 配置项 | 说明 |
|--------|------|
| API Key | OpenRouter API Key |
| API Base URL | 默认为 `https://openrouter.ai/api/v1`，**不要**手动拼接 `/audio/transcriptions` |
| 模型 | 需填写 OpenRouter transcription 模型（如 `openai/whisper-large-v3`、`openai/gpt-4o-transcribe`、`qwen/qwen3-asr-1.7b`），不要填写对话/omni 模型 |
| 超时时间、代理、自定义请求头 | 可选，按网络环境配置 |

## 文字转语音（OpenRouter TTS）

1. 打开 AstrBot 管理面板，进入 **模型提供商 → 文字转语音 → 新增**。
2. 选择 **OpenRouter TTS(API)**。
3. 填写配置并保存后启用：

| 配置项 | 说明 |
|--------|------|
| API Key | OpenRouter API Key |
| API Base URL | 默认为 `https://openrouter.ai/api/v1`，**不要**手动拼接 `/audio/speech` |
| 模型 | 默认为 `qwen/qwen3-tts-1.7b`，也可按需填写其他 speech 模型（如 `google/gemini-2.5-flash-tts`、`deepgram/aura-2`、`elevenlabs/eleven-multilingual-v2`） |
| 音色 | 因模型而异，例如 `qwen/qwen3-tts-1.7b` 默认可用 `vivian`；仅当提供商支持默认音色时可留空 |
| 输出格式 | 默认 `auto`，按 `mp3`、`wav`、`pcm` 的顺序选择。查不到模型支持的格式时使用 `pcm`。PCM 音频保存为 WAV 文件。 |
| 语速、风格指令 | 可选，仅部分模型支持；留空则不发送 |

## 文本嵌入（OpenRouter Embedding）

1. 打开 AstrBot 管理面板，进入 **模型提供商 → 嵌入 → 新增**。
2. 选择 **OpenRouter Embedding**。
3. 填写配置并保存：

| 配置项 | 说明 |
|--------|------|
| API Key | OpenRouter API Key |
| API Base URL | 默认为 `https://openrouter.ai/api/v1`，**不要**手动拼接 `/embeddings` |
| 嵌入模型 | 默认为 `openai/text-embedding-3-small`，也可填写 `google/gemini-embedding-001`、`qwen/qwen3-embedding-8b` 等 |
| 嵌入维度 | 默认 `1536`；可通过右侧按钮获取实际维度并保持与模型输出一致 |
| 嵌入维度参数发送模式 | 默认 `auto`，对 `text-embedding-3` / `gemini-embedding` / `qwen3-embedding` 自动发送 `dimensions`；其余模型按需选择 `always` 或 `never` |
