# 接入 Xindu

[Xindu](https://xindu.xyz) 提供兼容 OpenAI API（Chat Completions 与 Responses）的模型网关服务，支持通过统一的 API Key 接入多种主流大模型。

## 配置对话模型

1. 前往 [Xindu](https://xindu.xyz) 注册并登录账户，在控制台创建一个 API Key 留存备用。
2. 进入 AstrBot WebUI 的「模型提供商」→「对话」，点击「新增」，选择 `Xindu`（如需使用 Responses 接口，也可选择 `OpenAI Responses` 并将 `API Base URL` 设为 `https://xindu.xyz/v1`）。
3. 填写提供商名称和 `API Key`，确认 `API Base URL` 为 `https://xindu.xyz/v1`，点击「保存并获取模型」。
4. 在模型列表中点击所需模型右侧的 `+`，确认模型已启用；也可先「保存配置」，再通过「自定义模型」填写准确的模型 ID。点击已配置模型旁的「测试模型」按钮可检查是否可用。

## 应用对话模型

进入「配置文件」，选择要使用的配置文件，在「AI」→「模型」中将「对话模型」设为刚添加的模型，点击右下角「保存配置」。此项用于 AstrBot 内置 AI。

对机器人输入 `/provider` 指令，也可将当前会话切换到刚刚添加的 Xindu 模型。
