<!-- #region prepare -->
Thank you for contributing to AstrBot! You can share your plugin with the community by publishing it on the AstrBot plugin marketplace.

Write a README for someone trying your plugin for the first time. Explain what it does, which platforms and versions you tested, and how to install it. Include a test command and its expected reply.

## Pre-release checks {#prepare}

- Use the plugin root as the Git repository root. Verify that Git tracks [`metadata.yaml`](./guides/plugin-metadata.md), the entry file, configuration schema, translations, views and other required assets.
- Check plugin and compatibility versions. Keep `author` and `name` stable when updating a published plugin.
- Use [plugin storage](./guides/storage.md) to preserve data across upgrades and reinstalls. Test normal operation and failures such as network timeouts.
- Comment the key logic and format the code with [Ruff](https://docs.astral.sh/ruff/) before committing. Use an async client such as `aiohttp` or `httpx` in async handlers to avoid blocking the event loop with `requests`.
- When extending an existing plugin, consider sending a PR to the original project first. Credit projects you draw from in the README and follow their licenses.

## Package and test {#package}
<!-- #endregion prepare -->

<!-- #region submit -->
Create a ZIP from the release version of the plugin directory. Exclude `.git`, `.venv`, `__pycache__`, `node_modules` and local development configuration.

Check the extracted archive for `metadata.yaml` and the entry file in the plugin root. Follow the README on a clean test instance and verify initial loading, command replies, configuration saves and reloading.

## Submit to the marketplace {#submit}

1. Push the source to GitHub. Check the repository URL, category and version against the [marketplace specification](../plugin-market/2026-11-25.md).
2. Create an AstrBot Cloud account or sign in, then submit your plugin on the [publishing page](https://cloud.astrbot.app/publish).

::: warning Size limit
The plugin ZIP archive must be **16 MB or smaller**. The release pipeline rejects larger archives.
:::

Compress images and audio, trim dependencies and exclude virtual environments, caches, logs, credentials and user data with `.gitignore`. You can also use `.gitattributes` or a dedicated release branch to control archive contents. Contact the maintainers if you need an exception to the size limit.

If you need help publishing your plugin, you’re welcome to join our developer QQ group, `1039761811`.
<!-- #endregion submit -->
