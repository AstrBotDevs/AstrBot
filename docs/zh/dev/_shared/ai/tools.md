<!-- #region intro -->
把函数注册为工具，Agent 就能在对话中调用它。下面注册一个英里转公里的工具。如果只想让某个 Agent 使用工具，可以[在构建 Agent 时传入](./agent.md#build-agent)。

## 用装饰器注册 {#tool-decorator}
<!-- #endregion intro -->

<!-- #region test-tool -->
重载后，选用支持工具调用的模型，确认当前人格允许使用该工具。向 Agent 发送「请用工具把 20 英里换算成公里」。如果模型调用了 `demo_miles_to_km`，工具会把数值 `32.18688` 交给模型生成回复。
<!-- #endregion test-tool -->
