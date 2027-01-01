# Inter-plugin service calls <Badge type="warning" text="beta" />

<!--@include: ../../_shared/plugin-services.md#intro-->

Define the provider in `astrbot_plugin_catalog/metadata.yaml`.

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

Define the consumer in `astrbot_plugin_shop/metadata.yaml`.

```yaml
name: astrbot_plugin_shop
desc: Query product prices
author: acme
version: 1.0.0
```

In `astrbot_plugin_shop/main.py`, acquire a handle using the plugin ID and service ID. `timeout=2` limits the wait for service availability to two seconds.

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

In lifecycle callbacks, an unavailable service causes `require()` to raise `ServiceUnavailableError` immediately. To check availability, use the synchronous method `self.context.service.probe("acme/astrbot_plugin_catalog", "lookup")`.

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

`attach()` records the component. Binding starts after `initialize()` returns successfully. A plugin can attach several instances. Attaching the same instance twice records it once.

<!--@include: ../../_shared/plugin-services.md#types-->

#### Call a service on demand

For event-driven calls such as an image generation command, acquire the handle on demand with `require()`. Use your plugin's `self.context` as `ctx`. The cast gives the editor a contract for completion and type checking.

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

## Practice

### Practice 1: Call a text-to-image service

Suppose an enabled image generation plugin exposes a `text-to-image` service. Its `generate(prompt: str) -> str` method takes a prompt and returns an image URL. The consumer's `/draw` command passes the full prompt to the service and sends the resulting image to the current conversation. Use the plugin ID, service ID, and method name from your provider's contract.

Place the provider's protocol stub at `typings/image_contract/__init__.pyi`. This example uses `TextToImageService` as the name of the image service protocol.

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

### Practice 2: Register an RSS feed adapter {#register-callback-services}

Plugin A aggregates feed entries. Plugin B adapts the GitHub Releases Atom feed to a common entry format. B calls A's `register()` method with its plugin ID and service ID. When refreshing the feed, A uses those IDs to get B's service handle and call `fetch_entries()`.

#### Plugin A provides a registration service

Set `author: Team-Alpha` and `name: rss-hub` in plugin A's `metadata.yaml`. Save the contract in `service_protocol.py` in the plugin root.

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

Implement and register the service in `main.py`. On each refresh, A reacquires each registered service handle and skips unavailable sources.

Place the adapter protocol stub at `typings/rss_source_contract/__init__.pyi` in A.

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

#### Plugin B implements and registers a GitHub Releases feed

Set `author: Team-Beta` and `name: github-releases` in plugin B's `metadata.yaml`, and add `aiohttp` to `requirements.txt`. Save the contract in `service_protocol.py` in the plugin root. Each returned entry has two string fields, `title` and `url`.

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

In `main.py`, publish the adapter service and attach its registration component. Place A's registry protocol stub at `typings/rss_registry_contract/__init__.pyi` in B.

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

Once both plugins load, B automatically registers when the registry is ready. Run `/list_feed_entries` to view the feed. When A reloads, B binds to the new registry and registers again. When B reloads with the same IDs, A gets a fresh handle on the next refresh.

Other RSS, Atom, or platform API adapters can implement the same `FeedSource` protocol and register with their own plugin ID and service ID.
