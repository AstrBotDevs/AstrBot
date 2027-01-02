# 子代理 {#agent-handsoff-与-subagent}

子代理让内置 AI 把任务交给具有独立上下文的后台 Agent，同时继续主会话。无需安装额外插件。

## 启用子代理

进入对应配置档的 **配置文件 → AI → 能力 → 子代理**，启用后即可使用通用子代理。并发数默认 3，超时默认 600 秒，包含排队时间。

![子代理能力设置](images/subagent-settings-zh.png)

## 配置专用 Agent

1. 点击 **配置专用 Agent**，然后点击 **新建 Agent**。
2. 选择 AstrBot 运行时，填写名称和描述。描述帮助主 Agent 判断何时委派任务。
3. 选择人格和聊天模型，留空则跟随主 Agent。
4. 保存并关闭弹窗，在 **专用 Agent 配置** 中勾选该 Agent。

![子代理管理页面](images/subagent-create-zh.png)

![新建 Agent 表单](images/subagent-edit-zh.png)

所选人格提供提示词、工具和技能，权限受父 Agent 与当前配置档可委派能力的限制。如果专用 Agent 所选人格显式声明了工具，即使这些工具不在父 Agent 当前轮次的工具集中，只要它们处于启用状态且属于当前配置档允许的插件/工具范围，也会按声明解析供子代理使用（同名工具优先沿用父 Agent 已解析的实例，且子代理管理类工具不会下放）；若未显式声明工具列表，则仅继承父 Agent 当轮可委派的工具。步数上限、工具超时等其他设置在创建会话时继承主 Agent。配置修改适用于新会话。

点击卡片即可编辑 Agent。删除前，需要先解除配置档或其他 Agent 配置对它的引用。不可用运行时的配置仍会保留，但不能启动新会话。

## 委派任务与追加指令

可以对主 Agent 说：“让子代理审阅这份报告，我们继续讨论下一步。”主 Agent 通过以下工具管理任务：

| 工具 | 用途 |
| --- | --- |
| `spawn_agent` | 启动后台任务。 |
| `list_agents` | 查看任务状态。 |
| `wait_agent` | 等待一个或多个任务完成（支持 `any` 或 `all` 模式，默认超时 30 秒、上限 60 秒；设为 `0` 可立即查看状态；等待超时不会取消正在运行的子代理）。 |
| `get_agent_result` | 读取结果。 |
| `send_message` | 向已有 Agent 追加指令。 |
| `cancel_agent` | 停止任务。 |

配置弹窗只管理保存的 Agent 配置；查看或停止运行中的任务，请让主 Agent 操作。子代理不能继续创建子代理。

委派输入支持文本、图片和文件引用，不会自动附带原用户消息中的图片。内置运行时会保留子代理的对话历史。通过 `send_message` 追加图片时，图片和同条消息中的文字会一起进入新一轮，当前任务运行期间会排队等待。文件仍以文本引用传递。

## 重启与会话行为

同一会话内的用户共享子代理。结果始终返回原父会话，切换会话不会改变投递目标。父会话已删除或停止时不会唤醒。

重启后，排队中和未完成的任务会标记为已中断，不会自动重放。查看状态后，可以让主 Agent 发送新指令，在原子代理会话中继续。

## 升级说明

原侧边栏的 **子代理编排 / 子代理管理** 已移至 **配置文件 → AI → 能力 → 子代理 → 配置专用 Agent**。旧地址 `/subagent` 仍可访问。

原有全局设置和专家配置会自动迁移，已有会话与历史会保留。

API 调用方应将 `/api/v1/subagents/config` 和 `/api/subagent/config` 替换为 `/api/v1/agent-configs` 与 `/api/v1/agent-configs/{config_id}`。使用 `/api/v1/agent-runtimes` 查询运行时及默认配置。这些接口需要 `config` 权限，参见 [OpenAPI 权限](../dev/openapi-scopes.md)。

在插件中运行 Agent 并读取运行事件，请参阅 [SDK](../dev/sdk-star/guides/ai/agent.md#run-session-agent) 或 [In-Process](../dev/star/guides/ai/agent.md#run-session-agent) 指南。
