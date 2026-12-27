# Alibaba Cloud Model Studio speech recognition

AstrBot can transcribe voice messages with `qwen3-asr-flash` and pass the text to your current chat model. Qwen ASR accepts audio at `/chat/completions`. If **Whisper(API)** returns a 404 for `/audio/transcriptions` with your Model Studio URL, add the provider below.

## Add the provider

1. In [Alibaba Cloud Model Studio](https://bailian.console.aliyun.com/), choose a region and workspace with access to the model and create an API key.
2. In the AstrBot dashboard, go to **Providers → Speech to Text → Add** and select **阿里云百炼 STT(API)** (DashScope).
3. Enter the API key and keep `qwen3-asr-flash` as the model ID. Set **API Base URL** to the [OpenAI-compatible base URL](https://help.aliyun.com/zh/model-studio/base-url) for your key. For example, replace `{WorkspaceId}` with your workspace ID for Beijing.

   ```text
   https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1
   ```

   The default is the shared Beijing URL `https://dashscope.aliyuncs.com/compatible-mode/v1`. AstrBot appends `/chat/completions` automatically.
4. Save and enable the provider. In **Config Files**, open your bot's configuration. Under **AI → Models**, enable **Speech Recognition**, select the new provider as the **Default Speech-to-Text Model**, and save.

## Verify and troubleshoot

Send a short voice message and check that the bot responds to what you said. AstrBot converts audio to WAV and sends it to Model Studio as Base64. Each recording must be at most 5 minutes long and fit within 10 MB after encoding. Shorten the recording or lower the sample rate if it exceeds the size limit.

See the [Qwen ASR API](https://help.aliyun.com/zh/model-studio/qwen-asr-api-reference) and [audio input limits](https://help.aliyun.com/zh/model-studio/non-realtime-speech-recognition-user-guide).
