<!-- #region intro -->
用 `self.context.storage` 保存偏好、进度等小数据。每个插件有独立的键值存储，同一插件的所有会话共用它。管理员在 WebUI 中填写的选项见[插件配置](./plugin-config.md)。

<span id="按会话记住一个单词"></span>

## 按会话记住一个单词 {#remember}

用下面的代码替换[最小实例](./simple.md)的 `main.py`。依次发送 `/remember moon` 和 `/recall`，会收到 `moon`。重载插件后再查一次，单词仍在。用 `/forget` 删除当前会话的记录。
<!-- #endregion intro -->

<!-- #region methods -->
<span id="查询和清理"></span>

## 查询和清理 {#storage-api}

下表中 `storage` 指 `self.context.storage`。键必须是字符串，值必须能表示为 JSON。

| 方法 | 行为 |
| --- | --- |
| `await storage.get(key, default=None)` | 读取值。只有键不存在时才返回 `default`。 |
| `await storage.set(key, value)` | 用字符串作为键，写入或覆盖一个 JSON 值。 |
| `await storage.delete(key)` | 删除指定的键值对。 |
| `await storage.has(key)` | 判断键是否存在。已存入 `None` 的键仍返回 `True`。 |
| `await storage.clear()` | 清空当前插件的全部 KV 数据，涵盖所有会话。 |
| `await storage.keys()` | 返回按键名升序排列的字符串列表。 |
| `async for key, value in storage.iter_items()` | 按键名升序遍历键值对，按需读取下一页。 |
| `await storage.count()` | 返回键值对总数。 |

重置单个会话时，只删除对应的键。`clear()` 会清空该插件在**所有会话**中的记录。需要完整列表时，可以用 `[item async for item in storage.iter_items()]`。

如果只想统计上例中有多少条单词记录，可以在异步方法中边读边计数。`storage.count()` 会把插件存储的其他类型记录也计算进去。

```python
storage = self.context.storage
word_count = 0
async for key, _ in storage.iter_items():
    if key.startswith("word:"):
        word_count += 1
```
<!-- #endregion methods -->

<!-- #region files -->
<span id="写入本地文件"></span>

## 写入本地文件 {#files}

大文件和缓存放到插件的数据目录。不要写到插件安装目录，更新或重装时文件可能被覆盖。下面的代码可放在异步方法中。
<!-- #endregion files -->
