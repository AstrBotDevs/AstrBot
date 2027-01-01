<!-- #region intro -->
Use `self.context.storage` for preferences, progress and other small values. Each plugin has its own key-value store shared across its chats. For settings that administrators edit in the WebUI, see [plugin configuration](./plugin-config.md).

<span id="remember-a-word-per-chat"></span>

## Remember a word per chat {#remember}

Replace `main.py` in the [minimal example](./simple.md) with the following code. Send `/remember moon` and then `/recall` to get `moon`. Reload the plugin and try again. The word persists. Use `/forget` to delete the current chat's entry.
<!-- #endregion intro -->

<!-- #region methods -->
<span id="inspect-and-clean-up-entries"></span>

## Inspect and clean up entries {#storage-api}

Here `storage` stands for `self.context.storage`. Keys must be strings and values must be JSON-compatible.

| Method | Behavior |
| --- | --- |
| `await storage.get(key, default=None)` | Returns the stored value, or `default` only if the key is missing. |
| `await storage.set(key, value)` | Stores a JSON value under a string key, replacing any previous value. |
| `await storage.delete(key)` | Removes one key-value pair. |
| `await storage.has(key)` | Returns `True` if the key exists, even when the stored value is `None`. |
| `await storage.clear()` | Removes all key-value pairs for this plugin across all its sessions. |
| `await storage.keys()` | Returns a list of strings sorted by key in ascending order. |
| `async for key, value in storage.iter_items()` | Iterates over key-value pairs in ascending key order, fetching pages on demand. |
| `await storage.count()` | Returns the number of key-value pairs. |

Delete just the matching key to reset one chat. Calling `clear()` removes entries for **all chats** of the plugin. To collect every item, use `[item async for item in storage.iter_items()]`.

To count just the word entries from this example, iterate through them in an async method. Calling `storage.count()` would include other kinds of entries stored by the plugin.

```python
storage = self.context.storage
word_count = 0
async for key, _ in storage.iter_items():
    if key.startswith("word:"):
        word_count += 1
```
<!-- #endregion methods -->

<!-- #region files -->
<span id="write-local-files"></span>

## Write local files {#files}

Store large files and caches in the plugin data directory. Updating or reinstalling the plugin may overwrite files in its installation directory. Run the following code in an async method.
<!-- #endregion files -->
