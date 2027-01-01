# 插件间服务调用 <Badge type="warning" text="beta" />

<!--@include: ../../_shared/plugin-services.md#intro-->

在 `astrbot_plugin_catalog/metadata.yaml` 中填写提供方信息。

```yaml
name: astrbot_plugin_catalog
desc: Provide a product lookup service
author: acme
version: 1.0.0
```

<!--@include: ../../_shared/plugin-services.md#contract-->

```python
from typing import Protocol

from astrbot.api.star import Star, service_contract


@service_contract("lookup")
class Lookup(Protocol):
    """Look up prices in the catalog."""

    async def price(self, item: str) -> int | None:
        """Return the unit price for an item, or None for an unknown item."""
        ...


class Main(Star):
    async def initialize(self):
        self.context.service.provide((Lookup, self))

    async def price(self, item: str) -> int | None:
        return {"tea": 3, "coffee": 4}.get(item)
```

<!--@include: ../../_shared/plugin-services.md#consume-->

在 `astrbot_plugin_shop/metadata.yaml` 中填写消费方信息。

```yaml
name: astrbot_plugin_shop
desc: Query product prices
author: acme
version: 1.0.0
```

在 `astrbot_plugin_shop/main.py` 中，按插件 ID 和服务 ID 获取句柄。`timeout=2` 限制等待服务可用的秒数。

```python
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import ServiceUnavailableError, Star


class Main(Star):
    @filter.command("price")
    async def price(self, event: AstrMessageEvent, item: str):
        try:
            catalog = await self.context.service.require(
                "acme/astrbot_plugin_catalog", "lookup", timeout=2
            )
            value = await catalog.price(item)
        except ServiceUnavailableError:
            yield event.plain_result("Catalog unavailable.")
            return
        yield event.plain_result("Unknown item." if value is None else str(value))
```

<!--@include: ../../_shared/plugin-services.md#test-->

在生命周期回调中，服务不可用时 `require()` 会立即抛出 `ServiceUnavailableError`。只需检查状态时，使用同步调用 `self.context.service.probe("acme/astrbot_plugin_catalog", "lookup")`。

<!--@include: ../../_shared/plugin-services.md#dependencies-->

```python
from typing import TYPE_CHECKING

from astrbot.api.star import ServiceRequirement, Star, requires_services

if TYPE_CHECKING:
    from catalog_contract import Lookup  # pyright: ignore[reportMissingModuleSource]


@requires_services([
    ServiceRequirement("_catalog", "acme/astrbot_plugin_catalog", "lookup"),
])
class PriceCache:
    _catalog: "Lookup"
    tea: int | None = None

    async def on_services_ready(self) -> None:
        self.tea = await self._catalog.price("tea")

    async def on_services_lost(self) -> None:
        self.tea = None


class Main(Star):
    async def initialize(self) -> None:
        self.cache = PriceCache()
        self.context.service.attach(self.cache)
```

`attach()` 只登记组件，等 `initialize()` 成功返回后，框架才开始绑定。同一个插件可以挂载多个实例，同一实例重复挂载只登记一次。

<!--@include: ../../_shared/plugin-services.md#types-->

#### 按需调用

生图指令等按事件触发的功能，可以在处理函数里通过 `require()` 按需获取句柄。下例中的 `ctx` 是插件的 `self.context`，`cast()` 用于提供方法补全和类型检查。

```python
from typing import TYPE_CHECKING, cast

from astrbot.api.star import Context

if TYPE_CHECKING:
    from catalog_contract import Lookup  # pyright: ignore[reportMissingModuleSource]


async def price_from_provider(ctx: Context, item: str) -> int | None:
    service = cast(
        "Lookup",
        await ctx.service.require(
            plugin_id="acme/astrbot_plugin_catalog",
            service_id="lookup",
        ),
    )
    return await service.price(item)
```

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
