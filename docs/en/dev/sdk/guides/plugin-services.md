# Inter-plugin service calls

Put a price lookup in one plugin and call it from another plugin's `/price tea` command. Create two separate plugins, each with its own `metadata.yaml` and `main.py`.

## Publish a service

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

In `astrbot_plugin_catalog/main.py`, set the service ID with `@service_contract("lookup")` and publish the contract and implementation at startup. Each method in the protocol needs a matching async implementation.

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

## Query from a second plugin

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

Load both plugins and grant the permissions. Sending `/price tea` should return `3`. Disable the provider and try again to see `Catalog unavailable.`.

## Handle restarts and dependencies

When the provider restarts, existing handles expire. The example acquires a fresh handle for each command and catches `ServiceUnavailableError` during both acquisition and invocation. To check current availability, use `await self.context.service.probe("acme/astrbot_plugin_catalog", "lookup")`. Availability can change before your next call.

If the consumer must not start without the provider, add this required dependency at the top level of the consumer's `metadata.yaml`. During startup, `require` does not wait for a service to appear.

```yaml
dependencies:
  acme/astrbot_plugin_catalog: ">=1,<2"
```

Use SDK-supported values such as strings, numbers or message chains for arguments and return values that cross process boundaries. For automatic rebinding, see the [service subscription example](https://astrbotdevs.github.io/astrbot-plugin-sdk/ref/service/).
