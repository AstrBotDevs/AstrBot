# 插件间服务调用 <Badge type="warning" text="beta" />

<!--@include: ../../_shared/plugin-services.md#intro-->

在 `astrbot_plugin_catalog/metadata.yaml` 中申请 `service.provide`。宿主使用小写的 `author/name` 标识提供方，本例是 `acme/astrbot_plugin_catalog`。

```yaml
schema_version: 2
name: astrbot_plugin_catalog
desc: Provide a product lookup service
author: acme
version: 1.0.0
runtime:
  api: sdk
  entrypoint: main:Main
capabilities:
  required:
    - id: service.provide
```

<!--@include: ../../_shared/plugin-services.md#contract-->

```python
from typing import Protocol

from astrbot_plugin import Star, lifecycle, service_contract


@service_contract("lookup")
class Lookup(Protocol):
    """Look up prices in the catalog."""

    async def price(self, item: str) -> int | None:
        """Return the unit price for an item, or None for an unknown item."""
        ...


class Main(Star):
    @lifecycle.startup
    async def start(self):
        self.context.service.provide((Lookup, self))

    async def price(self, item: str) -> int | None:
        return {"tea": 3, "coffee": 4}.get(item)
```

<!--@include: ../../_shared/plugin-services.md#consume-->

在 `astrbot_plugin_shop/metadata.yaml` 中申请 `service.call`。

```yaml
schema_version: 2
name: astrbot_plugin_shop
desc: Query product prices
author: acme
version: 1.0.0
runtime:
  api: sdk
  entrypoint: main:Main
capabilities:
  required:
    - id: service.call
```

在 `astrbot_plugin_shop/main.py` 中，按插件 ID 和服务 ID 获取句柄。`timeout=2` 限制等待服务可用的秒数。

```python
from astrbot_plugin import MessageEvent, ServiceUnavailableError, Star, on


class Main(Star):
    @on.command("price")
    async def price(self, event: MessageEvent, item: str):
        try:
            catalog = await self.context.service.require(
                "acme/astrbot_plugin_catalog", "lookup", timeout=2
            )
            value = await catalog.price(item)
        except ServiceUnavailableError:
            return event.plain_result("Catalog unavailable.")
        return event.plain_result("Unknown item." if value is None else str(value))
```

<!--@include: ../../_shared/plugin-services.md#test-->

SDK 中检查状态是异步调用，使用 `await self.context.service.probe("acme/astrbot_plugin_catalog", "lookup")`。

<!--@include: ../../_shared/plugin-services.md#dependencies-->

```python
from typing import TYPE_CHECKING

from astrbot_plugin import ServiceRequirement, Star, lifecycle, on, requires_services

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
    @lifecycle.startup
    async def start(self) -> None:
        self.cache = PriceCache()
        self.context.service.attach(self.cache)

    @on.command("teaprice")
    async def tea_price(self) -> str:
        value = self.cache.tea
        return "Catalog unavailable." if value is None else str(value)
```

在 `@lifecycle.startup` 中用 `attach()` 挂载组件，保留消费方的 `service.call` 权限。

验证自动绑定时，先去掉前面可选的 `dependencies` 声明，确保目录插件停用时，商店插件仍能运行。重载两个插件后发送 `/teaprice`，应收到 `3`。停用目录插件，再次发送会收到 `Catalog unavailable.`。重新启用目录插件，等服务就绪后再试，就会恢复为 `3`。整个过程无需重载商店插件。

<!--@include: ../../_shared/plugin-services.md#types-->

跨进程调用时请选择 SDK 支持的参数和返回值，例如字符串、数字或消息链。
