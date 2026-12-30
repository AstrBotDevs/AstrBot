# 接入 Protoface

[Protoface](https://www.protoface.com/) 通过兼容 OpenAI 的 API 提供按量计费的文本模型。

## 获取 API Key

1. 在 [Protoface](https://app.protoface.com/signup) 注册账号。
2. 充值以启用 LLM 访问，然后在控制台创建 API Key。

## 在 AstrBot 中配置

1. 在 AstrBot WebUI 中打开「模型提供商」→「对话」，点击「新增」，选择 `Protoface`。
2. 填入 Protoface API Key，并确认 **API Base URL** 为 `https://llm.protoface.com/v1`。
3. 点击「保存并获取模型」，在目标模型旁点击 `+` 并确认已启用。如果无法获取模型列表，点击「保存配置」，再点击「自定义模型」并填入准确的模型 ID。
4. 点击模型旁的「测试模型」检查连接。
5. 打开「配置文件」，选择要使用的配置，进入「AI」→「模型」，将「对话模型」设为刚添加的模型，再点击右下角「保存配置」。

例如，DeepSeek V4.1 Flash 的模型 ID 为 `deepseek/deepseek-v4.1-flash-1214`。模型列表也会显示其他可用文本模型，包括 Kimi 和 GLM 模型。

API 设置请参阅 [Protoface LLM 快速入门](https://docs.protoface.com/guides/llm-inference)，最新价格和能力请参阅 [DeepSeek V4.1 Flash 模型页面](https://www.protoface.com/models/deepseek-deepseek-v4.1-flash-1214)。

> 请勿公开 API Key。AstrBot 也支持从环境变量读取密钥，例如 `$PROTOFACE_API_KEY`。
