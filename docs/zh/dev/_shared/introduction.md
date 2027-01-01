<!-- #region overview -->
## 什么是 AstrBot 插件？ {#what-is-a-plugin}

插件是用来扩展 AstrBot 功能的程序。你可以用 Python 写一个插件，让机器人在聊天软件里响应指令、查询外部服务，或给 AI 提供可以调用的工具。

比如，你想让机器人记住用户的待办事项。用户可以直接在聊天软件里这样操作。

> **用户**　`/todo 添加 明天寄快递`
>
> **机器人**　已添加「明天寄快递」。
>
> **用户**　`/todo 列表`
>
> **机器人**　你有 1 项待办，明天寄快递。

AstrBot 负责接收消息、匹配指令、把回复发回原会话。插件负责解析待办内容、保存记录和生成回复。

## 插件能做什么？ {#features}

你可以使用插件实现你想要在聊天平台上实现的任何想法。包括指令、AI等等能力。

- **处理消息**。用[指令](./guides/commands.md)处理 `/todo`，也可以用[监听器](./guides/listeners.md)响应普通消息。
- **保存数据**。用[插件存储](./guides/storage.md)按用户保存待办。插件重载后，用户仍能查到之前的记录。
- **让 AI 调用你的代码**。把查询待办的函数注册为[工具](./guides/ai/tools.md)。用户问“明天有什么要做的？”时，模型就可以调用它来查询记录。
- **发送消息**。用[文转图](./guides/html-to-pic.md)把清单排成图片，也可以在约定的时间[主动发送提醒](./guides/send-message.md#proactive)。
- **[插件间服务调用](./guides/plugin-services.md)**。每日简报插件可以调用待办插件提供的查询服务，把今天到期的待办事项列入简报。
- **[插件可视化视图](./guides/plugin-views/index.md)**。你可以在 AstrBot WebUI 中创建一个待办看板，让用户按截止日期筛选任务、勾选已完成的事项。

## In-Process 和 SDK 插件的区别？ {#api-preference}

两种写法都能实现上面的待办插件。主要区别是插件在哪里运行，以及它如何与 AstrBot Core 交互。

- **In-Process** 插件和 Core 共用一个 Python 进程，可以直接访问事件对象。维护使用 `astrbot.api` 的插件时，选择这种写法。
- **SDK** 插件由独立于 Core 的进程（Runner）执行。它接收事件快照，通过 `astrbot_plugin` 调用已授权的服务。**从 AstrBot 4.31 开始，我们推荐用 SDK 开发新插件。**

先看一条更简单的指令。昵称为 Moon 的用户发送 `/hello`，机器人就回复 `Hello, Moon!`。切换「API 偏好」，可以对照同一条指令的两种写法。
<!-- #endregion overview -->

<!-- #region runtime -->
### 为什么引入新的插件运行时 {#why-sdk}

假设有人在聊天软件中向机器人查询天气。如果进程内插件在异步处理器里用同步 HTTP 请求等待天气接口，就会阻塞 Core 的事件循环。这时，即使另一位用户只发了一条 `/hello`，也可能要等天气查询结束才能收到回复。插件和 Core 还共用 Python 环境，升级天气插件的依赖也可能影响其他插件。

AstrBot 4.31 引入的运行时把插件代码和依赖移到 Core 进程之外。Core 可以监控本地 Runner，在它异常退出后尝试重启。

### SDK 插件运行模型 {#runtime-architecture}

**消息处理管线（Pipeline）** 是 AstrBot Core 处理消息时依次执行的一组步骤，包括匹配指令、解析参数、调用处理器和发送回复。In-Process 和 SDK 插件共用这条管线。Core 直接调用进程内插件的方法，SDK 插件的方法则在独立进程中执行。

#### 运行时组件 {#runtime-components}

- **宿主（Host）** 指 AstrBot Core。它通过 SDK Bridge 将插件声明的处理器注册到消息管线中，并向插件提供消息发送、模型调用、数据存储等服务。
- **插件运行器（Runner）** 在独立于 Core 的进程中加载插件。它根据 `metadata.yaml` 中的 `runtime.entrypoint` 创建插件实例，并在收到调用请求时执行对应的方法。
- **插件开发工具包（Plugin SDK）** 提供编写插件所需的类型、装饰器和服务接口。Python 插件从 `astrbot_plugin` 导入 `Star`、`MessageEvent` 和 `on`，通过 `self.context` 访问宿主提供的服务。

Host 与 Runner 之间采用**双向远程过程调用（RPC）**。Host 可以调用插件的处理器，插件也可以通过 SDK 请求 Host 执行操作。Core 启动的本地 Runner 使用标准输入输出（stdio）传输数据，Astr CLI 独立启动的 Runner 使用 WebSocket。

#### 处理器注册与调用 {#handler-invocation}

**处理器（Handler）** 是插件中响应特定事件的方法。以 SDK 版的 `/hello` 为例，`@on.command("hello")` 声明了指令的匹配规则，`greet` 是这条指令的处理器。

**注册（Registration）**。插件加载时，Host 与 Runner 进行**握手（Handshake）**，协商协议版本。Runner 将处理器 ID、指令名称和参数定义等信息返回给 Host。Core 据此注册指令，`greet` 的实现留在 Runner 中。

**调用（Invocation）**。Core 匹配到 `/hello` 后，Host 向 Runner 发送处理器 ID 和**事件快照（Event Snapshot）**。快照包含本次调用所需的消息内容、发送者、会话和指令参数。Runner 将快照还原为 SDK 的 `MessageEvent`，传给 `greet`。原始的 `AstrMessageEvent` 对象保留在 Core 进程中。

```mermaid
sequenceDiagram
    accDescr: 指令注册完成后，Moon 发送 /hello。Core 匹配指令，将处理器标识和事件快照发送给 Runner。Runner 执行 greet 并提交回复结果，Core 将问候发回原会话。
    participant U as 聊天软件
    participant H as Core (Host)
    participant R as Runner
    U->>H: Moon 发送 /hello
    H->>H: 匹配 /hello
    H->>R: 处理器 ID 和事件快照
    R->>R: 执行 greet(event)
    R-->>H: 提交结果（yield）
    H-->>U: Hello, Moon!
    H-->>R: 确认处理完成（ack）
```

`greet` 执行 `yield event.plain_result(...)` 时暂停，Runner 将回复结果交给 Core。Core 通过平台适配器将回复发回原会话，并在管线的后续阶段执行完毕后向 Runner 发送确认（`ack`）。Runner 收到确认后，才会从 `yield` 之后继续执行 `greet`。

#### 能力与授权 {#capability-grants}

**能力（Capability）** 是 Host 对一类操作的权限定义，例如 `message.send`。插件在 `metadata.yaml` 的 [`capabilities`](../sdk-star/guides/plugin-metadata.md#capabilities) 中声明所需能力。**授权（Grant）** 记录 Host 允许插件使用的能力及其作用范围。插件调用服务时，Host 会检查请求是否在授权范围内。

- **回复当前指令**。`greet` 通过 `yield` 提交本次调用的结果，无需额外申请 `message.send`。
- **[主动发送提醒](../sdk-star/guides/send-message.md#proactive)**。插件调用 `self.context.messages.send(...)` 向指定会话发送消息，需要获得 `message.send` 授权。

> [!NOTE]
> 能力授权只约束插件对 Host 服务的访问。插件进程能否读写本机文件或访问网络，取决于部署环境的权限设置。请只安装你信任的插件。
<!-- #endregion runtime -->
