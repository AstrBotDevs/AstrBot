# Inter-plugin service calls <Badge type="warning" text="beta" />

<!--@include: ../../_shared/plugin-services.md#intro-->

Request `service.provide` in `astrbot_plugin_catalog/metadata.yaml`. The host identifies the provider by its lowercase `author/name`, here `acme/astrbot_plugin_catalog`.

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

Request `service.call` in `astrbot_plugin_shop/metadata.yaml`.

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

In `astrbot_plugin_shop/main.py`, acquire a handle using the plugin ID and service ID. `timeout=2` limits the wait for service availability to two seconds.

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

The SDK checks availability asynchronously with `await self.context.service.probe("acme/astrbot_plugin_catalog", "lookup")`.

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

Call `attach()` inside `@lifecycle.startup` and keep the consumer’s `service.call` capability.

To test automatic rebinding, omit the optional `dependencies` entry so the shop can keep running while the catalog is disabled. Reload both plugins and send `/teaprice` to get `3`. Disable the catalog and try again to see `Catalog unavailable.`. Once the catalog is back online and ready, the same command returns `3` without reloading the shop.

<!--@include: ../../_shared/plugin-services.md#types-->

Use SDK-supported values such as strings, numbers, or message chains for arguments and results that cross process boundaries.
