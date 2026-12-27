# 阿里云百炼语音识别

AstrBot 可以把语音消息交给百炼的 `qwen3-asr-flash` 转写，再把文字发送给当前对话模型。千问 ASR 通过 `/chat/completions` 接收音频。如果之前在 **Whisper(API)** 填写百炼地址后遇到 `/audio/transcriptions` 返回 404，请新增以下提供商。

## 添加提供商

1. 在[阿里云百炼](https://bailian.console.aliyun.com/)中选择支持该模型的地域和业务空间，创建 API Key。
2. 在 AstrBot 管理面板进入 **模型提供商 → 语音转文字 → 新增**，选择 **阿里云百炼 STT(API)**。
3. 填写 API Key，保留模型 ID `qwen3-asr-flash`。将 **API Base URL** 设为与密钥对应的 [OpenAI 兼容模式地址](https://help.aliyun.com/zh/model-studio/base-url)。北京地域的业务空间地址示例如下，请将 `{WorkspaceId}` 替换为实际业务空间 ID。

   ```text
   https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1
   ```

   默认值是北京地域的共享地址 `https://dashscope.aliyuncs.com/compatible-mode/v1`。AstrBot 会自动追加 `/chat/completions`。
4. 保存并启用提供商。进入 **配置文件**，打开机器人使用的配置，在 **AI → 模型** 中开启 **语音识别**，将 **默认语音转文本模型** 设为刚添加的提供商并保存。

## 验证与限制

发送一段简短的语音，检查机器人能否根据语音内容回复。AstrBot 会将音频转为 WAV，经 Base64 编码后发送给百炼。每段录音最长 5 分钟，编码后的音频不得超过 10 MB。遇到大小限制时，请缩短录音或降低采样率。

详见[千问 ASR 接口](https://help.aliyun.com/zh/model-studio/qwen-asr-api-reference)和[音频输入限制](https://help.aliyun.com/zh/model-studio/non-realtime-speech-recognition-user-guide)。
