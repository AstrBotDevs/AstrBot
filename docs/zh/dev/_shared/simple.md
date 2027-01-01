<!-- #region intro -->
在[第一个插件](../plugin-new.md#plugin-metadata)的基础上，让 `/hello` 接受一个可选的名字。保留 `metadata.yaml`，用以下代码替换 `main.py`。
<!-- #endregion intro -->

<!-- #region verify -->
依次发送这两条指令，验证传入名字和使用默认值的两种情况。

| 输入 | 预期回复 |
| --- | --- |
| `/hello Moon` | `Hello, Moon!` |
| `/hello` | 用发送者昵称问好。昵称为 Sky 时，回复 `Hello, Sky!`。 |

## 一条指令怎样执行 {#command}
<!-- #endregion verify -->
