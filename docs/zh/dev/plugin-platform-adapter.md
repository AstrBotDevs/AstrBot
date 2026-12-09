---
outline: deep
---

# 开发一个平台适配器

AstrBot 支持以插件的形式接入自定义平台适配器，你可以自行接入尚未内置的平台（如哔哩哔哩私信、Minecraft 或企业内部 IM）。

我们以一个平台 `FakePlatform` 为例展开讲解。

首先，在插件目录下新增 `fake_platform_adapter.py` 和 `fake_platform_event.py` 文件。前者主要是平台适配器的实现，后者是平台事件的定义。

## 平台适配器

假设 FakePlatform 的客户端 SDK 是这样：

```py
import asyncio


class FakeClient:
    """模拟一个消息平台，这里 5 秒钟下发一个消息"""

    def __init__(self, token: str, username: str):
        self.token = token
        self.username = username
        # ...

    async def start_polling(self):
        while True:
            await asyncio.sleep(5)
            await getattr(self, "on_message_received")(
                {
                    "bot_id": "123",
                    "content": "新消息",
                    "username": "zhangsan",
                    "userid": "123",
                    "message_id": "asdhoashd",
                    "group_id": "group123",
                }
            )

    async def send_text(self, to: str, message: str):
        print("发了消息:", to, message)

    async def send_image(self, to: str, image_path: str):
        print("发了消息:", to, image_path)
```

我们创建  `fake_platform_adapter.py`：

```py
import asyncio

# AstrBot v4.30.0 之前的导入方式：
# from astrbot.core.platform.message_session import MessageSesion as MessageSession
from astrbot.api.platform import (
    Platform,
    AstrBotMessage,
    MessageMember,
    MessageSession,
    PlatformMetadata,
    MessageType,
    register_platform_adapter,
)
from astrbot.api.event import MessageChain
from astrbot.api.message_components import (
    Plain,
    Image,
    Record,
)  # 消息链中的组件，可以根据需要导入
from astrbot.api import logger
from .client import FakeClient
from .fake_platform_event import FakePlatformEvent


# 注册平台适配器。第一个参数为平台名，第二个为描述，第三个为默认配置模板（必填非空字典）。
# 非流式平台务必在装饰器和下方 self.meta() 两处均设置 support_streaming_message=False！
@register_platform_adapter(
    "fake",
    "fake 适配器",
    default_config_tmpl={"token": "your_token", "username": "bot_username"},
    support_streaming_message=False,
)
class FakePlatformAdapter(Platform):
    def __init__(
        self, platform_config: dict, platform_settings: dict, event_queue: asyncio.Queue
    ) -> None:
        super().__init__(platform_config, event_queue)
        self.settings = platform_settings  # platform_settings 平台设置。

    async def send_by_session(
        self, session: MessageSession, message_chain: MessageChain
    ):
        # 主动推送（context.send_message / Cron 定时任务）会调用此方法
        for seg in message_chain.chain:
            if isinstance(seg, Plain):
                await self.client.send_text(to=session.session_id, message=seg.text)
            elif isinstance(seg, Image):
                img_path = await seg.convert_to_file_path()
                await self.client.send_image(to=session.session_id, image_path=img_path)
        await super().send_by_session(session, message_chain)

    def meta(self) -> PlatformMetadata:
        # 必须实现。注意 self.meta() 不会自动继承装饰器的 support_streaming_message / support_ui_interaction
        return PlatformMetadata(
            name="fake",
            description="fake 适配器",
            id=self.config.get("id", "fake"),
            support_streaming_message=False,
        )

    def create_event(self, message: AstrBotMessage) -> FakePlatformEvent:
        # 必须为同步方法（def，不可 async def）；供 StarTools.create_event() 构造合成事件
        return FakePlatformEvent(
            message_str=message.message_str,
            message_obj=message,
            platform_meta=self.meta(),
            session_id=message.session_id,
            client=self.client,
        )

    async def run(self):
        # 必须实现，这里是主要逻辑。

        # FakeClient 是我们自己定义的，这里只是示例。这个是其回调函数
        async def on_received(data):
            logger.info(data)
            abm = await self.convert_message(data=data)  # 转换成 AstrBotMessage
            await self.handle_msg(abm)

        # 初始化 FakeClient
        self.client = FakeClient(self.config["token"], self.config["username"])
        self.client.on_message_received = on_received
        await self.client.start_polling()  # 持续监听消息，这是个堵塞方法。

    async def convert_message(self, data: dict) -> AstrBotMessage:
        # 将平台消息转换成 AstrBotMessage
        # 这里就体现了适配程度，不同平台的消息结构不一样，这里需要根据实际情况进行转换。
        abm = AstrBotMessage()
        abm.type = (
            MessageType.GROUP_MESSAGE
        )  # 还有 MessageType.FRIEND_MESSAGE，对应私聊。具体平台具体分析。重要！
        abm.group_id = data["group_id"]  # 如果是私聊，这里可以不填
        abm.message_str = data["content"]  # 纯文本消息。重要！
        abm.sender = MessageMember(
            user_id=data["userid"], nickname=data["username"]
        )  # 发送者。重要！
        abm.message = [
            Plain(text=data["content"])
        ]  # 消息链。如果有其他类型的消息，直接 append 即可。重要！
        abm.raw_message = data  # 原始消息。
        abm.self_id = data["bot_id"]
        # 群聊场景 session_id 应设为群 ID（私聊才设为发送者 ID），否则群内每个成员都会被隔离成独立会话
        abm.session_id = data["group_id"] if abm.type == MessageType.GROUP_MESSAGE else data["userid"]
        abm.message_id = data["message_id"]  # 消息 ID。

        return abm

    async def handle_msg(self, message: AstrBotMessage):
        # 处理消息
        message_event = self.create_event(message)
        self.commit_event(message_event)  # 提交事件到事件队列。不要忘记！
```


`fake_platform_event.py`：

```py
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.platform import AstrBotMessage, PlatformMetadata
from astrbot.api.message_components import Plain, Image
from .client import FakeClient


class FakePlatformEvent(AstrMessageEvent):
    def __init__(
        self,
        message_str: str,
        message_obj: AstrBotMessage,
        platform_meta: PlatformMetadata,
        session_id: str,
        client: FakeClient,
    ):
        super().__init__(message_str, message_obj, platform_meta, session_id)
        self.client = client

    async def send(self, message: MessageChain):
        for i in message.chain:  # 遍历消息链
            if isinstance(i, Plain):  # 如果是文字类型的
                await self.client.send_text(to=self.get_sender_id(), message=i.text)
            elif isinstance(i, Image):  # 如果是图片类型的
                # convert_to_file_path() resolves supported media refs through
                # the shared media utilities.
                img_path = await i.convert_to_file_path()
                await self.client.send_image(
                    to=self.get_sender_id(), image_path=img_path
                )

        await super().send(message)  # 需要最后加上这一段，执行父类的 send 方法。

    async def send_streaming(self, generator, use_fallback: bool = False):
        # 基类 AstrMessageEvent.send_streaming() 是空操作！
        # 即使平台不支持原生流式，也务必覆写此方法缓冲并发送，否则开启流式回复时 LLM 回复会被静默丢弃。
        buffer = MessageChain()
        async for chain in generator:
            buffer.chain.extend(chain.chain)
        if buffer.chain:
            await self.send(buffer)
        await super().send_streaming(generator, use_fallback)
```

## 媒体消息处理

平台适配器不需要在每个平台里重复实现媒体解析逻辑。你只需要把平台消息转换成 AstrBot 的消息组件，组件里的 `file` / `url` 可以保存以下媒体引用：

- 本地路径，例如 `/tmp/a.jpg`
- 标准 `file:` URI，例如 `file:///tmp/a.jpg`
- HTTP(S) URL，例如 `https://example.com/a.jpg`
- `base64://`，例如 `base64://iVBORw0KGgo...`
- Data URI，例如 `data:image/png;base64,iVBORw0KGgo...`
- 历史兼容的裸 base64，例如 `iVBORw0KGgo...`，但新代码不推荐主动生成这种格式

如果你手上已经是本地文件，推荐使用组件提供的构造方法，它会生成标准 `file:` URI：

```py
from astrbot.api.message_components import Image, Record, Video

abm.message.append(Image.fromFileSystem("/tmp/image.png"))
abm.message.append(Record.fromFileSystem("/tmp/audio.wav"))
abm.message.append(Video.fromFileSystem("/tmp/video.mp4"))
```

如果平台只给了可访问的 URL，直接放到组件里即可：

```py
abm.message.append(Image(file=image_url, url=image_url))
abm.message.append(Record(file=audio_url, url=audio_url))
abm.message.append(Video(file=video_url, url=video_url))
```

进入插件和 LLM 前，AstrBot 的预处理阶段会尽量把消息链里的媒体标准化：

- `Image` 会通过统一媒体处理工具落地为本地文件，并在需要时转换为 JPEG。
- `Record` 会落地为本地文件，并在需要时转换为 WAV。
- `Reply` 中的 `Image` / `Record` 也会做同样处理。
- 这些由核心创建的临时文件会挂到当前事件上，在事件结束后清理。

发送消息时，如果平台 SDK 需要本地文件路径，调用组件的 `convert_to_file_path()` 即可，不要手写 `path.startswith("file://")` 之类的判断：

```py
if isinstance(i, Image):
    image_path = await i.convert_to_file_path()
    await self.client.send_image(to=self.get_sender_id(), image_path=image_path)
elif isinstance(i, Record):
    audio_path = await i.convert_to_file_path()
    await self.client.send_audio(to=self.get_sender_id(), audio_path=audio_path)
elif isinstance(i, Video):
    video_path = await i.convert_to_file_path()
    await self.client.send_video(to=self.get_sender_id(), video_path=video_path)
```

如果适配器自己下载了平台媒体并写入 AstrBot 临时目录，请在创建事件后把路径登记到事件上，避免事件结束后留下临时文件：

```py
message_event.track_temporary_local_file(temp_media_path)
```

最后，main.py 只需这样，在初始化的时候导入 fake_platform_adapter 模块。装饰器会自动注册。

```py
from astrbot.api.star import Context, Star


class MyPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        from .fake_platform_adapter import FakePlatformAdapter  # noqa
```

搞好后，运行 AstrBot：

![image](https://files.astrbot.app/docs/source/images/plugin-platform-adapter/QQ_1738155926221.png)

这里出现了我们创建的 fake。

![image](https://files.astrbot.app/docs/source/images/plugin-platform-adapter/QQ_1738155982211.png)

启动后，可以看到正常工作：

![image](https://files.astrbot.app/docs/source/images/plugin-platform-adapter/QQ_1738156166893.png)

## 进阶选项与生命周期

`@register_platform_adapter` 还支持以下常用可选参数：

- `adapter_display_name`：WebUI 中显示的友好名称。
- `logo_path`：平台 Logo 路径（`>= v4.3.0`）。**注意：路径相对于定义该适配器类的 `.py` 文件所在目录解析，而非插件根目录**（若适配器位于 `adapters/my_adapter.py`，请使用相对 `adapters/` 的路径）。
- `support_streaming_message`：是否支持原生流式输出（默认 `True`；非流式平台须在装饰器与 `self.meta()` **两处均设 `False`**，且事件类必须覆写 `send_streaming`）。
- `i18n_resources` / `config_metadata`：自定义配置项表单与多语言资源（`>= v4.16.0`，见下方格式说明）。
- `support_ui_interaction`：是否支持插件交互视图与 `@filter.ui_action` 回调（`>= v4.30.0`，须同时在 `self.meta()` 中设置，详见[消息交互组件](./star/guides/plugin-views/chat-message.md)）。

`Platform` 子类可按需重写 `async def terminate(self)`（卸载/停用时释放连接）、**同步 `def create_event(self, message)`**（供 `StarTools.create_event` 构造事件，`>= v4.26.0`）以及 `async def webhook_callback(self, request)`（接入统一 Webhook 模式）。另注意 `MessageSession.platform_id` 为 `init=False` 只读字段，手动构造 `MessageSession` 时请传 `MessageSession(platform_name=<platform_id>, message_type=..., session_id=...)`。

### 统一 Webhook 模式（`webhook_callback`）

支持以 HTTP Webhook 接收第三方平台回调（免鉴权，支持 `GET` 与 `POST`）：

- **回调地址**：`/api/platform/webhook/{webhook_uuid}` 与 `/api/v1/webhooks/platforms/{webhook_uuid}`。
- **自定义适配器必须显式配置 Webhook 字段**：框架的自动生成 UUID 仅针对 8 个内置平台，自定义适配器必须在 `default_config_tmpl` 中包含 `"unified_webhook_mode": True` 与 `"webhook_uuid": ""`（供用户填写或自动初始化），否则所有回调都会返回 404。
- **`request` 为 `DashboardRequest` 对象**（不是 FastAPI `Request` 或 `astrbot.api.web.request`）：
  - 查询参数：`request.args.get("key", default=None)`（非 `query_params`）
  - 请求体：`await request.get_data() -> bytes`、`await request.get_json(silent=True)`、`await request.form`、`await request.files`
  - 元信息：`request.method`、`request.path`、`request.headers`、`request.cookies`、`request.content_type`、`request.remote_addr`
- **返回值**：支持 `str`、`bytes`、`dict`、`list`、`(content, status_code)`、`(content, status_code, headers_dict)` 或 FastAPI `Response`。
- **`run()` 必须保持存活**：Webhook 模式下让 `run()` 等待一个 `asyncio.Event`，在 `terminate()` 中 `set()` 退出。

```python
@register_platform_adapter(
    "my_webhook",
    "Webhook 平台示例",
    default_config_tmpl={
        "unified_webhook_mode": True,
        "webhook_uuid": "replace-with-your-uuid",
        "my_webhook_secret": "",
    },
    support_streaming_message=False,
)
class MyWebhookAdapter(Platform):
    def __init__(self, platform_config, platform_settings, event_queue):
        super().__init__(platform_config, event_queue)
        self._shutdown = asyncio.Event()

    async def run(self):
        await self._shutdown.wait()

    async def terminate(self):
        self._shutdown.set()

    async def webhook_callback(self, request):
        if request.method == "GET":
            return request.args.get("challenge", ""), 200
        raw_body = await request.get_data()
        payload = await request.get_json(silent=True) or {}
        # 验签、转换为 AstrBotMessage 并调用 self.commit_event(...)
        return {"ok": True}, 200
```

### 自定义配置表单与多语言（`config_metadata` & `i18n_resources`）

- 必须提供非空的 `default_config_tmpl`，否则 `config_metadata` 与 `i18n_resources` 会被忽略。
- `config_metadata` 会被合并进全局共享的平台字段表——**所有自定义配置键务必添加 `<adapter_name>_` 前缀**（如 `"my_webhook_secret"`），切勿使用 `"token"`、`"url"` 等通用键名，否则会覆盖其他内置适配器的配置项！
- `i18n_resources` 为按 locale 分组的扁平字段映射 `{ "<locale>": { "<field_key>": { "description": "...", "hint": "...", "labels": [...] } } }`；提供 `i18n_resources` 后，所有在 `config_metadata` 中声明的文案属性都应在各 locale 中补齐，否则缺失项会直接显示原始翻译键。

```python
config_metadata = {
    "my_webhook_secret": {
        "type": "string",
        "description": "签名密钥",
        "hint": "用于校验 Webhook 回调签名",
        "secret": True,
    }
}
i18n_resources = {
    "zh-CN": {"my_webhook_secret": {"description": "签名密钥", "hint": "用于校验 Webhook 回调签名"}},
    "en-US": {"my_webhook_secret": {"description": "Signing Secret", "hint": "Used to verify webhook signatures"}},
}
```
