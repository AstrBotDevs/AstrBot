<!-- #region event -->
在[最小实例](./simple.md)里，我们注册了 `hello` 指令，用户输入 `/hello` 就能收到回复。如果用户只发一句 `hello`，你也想让插件回应，该怎么做呢？

这两种情况都在监听消息事件。用**指令**时，AstrBot 会帮你匹配指令名、解析参数。用**监听器**时，你可以按消息内容、来源等条件筛选。要在请求模型、发送回复等特定时机执行代码，可以使用**事件钩子**。

| 你想做什么 | 选择 | 触发时机 |
| --- | --- | --- |
| 让用户输入 `/add 3 4`，自动解析两个数字 | [指令](./commands.md) | 唤醒后，指令名称和参数匹配时 |
| 收到私聊中的 `ping` 就回复，或筛选某个平台的群消息 | [监听器](./listeners.md) | 收到满足过滤条件的消息时，无需指令前缀 |
| 在请求模型前补充上下文，或在回复发出后记录结果 | [事件钩子](./hooks.md) | AstrBot 执行到指定处理阶段时 |

`/math add` 和 `/math sub` 这样的多级指令也属于指令，详见[指令组](./commands.md#groups)。钩子还可以响应插件加载等与单条消息无关的事件，因此并非每个钩子都能拿到消息对象。

<span id="消息与事件"></span>

## 消息与事件 {#event}

AstrBot 将平台消息包装成事件，按匹配条件交给插件。消息来源（UMO）标识平台实例、会话类型和会话 ID，可用于[主动发送](./send-message.md#proactive)或[等待回复](./session-control.md)。
<!-- #endregion event -->

<!-- #region chain -->
### 消息链

![message-chain](https://files.astrbot.app/docs/zh/dev/star/guides/message-chain.svg)

消息链按原始顺序保存消息段。一条消息可以先 @ 某人，再附上文字和图片。如果只读纯文本，就会丢失提及对象和图片等信息。

| 消息段 | 内容 |
| --- | --- |
| `Plain`、`At` | 文本、提及某位用户 |
| `Image`、`Record`、`Video`、`File` | 图片、语音、视频、文件 |
| `Face`、`Node`、`Nodes` | 表情、单个转发节点、多个转发节点。支持情况取决于平台，例如 OneBot v11 |
<!-- #endregion chain -->

<!-- #region priority -->
<span id="优先级"></span>

## 优先级 {#priority}

多个处理器同时匹配时，`priority` 数值越大越先执行，默认值是 `0`。同一优先级按注册顺序执行。比如，下面的指令就会先于默认优先级的处理器执行。把这个方法放在插件类中，替换原来的 `hello` 方法。
<!-- #endregion priority -->

<!-- #region stop -->
<span id="控制事件传播"></span>

## 控制事件传播 {#propagation}

同一条消息可能同时匹配指令和监听器。发出回复后，事件默认继续传播。如果你发现插件回复后模型又答了一次，可以在处理完成后停止传播。这样后续消息处理器和模型就会跳过这条消息。
<!-- #endregion stop -->
