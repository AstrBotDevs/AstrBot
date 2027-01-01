# 接入模型服务

AstrBot 适配了 OpenAI、Google GenAI、Anthropic 三种原生 API 格式。您可以接入任意符合这三种 API 格式之一的模型服务提供商。

> [!NOTE]
> 如果您位于中国大陆境内，我们强烈建议您使用符合当地法律法规的由**模型厂商官方提供的**或经过备案的模型服务提供商，例如：
> 
> - [MoonshotAI](https://moonshot.cn/)
> - [GLM](https://bigmodel.cn/)
> - [MiniMax](https://www.minimax.io/)
> - [Qwen](https://qwen.ai/apiplatform)
> - [DeepSeek](https://deepseek.com/)
>
> 上述提供商均支持 OpenAI API 格式，您可以通过其文档中有关 “OpenAI 格式接入” 的说明，找到 API Base URL 及 API Key，然后将其填入 AstrBot 的提供商配置中。
> 
> 请注意，使用未经备案的第三方模型服务提供商可能会导致服务不可用、信息泄露或其他法律风险，请谨慎选择。更多内容，请阅读我们的最终用户许可协议（[EULA](https://github.com/AstrBotDevs/AstrBot/blob/master/EULA.md)）。

例如，您可以选择接入如下（但不限于）模型提供商提供的模型服务：

- OpenAI 官方提供的模型服务（[OpenAI 官方网站](https://openai.com/)）
- Anthropic 官方提供的模型服务（[Anthropic 官方网站](https://www.anthropic.com/)）
- Google 提供的 Gemini 模型服务（[Google Cloud 官方网站](https://cloud.google.com/)）
- OpenRouter 提供的模型服务（[OpenRouter 官方网站](https://openrouter.ai/)）

## 以 DeepSeek 为例的接入步骤

以 DeepSeek 为例，假设您已经注册并登录了 DeepSeek 账户，接入步骤如下：

- 进入 [DeepSeek 控制台](https://platform.deepseek.com/)。
- 点击左侧导航栏的 “API Keys” 菜单，创建一个新的 API Key，并复制该 Key。
- 点击左侧导航栏下方的 “接口文档” 链接，进入 API 文档页面。
- 在 API 文档页面中，找到 “OpenAI 兼容接口” 相关的内容，记下 API Base URL，例如 `https://api.deepseek.com/v1`。（如果没有 /v1，就请加上 /v1）。
- 打开「模型提供商」→「对话」，点击「新增」，选择 `DeepSeek`。其他兼容 OpenAI API 的服务可选择 `OpenAI Compatible`。填写提供商名称、`API Key` 和 `API Base URL`。
- 点击「保存并获取模型」，找到想使用的模型，点击右侧 `+` 并确认模型已启用。如果无法获取模型列表，可先「保存配置」，再点击「自定义模型」并填写模型 ID。可通过模型旁的「测试模型」检查连通性。
- 进入「配置文件」，选择要使用的配置文件，在「AI」→「模型」中将「对话模型」设为刚添加的模型，点击右下角「保存配置」。此项用于 AstrBot 内置 AI。

## 使用环境变量加载 Key

> v4.13.0 之后引入

支持使用环境变量加载模型服务提供商的 API Key。在提供商配置页面，将 API Key 一栏填写为 `$环境变量名称` 的名称即可，例如填写 `$DEEPSEEK_API_KEY`。

## 其他模型类型

除了对话模型，你也可以在 WebUI 的 **模型提供商** 页面按分类接入其他能力：

- **判断模型**：用于让模型做简单的是非、选择或评分判断（在「模型提供商 → 判断」中配置）。
- **语音识别与语音合成**：让机器人听懂语音或回复语音，可在对应标签页配置（如 [DeepSeek 语音识别](./deepseek-stt.md)、[DeepSeek 语音合成](./deepseek-tts.md)、Whisper、Gemini、FishAudio、阿里云百炼、阶跃星辰等）。
- **嵌入与重排序**：主要用于知识库检索，可在对应标签页配置。

相关文档：[自定义大模型接入](./llm.md)、[配置自定义模型参数](../config/model-config.md)、[模型输入图片处理](./image-formats.md)。

## 使用 SenseVoice 在本地识别语音

1. 在运行 AstrBot 的 Python 环境中执行 `python -m pip install funasr-onnx modelscope`，并确保 AstrBot 能调用 FFmpeg。使用容器时，请在容器内安装依赖。
2. 打开 **模型提供商 → 语音转文字 → 新增**，选择 **SenseVoice(Local)**，打开 **启用** 并保存。默认的 [iic/SenseVoiceSmall-onnx](https://modelscope.cn/models/iic/SenseVoiceSmall-onnx) 首次下载约 242 MB，可直接在 CPU 上运行，无需安装 PyTorch 或自行导出模型。
3. 在 **配置文件** 中选择当前配置，确保已启用 AI。进入 **AI → 通用设置 → 图像与语音**，打开 **语音识别**，将 **默认语音转文本模型** 设为刚添加的提供商，点击 **保存配置**。发送一条语音消息，识别出的文字会交给当前的对话模型。

已有配置会保留原来的模型。要跳过本地导出，将模型名称改为 `iic/SenseVoiceSmall-onnx`，或填写已下载的完整模型目录路径（包含 `model_quant.onnx`）。
