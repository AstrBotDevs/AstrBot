# Plugin service example

The provider publishes an async `echo()` method. The consumer calls it when a chat user sends `/service_echo hello world`, which replies `hello world (11)`.

## Try the example

From the AstrBot checkout, run these commands with the checkout's Python environment active. For installation, use the root of an initialized AstrBot instance and adjust the paths to the example projects if needed.

```sh
cd examples/plugin_service/service_demo_consumer
astrbot plug get ../service_demo_provider
pyright main.py
cd ../../..
astrbot plug install -e examples/plugin_service/service_demo_provider
astrbot plug install -e examples/plugin_service/service_demo_consumer
```

Start AstrBot, then send `/service_echo hello world`. Reload the provider from the plugin manager and send the command again. Open `service_demo_consumer` as the VS Code workspace and select the Python environment with AstrBot installed. Typing after `service.` in `main.py` offers `echo()`, and the return type exposes `text` and `length`. The consumer's Pyright directive suppresses the missing runtime module warning for the stub-only package.

For a published plugin, `astrbot plug get` accepts a public GitHub repository URL or a WebUI marketplace details or installation link. `--ref` selects a GitHub tag, branch, or commit, and `--service` selects one declared service. The command writes the current project's `typings/plugin/` stubs. Install and enable the provider separately in AstrBot. The consumer's `metadata.yaml` declares `astrbot/service_demo_provider: ">=1,<2"` under `dependencies`, so AstrBot loads the provider first and checks its installed version before starting the consumer. [WebUI marketplace link format](../../docs/en/dev/plugin-market/2026-11-25.md#121-webui-installation-links)

## Publish a service

List the service names in `metadata.yaml` under `services`. Add `contract/<service-name>/__init__.pyi` with a single class inheriting `typing.Protocol` and at least one public `async def`. Use self-contained stubs with JSON-compatible parameters and return values, such as the `TypedDict` in the example. The service ID is the provider's lowercase `author/name` followed by `:` and the lowercase kebab-case service name. Reserve `/` and `:` as separators.

Call `self.context.service.provide("echo", implementation)` during `initialize()`. AstrBot resolves the name to `astrbot/service_demo_provider:echo` using the current plugin's identity. `provide()` also accepts the provider's full service ID. AstrBot publishes the service when `initialize()` succeeds and exposes the async methods declared in the stub. Publish a new plugin major version for breaking service changes. Consumers should fetch stubs from the provider release they develop against.

Use the full service ID with `require()` and `probe()`. Call `await self.context.service.require(service_id, timeout=5)` from a command or tool to acquire a handle. The timeout applies to acquisition, and `timeout=0` checks immediately. Missing services also fail immediately in plugin lifecycle callbacks so the loader can continue. `probe(service_id)` checks availability at the instant it is called. AstrBot revokes handles when a provider begins unloading. A subsequent call on an old handle raises `ServiceUnavailableError`. Acquire a new handle to call the reloaded provider. Calls already in progress follow the provider's own shutdown behavior.

The MVP uses in-process calls. The JSON-compatible signature is a contract authoring rule. Runtime serialization and RPC are future work.
