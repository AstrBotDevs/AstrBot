# 内置 Agent 执行器

默认情况下，AstrBot 内置 Agent 执行器为默认执行器，您不用进行任何配置，即可使用 AstrBot 的强大的内置 Agent 执行器。`✨ 接入模型服务` 中就是在配置 `内置 Agent 执行器` 的 AI 提供商。

![image](https://files.astrbot.app/docs/source/images/astrbot-agent-runner/image.png)

在内置 Agent 执行器下，您可以使用 AstrBot 的 [MCP 服务器](../../use/mcp.md)、[知识库](../../use/knowledge-base.md)、[网页搜索](../../use/websearch.md)、人格功能。

## 群聊任务进行时的新 @

打开 **配置文件**，选择群聊使用的配置文件，在 **AI → 其他配置 → 群聊任务进行时的新 @** 中选择处理方式。默认允许群成员通过直接 @ 机器人补充当前任务。选择 **仅允许发起人补充** 后，其他成员的 @ 将排队。选择 **每次 @ 独立排队** 后，同一成员再次 @ 也会另起一轮。排队的消息保留原文和引用内容，继续使用同一会话的历史。
