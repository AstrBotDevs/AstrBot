# 插件间服务调用 <Badge type="warning" text="beta" />

通过 `ctx.service` 调用同一个 AstrBot 实例中其他插件提供的异步方法。以下示例使用一个原样返回文本的 `echo-me` 服务。

## 提供服务

### 定义契约

在插件根目录的 `service_protocol.py` 中定义服务契约。用 `@service_contract(...)` 声明服务 ID，并在 `Protocol` 中声明至少一个公开的异步方法。

**协议类及其所有公开方法都要写文档字符串（docstring）。** 在类上说明服务用途，在方法上说明行为、参数含义和返回值约定。调用方需要处理的异常或留意的副作用也应注明。发布类型存根时，在存根里保留这些文档字符串。

**契约方法的参数和返回值都必须可序列化。** 建议使用可用 JSON 表示的数据，例如字符串、数值、布尔值、`None`、列表和键为字符串的字典。复杂对象应先转换为普通数据。回调使用插件 ID 和服务 ID 登记，函数、绑定方法和服务句柄不能作为契约数据传递。

`service_id` 以小写英文字母开头，可包含小写字母和数字，片段之间用单个连字符分隔。`echo-me` 和 `echo-2` 都合法。给 `@service_contract` 传入 `echo_me` 或 `EchoMe` 等不合规的 ID 时会抛出 `ValueError`。

下面的契约声明了 `echo()`。

```python
from typing import Protocol

from astrbot.api.star import service_contract


@service_contract("echo-me")
class EchoService(Protocol):
    """A text round-trip service for checking plugin connectivity."""

    async def echo(self, text: str) -> str:
        """Return the supplied text unchanged."""
        ...
```

保持已发布的服务契约稳定。同一个插件主版本内，保留既有服务 ID，并让已有调用继续兼容。删除方法、新增必填参数或以不兼容的方式改变返回值结构时，应提升**提供方插件的主版本号**，并在更新说明里给出迁移方式。

### 注册实现

编写独立的 `EchoServiceImpl` 类继承 `EchoService`。在插件的 `initialize()` 中将协议类和实现实例配成元组传给 `provide()`，注册表会从协议中读取服务 ID。服务会在 `initialize()` 成功返回后发布。

```python
from astrbot.api.star import Star

from .service_protocol import EchoService


class EchoServiceImpl(EchoService):
    async def echo(self, text: str) -> str:
        return text


class EchoProvider(Star):
    async def initialize(self) -> None:
        self.context.service.provide((EchoService, EchoServiceImpl()))
```

示例提供方的 `metadata.yaml` 使用 `author: Team-Alpha` 和 `name: image-tools`。

传多个元组可一次登记多个服务。注册表先校验这一批的全部条目，再统一登记。已有元组列表时，可用 `provide(*registrations)` 展开。

## 调用服务

### 调用方式

安装并启用服务提供方。常驻组件用 `attach()` 绑定依赖，指令等临时调用用 `require()` 获取句柄。两种方式都用插件 ID 和服务 ID 找到提供方。

| 参数 | 在哪里找 |
| --- | --- |
| `plugin_id` | 提供方 `metadata.yaml` 中的 `author` 和 `name`，转成小写后拼成 `author/name`。 |
| `service_id` | 提供方 `@service_contract(...)` 声明的 ID，例如 `echo-me`。 |

#### 绑定组件依赖

在 `@requires_services([...])` 中声明依赖，再在 `Star.initialize()` 里挂载组件。示例使用 [Echo 类型存根](#类型提示和代码补全)。

```python
from typing import TYPE_CHECKING

from astrbot.api.star import ServiceRequirement, Star, requires_services

if TYPE_CHECKING:
    from echo_contract import EchoService  # pyright: ignore[reportMissingModuleSource]


@requires_services([
    ServiceRequirement("_echo", "team-alpha/image-tools", "echo-me"),
])
class EchoConsumer:
    _echo: "EchoService"
    reply: str | None = None

    async def on_services_ready(self) -> None:
        self.reply = await self._echo.echo("hello")

    async def on_services_lost(self) -> None:
        self.reply = None


class EchoPlugin(Star):
    async def initialize(self) -> None:
        self.consumer = EchoConsumer()
        self.context.service.attach(self.consumer)
```

`attach()` 只登记组件，等 `initialize()` 成功返回后，框架才开始绑定。同一个插件可以挂载多个实例，同一实例重复挂载只登记一次。

- 每项依赖对应一个字段。所有字段注入后，框架调用可选的异步钩子 `on_services_ready()`。
- 任一依赖下线时，框架清除注入字段并调用可选的异步钩子 `on_services_lost()`。服务恢复后，框架注入新句柄并再次调用就绪钩子。
- 消费插件卸载时，框架解除挂载。后台任务可以在就绪钩子里启动，在失效钩子里停止。

#### 按需调用

生图指令等按事件触发的功能，可以在处理函数里通过 `require()` 按需获取句柄。下例中的 `ctx` 是插件的 `self.context`，`cast()` 用于提供方法补全和类型检查。

```python
from typing import TYPE_CHECKING, cast

from astrbot.api.star import Context

if TYPE_CHECKING:
    from echo_contract import EchoService  # pyright: ignore[reportMissingModuleSource]


async def echo_from_provider(ctx: Context, text: str) -> str:
    service = cast(
        "EchoService",
        await ctx.service.require(
            plugin_id="team-alpha/image-tools",
            service_id="echo-me",
        ),
    )
    return await service.echo(text)
```

### 声明提供方插件依赖（可选）

如果消费方必须依赖某个提供方才能工作，可以在消费方的 `metadata.yaml` 中声明 [AstrBot 插件依赖](../plugin-new.md#声明-astrbot-插件依赖)。键使用提供方的插件 ID，值使用加引号的 PEP 440 版本范围。

```yaml
dependencies:
  team-alpha/image-tools: ">=1.2,<2"
```

版本范围由消费方根据实际兼容性选择。例如，如果所需契约从 `1.2` 开始提供，而目前只确认兼容 `1.x`，可以把 `>=1.2,<2` 作为参考。已确认兼容其他主版本时，也可以声明更宽的范围。

声明后，AstrBot 会先检查提供方是否启用并满足版本要求，再加载消费方。可降级的功能可以按需调用服务，并在服务不可用时提供替代行为。

### 处理服务不可用

- `require()` 默认等待最多 5 秒（`timeout` 为仅关键字参数且必须为有限非负数，传负数或 `inf`/`NaN` 抛 `ValueError`）。传入 `timeout=0` 可立即尝试获取句柄。服务不可用时会抛出 `astrbot.api.star.ServiceUnavailableError`。
- `probe(plugin_id, service_id)` 立即返回服务当前是否已注册。探测成功后，提供方仍可能在实际调用前卸载。
- 在以下 4 个插件生命周期回调中，`require()` 不会等待，遇到尚未注册的服务会立即抛出 `ServiceUnavailableError`：`Star.initialize()`、`Star.terminate()`、`@filter.on_plugin_loaded()`、`@filter.on_plugin_unloaded()`。需要等待服务时，请在事件处理函数中获取句柄。
- 提供方卸载或重载时，旧句柄（只暴露契约方法的代理对象）立即失效，即使调用先前缓存的绑定方法也会抛出 `ServiceUnavailableError`。请重新调用 `require()` 获取新句柄。

> [!WARNING]
> **契约与生命周期校验要点**：
> - `@service_contract` 装饰的类必须**直接继承 `typing.Protocol`**（不可继承其他 Protocol），且所有公开成员均须为 `async def`（不得声明公开同步方法、属性或公开类型标注属性，否则抛 `ValueError`）。
> - `context.service.provide()` 与 `context.service.attach()` **只能在 `Star.initialize()` 执行期间同步调用**；在 `__init__()`、事件处理器或 `initialize()` 中启动的 `asyncio.create_task()` 内调用都会抛出 `RuntimeError`。
> - `@requires_services` 中 `ServiceRequirement.plugin_id` 必须全小写、`field` 不能以 `__` 开头；如果组件使用 `__slots__`，须包含所有注入字段名；`on_services_ready()` / `on_services_lost()` 必须是 `async def`。
> - 服务丢失时，框架会对注入字段执行 `delattr(component, field)`（而非赋值为 `None`）；建议在组件类上为注入字段提供类属性默认值（如 `_echo: "EchoService | None" = None`），避免访问 `self._echo` 时抛出 `AttributeError`。

### 类型提示和代码补全

提供方可以通过 `contract/echo-me/__init__.pyi` 附带类型存根。存根保留协议的方法签名和文档字符串。

```python
from typing import Protocol


class EchoService(Protocol):
    """A text round-trip service for checking plugin connectivity."""

    async def echo(self, text: str) -> str:
        """Return the supplied text unchanged."""
        ...
```

消费方可将存根放到类型检查器的搜索路径，例如 Pyright 使用的 `typings/echo_contract/__init__.pyi`。在 `TYPE_CHECKING` 中导入协议，用它标注注入字段或转换 `require()` 返回的句柄。

## 实践

### 实践一：调用插件提供的生图服务

假设已启用的生图插件提供 `text-to-image` 服务，契约中的 `generate(prompt: str) -> str` 接收提示词并返回图片 URL。消费方的 `/draw` 指令把整段提示词传给该服务，再把返回的图片发到当前会话。使用时，将示例中的插件 ID、服务 ID 和方法名替换为提供方契约中实际采用的值。

将提供方的协议存根放到 `typings/image_contract/__init__.pyi`，这里用 `TextToImageService` 表示生图协议。

```python
from typing import TYPE_CHECKING, cast

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import ServiceUnavailableError, Star
from astrbot.core.star.filter.command import GreedyStr

if TYPE_CHECKING:
    from image_contract import TextToImageService  # pyright: ignore[reportMissingModuleSource]


class ImageCommand(Star):
    @filter.command("draw")
    async def draw(self, event: AstrMessageEvent, prompt: GreedyStr):
        try:
            service = cast(
                "TextToImageService",
                await self.context.service.require(
                    plugin_id="team-alpha/image-generator",
                    service_id="text-to-image",
                ),
            )
            image_url = await service.generate(str(prompt))
        except ServiceUnavailableError:
            yield event.plain_result("The image generation service is unavailable.")
            return
        yield event.image_result(image_url)
```

### 实践二：注册 RSS 源适配器 {#注册回调服务}

插件 A 负责汇总订阅内容，插件 B 把 GitHub Releases 的 Atom feed 转成统一的条目。B 通过 A 的 `register()` 登记自己的插件 ID 和服务 ID。刷新时，A 根据这两个 ID 获取 B 的服务句柄，再回调 `fetch_entries()`。

#### 插件 A 提供登记服务

插件 A 在 `metadata.yaml` 中设置 `author: Team-Alpha` 和 `name: rss-hub`。将下列契约写入插件根目录的 `service_protocol.py`。

```python
from typing import Protocol

from astrbot.api.star import service_contract


@service_contract("source-registry")
class FeedRegistry(Protocol):
    """Register feed adapters with the RSS hub."""

    async def register(self, plugin_id: str, service_id: str) -> None:
        """Register a feed adapter. Repeated registrations of the same pair are ignored.

        Args:
            plugin_id: Adapter plugin ID in the form `author/plugin`.
            service_id: Local service ID of the adapter's feed service.
        """
        ...
```

在 `main.py` 中实现并注册登记服务。每次执行刷新指令时，A 按登记的 ID 重新获取句柄，跳过当前不可用的源。

将适配器协议存根放到 A 的 `typings/rss_source_contract/__init__.pyi`。

```python
from typing import TYPE_CHECKING, cast

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import ServiceUnavailableError, Star

from .service_protocol import FeedRegistry

if TYPE_CHECKING:
    from rss_source_contract import FeedSource  # pyright: ignore[reportMissingModuleSource]


class FeedRegistryImpl(FeedRegistry):
    def __init__(self) -> None:
        self.sources: set[tuple[str, str]] = set()

    async def register(self, plugin_id: str, service_id: str) -> None:
        self.sources.add((plugin_id, service_id))


class RSSHub(Star):
    async def initialize(self) -> None:
        self.registry = FeedRegistryImpl()
        self.context.service.provide((FeedRegistry, self.registry))

    @filter.command("list_feed_entries")
    async def list_feed_entries(self, event: AstrMessageEvent):
        lines = []
        for plugin_id, service_id in sorted(self.registry.sources):
            try:
                source = cast(
                    "FeedSource",
                    await self.context.service.require(
                        plugin_id=plugin_id, service_id=service_id, timeout=0
                    ),
                )
                entries = await source.fetch_entries()
            except ServiceUnavailableError:
                continue
            except Exception:
                self.logger.exception("Feed source %s:%s failed", plugin_id, service_id)
                continue
            lines.extend(f"{entry['title']} — {entry['url']}" for entry in entries)
        yield event.plain_result("\n".join(lines) or "No feed entries available.")
```

#### 插件 B 实现并登记 GitHub Releases 源

插件 B 在 `metadata.yaml` 中设置 `author: Team-Beta` 和 `name: github-releases`，并在 `requirements.txt` 中添加 `aiohttp`。将下列契约写入插件根目录的 `service_protocol.py`。每条返回数据使用 `title` 和 `url` 两个字符串字段。

```python
from typing import Protocol

from astrbot.api.star import service_contract


@service_contract("release-feed")
class FeedSource(Protocol):
    """Supply feed entries in the format used by the RSS hub."""

    async def fetch_entries(self) -> list[dict[str, str]]:
        """Fetch the entries available from this source.

        Returns:
            Entries with string `title` and `url` fields, or an empty list.
        """
        ...
```

在 `main.py` 中发布适配器服务，挂载登记组件。将 A 的登记服务协议存根放到 B 的 `typings/rss_registry_contract/__init__.pyi`。

```python
from typing import TYPE_CHECKING
from xml.etree import ElementTree

import aiohttp

from astrbot.api.star import ServiceRequirement, Star, requires_services

from .service_protocol import FeedSource

if TYPE_CHECKING:
    from rss_registry_contract import FeedRegistry  # pyright: ignore[reportMissingModuleSource]

FEED_URL = "https://github.com/AstrBotDevs/AstrBot/releases.atom"
ATOM = {"a": "http://www.w3.org/2005/Atom"}


class GitHubReleaseSource(FeedSource):
    async def fetch_entries(self) -> list[dict[str, str]]:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=10)
        ) as session:
            async with session.get(FEED_URL) as response:
                response.raise_for_status()
                feed = ElementTree.fromstring(await response.read())

        entries = []
        for item in feed.findall("a:entry", ATOM)[:5]:
            title = item.findtext("a:title", default="", namespaces=ATOM)
            link = item.find("a:link[@rel='alternate']", ATOM)
            if title and link is not None and (url := link.get("href")):
                entries.append({"title": title, "url": url})
        return entries


@requires_services([
    ServiceRequirement("_registry", "team-alpha/rss-hub", "source-registry"),
])
class GitHubFeedRegistration:
    _registry: "FeedRegistry"

    async def on_services_ready(self) -> None:
        await self._registry.register(
            plugin_id="team-beta/github-releases", service_id="release-feed"
        )


class GitHubReleases(Star):
    async def initialize(self) -> None:
        self.context.service.provide((FeedSource, GitHubReleaseSource()))
        self.context.service.attach(GitHubFeedRegistration())
```

两个插件加载后，B 在登记服务就绪时自动登记。执行 `/list_feed_entries` 查看条目。A 重载时，B 绑定新的登记服务并重新登记。B 使用相同 ID 重载时，A 在下次刷新时获取新的句柄。

其他 RSS、Atom 或平台 API 适配器也可以实现同一个 `FeedSource` 协议，再用各自的插件 ID 和服务 ID 接入。
