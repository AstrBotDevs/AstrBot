# 插件间服务调用 <Badge type="warning" text="beta" />

通过 `ctx.service` 调用同一个 AstrBot 实例中其他插件提供的异步方法。以下示例使用一个原样返回文本的 `echo-me` 服务。

## 调用已有服务

安装并启用服务提供方后，在插件的异步事件处理函数中获取服务句柄，再调用它的方法。下例中的 `ctx` 是插件的 `self.context`。

```python
echo = await ctx.service.require(
    plugin_id="team-alpha/image-tools",
    service_id="echo-me",
)
result = await echo.echo("hello")  # "hello"
```

| 参数 | 在哪里找 |
| --- | --- |
| `plugin_id` | 提供方 `metadata.yaml` 中的 `author` 和 `name`，转成小写后拼成 `author/name`。 |
| `service_id` | 提供方 `@service_contract(...)` 声明的 ID，例如 `echo-me`。 |

## 提供服务

### 1. 定义契约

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

### 2. 注册实现

编写独立的 `EchoServiceImpl` 类继承 `EchoService`。在插件的 `initialize()` 中把协议类和实现实例传给 `provide()`，注册表会从协议中读取服务 ID。服务会在 `initialize()` 成功返回后发布。

```python
from astrbot.api.star import Star

from .service_protocol import EchoService


class EchoServiceImpl(EchoService):
    async def echo(self, text: str) -> str:
        return text


class EchoProvider(Star):
    async def initialize(self) -> None:
        self.context.service.provide(EchoService, EchoServiceImpl())
```

要使用上面的调用示例，在提供方的 `metadata.yaml` 中将 `author` 设为 `Team-Alpha`，将 `name` 设为 `image-tools`。加载插件后，使用 `team-alpha/image-tools` 和 `echo-me` 获取服务。

运行时以注册表为准，用 `probe()` 检查服务是否已发布，或用 `require()` 获取服务句柄。

## 处理服务不可用

- `require()` 默认等待最多 5 秒。传入 `timeout=0` 可立即尝试获取句柄。服务不可用时会抛出 `astrbot.api.star.ServiceUnavailableError`。
- `probe(plugin_id, service_id)` 立即返回服务当前是否已注册。探测成功后，提供方仍可能在实际调用前卸载。
- 在插件生命周期回调中，`require()` 遇到尚未注册的服务会立即抛出 `ServiceUnavailableError`。需要等待服务时，在事件处理函数中获取句柄。
- 提供方卸载或重载时，旧句柄失效。重新调用 `require()` 获取新的句柄。

## 添加类型提示

提供方可以通过 `contract/echo-me/__init__.pyi` 附带类型存根。存根保留协议的方法签名和文档字符串。

```python
from typing import Protocol


class EchoService(Protocol):
    """A text round-trip service for checking plugin connectivity."""

    async def echo(self, text: str) -> str:
        """Return the supplied text unchanged."""
        ...
```

消费方可将存根放到类型检查器的搜索路径，例如 Pyright 使用的 `typings/echo_contract/__init__.pyi`。在 `TYPE_CHECKING` 中导入类型，再用 `cast()` 标注服务句柄。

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


## 实践

### 实践一：调用插件提供的生图服务

假设已启用的生图插件提供 `text-to-image` 服务，契约中的 `generate(prompt: str) -> str` 接收提示词并返回图片 URL。消费方的 `/draw` 指令把整段提示词传给该服务，再把返回的图片发到当前会话。使用时，将示例中的插件 ID、服务 ID 和方法名替换为提供方契约中实际采用的值。

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import ServiceUnavailableError, Star
from astrbot.core.star.filter.command import GreedyStr


class ImageCommand(Star):
    @filter.command("draw")
    async def draw(self, event: AstrMessageEvent, prompt: GreedyStr):
        try:
            service = await self.context.service.require(
                plugin_id="team-alpha/image-generator",
                service_id="text-to-image",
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

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import ServiceUnavailableError, Star

from .service_protocol import FeedRegistry


class FeedRegistryImpl(FeedRegistry):
    def __init__(self) -> None:
        self.sources: set[tuple[str, str]] = set()

    async def register(self, plugin_id: str, service_id: str) -> None:
        self.sources.add((plugin_id, service_id))


class RSSHub(Star):
    async def initialize(self) -> None:
        self.registry = FeedRegistryImpl()
        self.context.service.provide(FeedRegistry, self.registry)

    @filter.command("list_feed_entries")
    async def list_feed_entries(self, event: AstrMessageEvent):
        lines = []
        for plugin_id, service_id in sorted(self.registry.sources):
            try:
                source = await self.context.service.require(
                    plugin_id=plugin_id, service_id=service_id, timeout=0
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

在 `main.py` 中发布适配器服务，再通过 A 的登记服务注册它。

```python
from xml.etree import ElementTree

import aiohttp

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Star

from .service_protocol import FeedSource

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


class GitHubReleases(Star):
    async def initialize(self) -> None:
        self.context.service.provide(FeedSource, GitHubReleaseSource())

    @filter.command("register_github_feed")
    async def register_github_feed(self, event: AstrMessageEvent):
        registry = await self.context.service.require(
            plugin_id="team-alpha/rss-hub", service_id="source-registry"
        )
        await registry.register(
            plugin_id="team-beta/github-releases", service_id="release-feed"
        )
        yield event.plain_result("GitHub Releases feed registered.")
```

两个插件加载后，先执行 `/register_github_feed`，再执行 `/list_feed_entries`。重复登记同一对 ID 只保留一条记录。A 重载后需要重新登记，B 使用相同 ID 重载后，下一次刷新会获取新的句柄。

其他 RSS、Atom 或平台 API 适配器也可以实现同一个 `FeedSource` 协议，再用各自的插件 ID 和服务 ID 接入。
