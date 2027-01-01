<!-- #region intro -->
Plugins in the same AstrBot instance can use `self.context.service` to call one another’s async methods. Create two plugins, each with its own `metadata.yaml` and `main.py`. The catalog provides a lookup service, and the shop uses it to answer `/price tea`.

## Provide a service {#provide-a-service}
<!-- #endregion intro -->

<!-- #region contract -->
### Define the contract {#contract}

In `astrbot_plugin_catalog/main.py`, declare the service ID with `@service_contract("lookup")`. The contract inherits directly from `Protocol` and declares at least one public async method.

**Write docstrings for the protocol class and all public contract methods.** Describe the service on the class and explain each method’s behavior, parameters, and return value. Document exceptions and side effects callers should account for. Keep these docstrings in any type stub you publish.

**Contract method arguments and return values must be serializable.** Prefer JSON-compatible data such as strings, numbers, booleans, `None`, lists, and dicts with string keys. Convert complex objects to plain data first. Register callbacks by plugin ID and service ID. Functions, bound methods, and service handles cannot be passed as contract data.

A `service_id` begins with a lowercase ASCII letter and can contain lowercase letters and digits. A single hyphen can separate parts of the ID. `echo-me` and `echo-2` are valid. Passing an ID such as `echo_me` or `EchoMe` to `@service_contract` raises `ValueError`.

Call `provide()` during startup with a pair containing the protocol class and its implementation. Here the plugin itself implements `price()`. You can also implement the protocol in a separate class and pass an instance of that class.
<!-- #endregion contract -->

<!-- #region consume -->
Pass multiple tuples to register multiple services in one call. The registry validates the entire batch before staging it. For an existing list of tuples, use `provide(*registrations)`.

## Call a service {#call-a-service}

Install and enable the provider. Use `attach()` for a component with a long-lived dependency and `require()` for an on-demand call. Both use a plugin ID and a service ID to find the provider.

| Argument | Where to find it |
| --- | --- |
| `plugin_id` | Lowercase `author` and `name` from the provider's `metadata.yaml`, then join them as `author/name`. |
| `service_id` | The ID in the provider's `@service_contract(...)` declaration, such as `lookup`. |
<!-- #endregion consume -->

<!-- #region test -->
Load both plugins and send `/price tea` to get `3`. Send `/price water` to get `Unknown item.`. Disable the provider and try again to see `Catalog unavailable.`.

## Handle restarts and dependencies {#service-availability}

`require()` waits up to five seconds by default. Pass `timeout=0` for an immediate check. During startup, the registry never waits for a service. Restarting the provider invalidates old handles, so the command requests a fresh one each time and catches `ServiceUnavailableError` during both acquisition and invocation. `probe()` reports availability only at the time of the check.
<!-- #endregion test -->

<!-- #region dependencies -->
### Declare a provider plugin dependency (optional) {#dependencies}

If the shop cannot work without the catalog, add this declaration at the top level of the shop’s [`metadata.yaml`](./plugin-metadata.md#dependencies). Use the provider’s plugin ID and a quoted PEP 440 version range.

```yaml
dependencies:
  acme/astrbot_plugin_catalog: ">=1,<2"
```

The version range depends on the consumer’s actual compatibility. For example, `>=1,<2` is a suggested starting point if the required contract first appeared in `1.0` and you have verified compatibility only with `1.x`. You can declare a wider range if you have verified compatibility with other major versions.

With this declaration, AstrBot checks that the provider is enabled and satisfies the version range before loading the consumer. Features that can operate with reduced functionality can look up the service on demand and handle its absence.

### Bind a component {#attach}

For automatic rebinding, replace the shop plugin’s `main.py` with the following component example. It looks up the price of tea when the catalog comes online and clears the cached price when the service goes offline.
<!-- #endregion dependencies -->

<!-- #region types -->
- Each dependency uses one field. After injecting all fields, AstrBot calls the optional async hook `on_services_ready()`.
- When any dependency becomes unavailable, AstrBot clears the fields and calls the optional async hook `on_services_lost()`. When services return, AstrBot injects fresh handles and calls the ready hook again.
- Unloading the consumer plugin detaches its components. Use the ready hook to start background work and the lost hook to stop it.

### Type hints and code completion {#type-hints}

The provider can ship a stub in `contract/lookup/__init__.pyi`. Put a copy on the consumer’s type checker search path, such as `typings/catalog_contract/__init__.pyi` for Pyright.

```python
from typing import Protocol


class Lookup(Protocol):
    """Look up prices in the catalog."""

    async def price(self, item: str) -> int | None:
        """Return the unit price for an item, or None for an unknown item."""
        ...
```

Import the protocol inside `TYPE_CHECKING`. Annotate the injected field with it or use `cast()` to type the handle returned by `require()`.

Keep published service contracts stable. Within a plugin major version, preserve existing service IDs and keep existing calls compatible. For breaking changes such as removing a method, adding a required parameter, or changing a return structure in an incompatible way, **increment the provider plugin’s major version** and include migration instructions in the release notes.
<!-- #endregion types -->
