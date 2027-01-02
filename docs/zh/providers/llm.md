# 大语言模型提供商

在 WebUI 的「模型提供商」→「对话」中点击「新增」，选择模型服务类型。兼容 OpenAI API 的服务可选择 `OpenAI Compatible`，并填写服务商提供的 API Base URL 和 API Key。

填写提供商名称和 `API Key`，确认 `API Base URL`，点击「保存并获取模型」。在模型列表中点击所需模型右侧的 `+`，确认模型已启用；也可先「保存配置」，再通过「自定义模型」填写准确的模型 ID。点击已配置模型旁的「测试模型」按钮可检查是否可用。

进入「配置文件」，选择要使用的配置文件，在「AI」→「模型」中将「对话模型」设为刚添加的模型，点击右下角「保存配置」。此项用于 AstrBot 内置 AI。

详细步骤见 [接入模型服务](./start.md)。

> 提供商连接配置保存在 `data/cmd_config.json` 的 `provider_sources` 字段，具体模型配置保存在 `provider` 字段。

## Command Code

在「模型提供商」→「对话」→「新增」中选择 **Command Code**，填写 API Key，保留预填的 `https://api.commandcode.ai/provider/v1`，点击「保存并获取模型」。此预设列出支持 Chat Completions 的模型。需要其他接口时，选择 **OpenAI Responses** 或 **Anthropic Compatible**（例如仅支持 Messages 的 Claude 模型），填写同一地址和密钥。

已有的上述兼容配置（包括 **OpenAI Compatible**）直连官方地址时无需重建。AstrBot 自动发送 [CommandCode-Session-Id](https://commandcode.ai/docs/provider#session-id)，同一对话复用，新对话使用新值。手动设置的同名请求头优先；如果之前填了临时固定值，请在「高级配置」→「自定义请求头」中删除该项并保存，启用自动分配。
