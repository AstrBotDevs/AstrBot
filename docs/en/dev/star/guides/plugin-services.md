# Inter-plugin service calls

Call async methods provided by another plugin in the same AstrBot instance through `ctx.service`. This guide uses an `echo-me` service that returns its input text.

## Provide a service

### Define the contract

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

Keep published service contracts stable. Within a plugin major version, preserve existing service IDs and keep existing calls compatible. For breaking changes such as removing a method, adding a required parameter, or changing a return structure in an incompatible way, **increment the provider plugin’s major version** and include migration instructions in the release notes.

### Register the implementation

Define a standalone `EchoServiceImpl` class that inherits from `EchoService`. Pass the protocol class and an implementation instance as a tuple to `provide()` in the plugin's `initialize()` method. The registry reads the ID from the protocol and publishes the service after `initialize()` returns successfully.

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

The example provider uses `author: Team-Alpha` and `name: image-tools` in `metadata.yaml`.

Pass multiple tuples to register multiple services in one call. The registry validates the entire batch before staging it. For an existing list of tuples, use `provide(*registrations)`.

## Call a service

### Choose how to call a service

Install and enable the provider. Use `attach()` for a component with a long-lived dependency and `require()` for an on-demand call. Both use a plugin ID and a service ID to find the provider.

| Argument | Where to find it |
| --- | --- |
| `plugin_id` | Lowercase `author` and `name` from the provider's `metadata.yaml`, then join them as `author/name`. |
| `service_id` | The ID in the provider's `@service_contract(...)` declaration, such as `echo-me`. |

#### Bind a component

Declare the dependency with `@requires_services([...])`, then attach the component in `Star.initialize()`. This example uses the [Echo type stub](#type-hints-and-code-completion).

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

`attach()` records the component. Binding starts after `initialize()` returns successfully. A plugin can attach several instances. Attaching the same instance twice records it once.

- Each dependency uses one field. After injecting all fields, AstrBot calls the optional async hook `on_services_ready()`.
- When any dependency becomes unavailable, AstrBot clears the fields and calls the optional async hook `on_services_lost()`. When services return, AstrBot injects fresh handles and calls the ready hook again.
- Unloading the consumer plugin detaches its components. Use the ready hook to start background work and the lost hook to stop it.

#### Call a service on demand

For event-driven calls such as an image generation command, acquire the handle on demand with `require()`. Use your plugin's `self.context` as `ctx`. The cast gives the editor a contract for completion and type checking.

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

### Declare a provider plugin dependency (optional)

If the consumer needs a provider to function, declare an [AstrBot plugin dependency](../plugin-new.md#declare-astrbot-plugin-dependencies) in the consumer’s `metadata.yaml`. Use the provider’s plugin ID as the key and a quoted PEP 440 version range as the value.

```yaml
dependencies:
  team-alpha/image-tools: ">=1.2,<2"
```

The version range depends on the consumer’s actual compatibility. For example, `>=1.2,<2` is a suggested starting point if the required contract first appeared in `1.2` and you have verified compatibility only with `1.x`. You can declare a wider range if you have verified compatibility with other major versions.

With this declaration, AstrBot checks that the provider is enabled and satisfies the version range before loading the consumer. Features that can operate with reduced functionality can look up the service on demand and handle its absence.

### Handle unavailable services

- `require()` waits up to five seconds by default (`timeout` is keyword-only and must be a finite non-negative number—negative, `inf`, or `NaN` raises `ValueError`). Pass `timeout=0` to try immediately. An unavailable service raises `astrbot.api.star.ServiceUnavailableError`.
- `probe(plugin_id, service_id)` returns immediately and reports whether the service is currently registered. The provider can still unload before the call.
- Inside four lifecycle callbacks—`Star.initialize()`, `Star.terminate()`, `@filter.on_plugin_loaded()`, and `@filter.on_plugin_unloaded()`—`require()` refuses to wait and immediately raises `ServiceUnavailableError` if the service is not yet registered. Acquire the handle in an event handler if you need to wait.
- Unloading or reloading the provider invalidates existing handles (proxies exposing only contract methods); calling even a previously bound method raises `ServiceUnavailableError`. Call `require()` again to get a fresh handle.

> [!WARNING]
> **Contract & Lifecycle Validation Rules**:
> - A `@service_contract` class must inherit **directly from `typing.Protocol`** (not from another Protocol) and declare **only public `async def` methods**—any public sync method, property, or public attribute annotation raises `ValueError`.
> - `context.service.provide()` and `context.service.attach()` may **only be called directly inside `Star.initialize()`**; calling them in `__init__()`, event handlers, or an `asyncio.create_task()` spawned from `initialize()` raises `RuntimeError`.
> - In `@requires_services`, `ServiceRequirement.plugin_id` must be strictly lowercase and `field` cannot start with `__`. If the component uses `__slots__`, include every declared `field` name. Both `on_services_ready()` and `on_services_lost()` must be `async def`.
> - When a service is lost, AstrBot runs `delattr(component, field)` rather than setting it to `None`. Define a class default (such as `_echo: "EchoService | None" = None`) so truthiness checks on `self._echo` do not raise `AttributeError`.

### Type hints and code completion

The provider can include a type stub at `contract/echo-me/__init__.pyi` with the protocol's method signatures and docstrings.

```python
from typing import Protocol


class EchoService(Protocol):
    """A text round-trip service for checking plugin connectivity."""

    async def echo(self, text: str) -> str:
        """Return the supplied text unchanged."""
        ...
```

The consumer can place the stub on its type checker's search path, such as `typings/echo_contract/__init__.pyi` for Pyright. Import the protocol under `TYPE_CHECKING` to annotate an injected field or cast the result of `require()`.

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
