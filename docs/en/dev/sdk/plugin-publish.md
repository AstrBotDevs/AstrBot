# Publish an SDK plugin

The SDK is in technical preview. Check that your target AstrBot build supports the SDK Bridge. List the Core and SDK versions you tested at the top of your README so users can check compatibility before installing.

## Test in a clean environment

1. Use the repository root as the plugin directory. Verify that Git tracks [`metadata.yaml`](./plugin-new.md#plugin-metadata) and the entry module. Check that `runtime.api` is `sdk` and that `runtime.entrypoint` matches the module and class.
2. Declare Python dependencies in the plugin's `pyproject.toml`. If you also ship a `requirements.txt`, a nonempty `project.dependencies` takes precedence. The two lists are never merged.
3. Install the plugin on its own following the README. Test initial loading, command replies, reloading and behavior when optional permissions are denied.
4. Check the archive for required assets, views and configuration templates. Exclude virtual environments, caches, credentials, logs and local user data.

## Distribute the plugin

Push the source to GitHub. Document installation steps, a command to test, supported platforms and the reason for each [requested permission](https://astrbotdevs.github.io/astrbot-plugin-sdk/capabilities-v1/).

Before submitting to the marketplace, review the [marketplace specification](../plugin-market/2026-11-25.md) and check support for the runtime on the [AstrBot Cloud submission page](https://cloud.astrbot.app/publish). Submission requires an AstrBot Cloud account and a plugin archive no larger than 16 MB.
