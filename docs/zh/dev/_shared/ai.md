<!-- #region glossary -->
只想根据一次输入生成答案时，直接调用聊天模型。要延续用户的对话或让模型调用工具并根据结果继续作答，请使用 [Agent](./ai/agent.md)。

## 写一个术语解释指令 {#glossary}

先在 AstrBot 中配置聊天模型。下面创建一个独立的示例插件。在 `data/plugins/astrbot_plugin_glossary/` 中添加 `metadata.yaml` 和 `main.py`。
<!-- #endregion glossary -->

<!-- #region try-it -->
重载插件，发送 `/glossary API`。插件将 `API` 交给当前会话选中的聊天模型，请它用一句话解释这个术语。

## 按任务选择接口 {#tasks}
<!-- #endregion try-it -->
