# Inter-plugin service calls

Call async methods provided by another plugin in the same AstrBot instance through `ctx.service`. This guide uses an `echo-me` service that returns its input text.

## Call an existing service

Install and enable the provider. In an async event handler, acquire a service handle and call one of its methods. Use your plugin's `self.context` as `ctx`.

```python
echo = await ctx.service.require(
    plugin_id="team-alpha/image-tools",
    service_id="echo-me",
)
result = await echo.echo("hello")  # "hello"
```

| Argument | Where to find it |
| --- | --- |
| `plugin_id` | Lowercase `author` and `name` from the provider's `metadata.yaml`, then join them as `author/name`. |
| `service_id` | The ID in the provider's `@service_contract(...)` declaration, such as `echo-me`. |

## Provide a service

### 1. Define the contract

Define the service contract in `service_protocol.py` in the plugin root. Declare its ID with `@service_contract(...)` and define at least one public async method on the `Protocol`.

**Write docstrings for the protocol class and all public contract methods.** Describe the service on the class and explain each method’s behavior, parameters, and return value. Document exceptions and side effects callers should account for. Keep these docstrings in any type stub you publish.

**Contract method arguments and return values must be serializable.** Prefer JSON-compatible data such as strings, numbers, booleans, `None`, lists, and dicts with string keys. Convert complex objects to plain data first. Register callbacks by plugin ID and service ID. Functions, bound methods, and service handles cannot be passed as contract data.

A `service_id` begins with a lowercase ASCII letter and can contain lowercase letters and digits. A single hyphen can separate parts of the ID. `echo-me` and `echo-2` are valid. Passing an ID such as `echo_me` or `EchoMe` to `@service_contract` raises `ValueError`.

This contract exposes the `echo()` method.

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

### 2. Register the implementation

Define a standalone `EchoServiceImpl` class that inherits from `EchoService`. Pass the protocol class and an implementation instance to `provide()` in the plugin's `initialize()` method. The registry reads the ID from the protocol and publishes the service after `initialize()` returns successfully.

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

To use the call shown above, set `author` to `Team-Alpha` and `name` to `image-tools` in the provider's `metadata.yaml`. Load the plugin, then acquire the service using `team-alpha/image-tools` and `echo-me`.

At runtime, use `probe()` to check whether a service has been published to the registry or `require()` to acquire a handle.

## Handle unavailable services

- `require()` waits up to five seconds by default. Pass `timeout=0` to try immediately. An unavailable service raises `astrbot.api.star.ServiceUnavailableError`.
- `probe(plugin_id, service_id)` returns immediately and reports whether the service is currently registered. The provider can still unload before the call.
- In plugin lifecycle callbacks, `require()` immediately raises `ServiceUnavailableError` if the service is unavailable. Acquire the handle in an event handler if you need to wait for the service.
- Unloading or reloading the provider invalidates existing handles. Call `require()` again to get a new handle.

## Add type hints

The provider can include a type stub at `contract/echo-me/__init__.pyi` with the protocol's method signatures and docstrings.

```python
from typing import Protocol


class EchoService(Protocol):
    """A text round-trip service for checking plugin connectivity."""

    async def echo(self, text: str) -> str:
        """Return the supplied text unchanged."""
        ...
```

The consumer can place the stub on its type checker's search path, such as `typings/echo_contract/__init__.pyi` for Pyright. Import the type under `TYPE_CHECKING` and cast the service handle.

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


## Practice

### Practice 1: Call a text-to-image service

Suppose an enabled image generation plugin exposes a `text-to-image` service. Its `generate(prompt: str) -> str` method takes a prompt and returns an image URL. The consumer's `/draw` command passes the full prompt to the service and sends the resulting image to the current conversation. Use the plugin ID, service ID, and method name from your provider's contract.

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

In `main.py`, publish the adapter service and register it through A's registration service.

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

After both plugins load, run `/register_github_feed` followed by `/list_feed_entries`. Registering the same ID pair twice leaves one entry. Register again after reloading A. When B reloads with the same IDs, A gets a fresh handle on the next refresh.

Other RSS, Atom, or platform API adapters can implement the same `FeedSource` protocol and register with their own plugin ID and service ID.
