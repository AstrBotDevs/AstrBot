# 接入 OpenAI Realtime TTS

OpenAI 已宣布 `/v1/audio/speech` 接口上的 `tts-1`、`tts-1-hd` 和 `gpt-4o-mini-tts` 模型将于 **2027-01-06** 下线，官方推荐迁移至基于 Realtime API 的 `gpt-realtime-2.1-mini`。

AstrBot 提供了独立的 **OpenAI Realtime TTS(API)**（`openai_realtime_tts_api`）提供商，通过 OpenAI GA Realtime WebSocket 接口将文字合成为 24 kHz WAV 语音；原有的 **OpenAI TTS(API)**（`openai_tts_api`）继续保留，供兼容 `/v1/audio/speech` 的第三方或自建网关使用。

## 获取 API Key

登录 [OpenAI Platform](https://platform.openai.com/)，在 API Keys 页面创建并复制密钥。

## 添加提供商

1. 打开 AstrBot 管理面板，进入 **模型提供商 → 文字转语音 → 新增**。
2. 选择 **OpenAI Realtime TTS(API)**。
3. 填写并保存以下配置，然后启用该提供商：

| 配置项 | 说明 |
|--------|------|
| API Key | 在 OpenAI Platform 创建的密钥 |
| API Base URL | 默认为 `https://api.openai.com/v1`，AstrBot 会自动转换为 WebSocket 地址并追加 `/realtime`（已以 `/realtime` 结尾则按原样使用）。远程地址必须使用 `https://` 或 `wss://`，仅本地回环地址允许 `http://` 或 `ws://` |
| 模型 ID | 默认为 `gpt-realtime-2.1-mini`，也可填写其他支持的 OpenAI Realtime 模型 |
| 音色 | 默认为 `alloy`。OpenAI Realtime 内置支持 `alloy`、`ash`、`ballad`、`coral`、`echo`、`sage`、`shimmer`、`verse`、`marin`、`cedar` |
| 超时时间、代理地址、自定义请求头 | 可选，按网络环境配置 |

> [!NOTE]
> 旧版 Speech 接口的部分音色（如 `fable`、`nova`、`onyx`）不受 OpenAI Realtime API 支持，请从上述 Realtime 内置音色中选择。

## 启用语音回复

1. 进入 **配置文件**，选择要使用的配置文件。
2. 在 **AI → 模型** 中开启 **语音回复**。
3. 将 **默认文本转语音模型** 设为刚添加的 OpenAI Realtime TTS 提供商并保存。

此后，AstrBot 会通过现有语音回复流程调用 OpenAI Realtime API 并发送生成的 WAV 音频。

## 错误处理与说明

- 文本不能为空；每次合成会打开独立的 Realtime 会话并在完成后关闭。
- 音频流按 24 kHz 单声道 PCM16 增量写入本地 WAV 文件；如果握手失败、会话返回错误、超时、中途断连或响应未完整结束，本次合成会报错并清理未完成的临时文件。
- 有关模型生命周期与最新接口说明，请参见 [OpenAI Deprecations](https://developers.openai.com/api/docs/deprecations) 与 [OpenAI Realtime API 文档](https://developers.openai.com/api/docs/guides/realtime)。
