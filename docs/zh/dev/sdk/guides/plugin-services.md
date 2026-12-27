# 插件间服务调用

把价格查询放在一个插件里，另一个插件就可以在 `/price tea` 命令中调用它。下面创建两个独立的插件，各自有一份 `metadata.yaml` 和一个 `main.py`。

## 发布服务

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

在 `astrbot_plugin_catalog/main.py` 中用 `@service_contract("lookup")` 指定服务 ID，并在启动时发布协议与实现。协议中声明的每个方法都需要有对应的异步实现。

```python
from typing import Protocol

from astrbot_plugin import Star, lifecycle, service_contract


@service_contract("lookup")
class Lookup(Protocol):
    async def price(self, item: str) -> int | None: ...


class Main(Star):
    @lifecycle.startup
    async def start(self):
        self.context.service.provide((Lookup, self))

    async def price(self, item: str) -> int | None:
        return {"tea": 3, "coffee": 4}.get(item)
```

## 从另一个插件查询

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

加载两个插件并授权后，发送 `/price tea` 应收到 `3`。停用提供方后再试，调用方会返回 `Catalog unavailable.`。

## 处理服务重启和依赖

提供方重启后，旧句柄会失效。示例每次处理命令时都重新获取句柄，并且同时捕获获取和调用期间的 `ServiceUnavailableError`。如果只想检查服务是否可用，可以调用 `await self.context.service.probe("acme/astrbot_plugin_catalog", "lookup")`，结果只代表检查当时的状态。

如果没有提供方时调用方也不应启动，才需要把以下硬依赖加到调用方的 `metadata.yaml` 顶层。启动阶段的 `require` 不会等待服务上线。

```yaml
dependencies:
  acme/astrbot_plugin_catalog: ">=1,<2"
```

跨进程调用时请选择 SDK 支持的参数和返回值，例如字符串、数字或消息链。需要在服务恢复后自动重新绑定时，参阅[服务订阅示例](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/service/)。
