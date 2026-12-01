# 大语言模型提供商

在 WebUI 的「模型提供商」→「对话」中点击「新增」，选择模型服务类型。兼容 OpenAI API 的服务可选择 `OpenAI Compatible`，并填写服务商提供的 API Base URL 和 API Key。

填写提供商名称和 `API Key`，确认 `API Base URL`，点击「保存并获取模型」。在模型列表中点击所需模型右侧的 `+`，确认模型已启用；也可先「保存配置」，再通过「自定义模型」填写准确的模型 ID。点击已配置模型旁的「测试模型」按钮可检查是否可用。

进入「配置文件」，选择要使用的配置文件，在「AI」→「模型」中将「对话模型」设为刚添加的模型，点击右下角「保存配置」。此项用于 AstrBot 内置 AI。

详细步骤见 [接入模型服务](./start.md)。

> 提供商连接配置保存在 `data/cmd_config.json` 的 `provider_sources` 字段，具体模型配置保存在 `provider` 字段。

## Google Vertex AI

选择 **Google Vertex AI**。使用 express 模式密钥时，项目 ID 留空；使用绑定项目的密钥时，填写项目和区域（需 `google-genai>=2.15.0`）。使用应用默认凭据（包括 `GOOGLE_APPLICATION_CREDENTIALS`）时，API Key 留空。在来源高级设置中填写此凭据可用的模型 ID，「保存并获取模型」将显示这些 ID。也可点击「保存配置 → 自定义模型」，输入此凭据可调用的模型 ID，再点击「测试模型」验证权限。
