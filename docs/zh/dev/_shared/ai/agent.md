<!-- #region intro -->
使用会话 Agent 继续用户正在进行的对话。内置 Agent 会沿用会话的人格、历史、工具、Skill 和钩子。如果任务只需要专用的提示词和工具，可以[自定义 Agent](#build-agent)。
<!-- #endregion intro -->

<!-- #region recap -->
## 调用会话 Agent {#run-session-agent}

重载插件，发送 `/recap`，让 Agent 用三句话总结当前对话。将正在处理的事件作为 `source_event` 传入，AstrBot 就能确定触发消息和会话。
<!-- #endregion recap -->

<!-- #region delivery -->
`run_turn()` 提交一轮输入并返回运行句柄。同一会话中的请求会排队执行。`await run.result()` 等待执行、历史保存和输出处理全部完成。

- `send_to_user=True` 时，AstrBot 接受请求后会负责投递，跳过原消息的默认模型回复。其他插件仍能处理原消息，当前处理器无需重复发送 `result.text`。
- 默认的 `send_to_user=False` 模式下，插件取得结果并自行处理，原消息仍遵循正常的回复规则。两种方式都会保存本轮历史。

默认使用当前对话。传入 `conversation_id=cid` 可以指定同一会话的另一段已有对话。要停止执行，请用 `await run.cancel()`，取消等待结果的任务不会停止这一轮。
<!-- #endregion delivery -->

<!-- #region continue-turn -->
### 继续对话与追加输入 {#follow-up}

```py
# Queue another turn in this exact conversation, inheriting the output policy.
next_run = await run.follow_up(
    input_message=[PlainInput(text="再给出三条改进建议。")],
)

# Submit steering while the current turn is still active.
receipt = await run.steer(
    input_message=[PlainInput(text="补充：请重点说明安全隐患。")],
)
if receipt is not None:
    consumed = await receipt
```

`follow_up()` 在原 runtime 和 conversation 中排队开始下一轮。`steer()` 向活跃 turn 追加输入：被拒绝时返回 `None`，接收时返回 `InputReceipt`，等待回执得到的布尔值表示输入是否已消费并保存。被拒绝的输入不会自动排队。目前 steer 中的图片、文件以文本引用传递。

在原生 runtime 中，steer 会中断正在进行的模型生成，并在同一 turn 内带上补充消息重新请求模型。如果一批工具已在执行，runner 会等工具结果返回，再将 steer 加入下一次模型请求。如果 steer 改变了做法且任务还需继续，临时提示会请模型先用一两句可见文字说明接下来怎么调整。

使用事件存储的主会话会增量保存用户和助手消息。助手的工具调用会在执行工具前持久化，工具结果保存在 `message.appended` 中；`tool.started` 和 `tool.finished` 仅作为运行时通知，不写入会话事件表。执行中断后缺失的工具结果，会在准备下一轮上下文时补为结果未知。

用 `session = await run.get_session()` 获取最新的会话快照。其 `state` 为 `idle`、`queued`、`running` 或 `closed`，还包含 `ref`、`pending_turn_count` 和 `active_turn_id`。

Core 根据 `source_event` 或当前活跃的同 UMO 事件解析权限。没有来源事件的后台调用使用 member 权限，来源事件与目标 UMO 不一致会报错。

不要在当前 turn 的工具中等待同 session 的排队 turn 完成，这会形成互相等待。可以提交后返回，或按目的使用 steer。
<!-- #endregion continue-turn -->

<!-- #region runtime-events -->
## 读取运行事件 {#runtime-events}

在上面的 `/recap` 示例中，将 `await run.result()` 替换为下面的代码，保留方法内的缩进。`run.events()` 返回带有类型的事件，`type` 是事件名，`payload` 是具体数据。不同的读取者可以分别重放事件，读取本身不会触发消息发送。

```python
async for item in run.events():
    if item.type == "text.delta":
        print(item.payload.text, end="")
    elif item.type == "message.completed":
        print(item.payload.message_id, item.payload.content)

result = await run.result()
print(result.status, result.text)
```

| 事件 | 用途 |
| --- | --- |
| `text.delta`、`reasoning.delta` | 展示增量内容。 |
| `message.completed` | 按 `message_id` 用完整快照替换该消息的增量内容。 |
| `output.ready` | 在 `send_to_user=False` 时收集待发送消息。 |
| `tool.started/progress/finished/rejected` | 跟踪工具执行。 |
| `request.started/finished` | 跟踪提供商调用。 |
| `usage.updated` | 读取累计用量；替换上次快照，不要累加。 |
| `turn.started/prepared/finished` | 跟踪 turn 生命周期。`turn.finished` 在输出处理后发布。 |

`result.content` 包含最终回复，`result.text` 提取其中的纯文本。`result.usage` 提供累计用量，`result.metrics.steps` 提供执行步数。未知用量为 `None`，不等同于零；缓存命中 token 包含在输入 token 中。
<!-- #endregion runtime-events -->

<!-- #region custom-agent -->
## 构建自定义 Agent {#build-agent}

配置支持工具调用的聊天模型，用下方示例替换 `main.py`，重载后发送 `/quote`。Agent 可以调用 `lookup_price` 获取茶的单价（3 美元），再算出两杯茶的总价（6 美元）。这个工具只提供给当前 Agent。
<!-- #endregion custom-agent -->
