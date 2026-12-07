# 接入 OpenDesign Go

## 配置对话模型

注册并登录 [OpenDesign Go](https://go.open-design.ai/)，在控制台中创建一个 API Key。

进入 AstrBot WebUI 的「模型提供商」→「对话」，点击「新增」，选择 `OpenDesign Go`。

填写提供商名称和 `API Key`，确认 `API Base URL`（`https://amr-link.open-design.ai/v1`），点击「保存并获取模型」。在模型列表中点击所需模型右侧的 `+`，确认模型已启用；也可先「保存配置」，再通过「自定义模型」填写准确的模型 ID。点击已配置模型旁的「测试模型」按钮可检查是否可用。

## 应用对话模型

进入「配置文件」，选择要使用的配置文件，在「AI」→「模型」中将「对话模型」设为刚添加的模型，点击右下角「保存配置」。此项用于 AstrBot 内置 AI。
