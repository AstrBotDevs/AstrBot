<!-- #region intro -->
直接调用模型可以生成一次回复，或根据输入做结构化判断。要执行工具或沿用对话历史，请看 [Agent](./agent.md)。下面两个完整示例可以分别替换[术语解释插件](../ai.md)的 `main.py`。

## 对话模型 {#chat-models}
<!-- #endregion intro -->

<!-- #region decision -->
## 判断模型 {#decision-models}

先在 WebUI 的「模型提供商 → 判断」中配置判断模型。用下方示例替换 `main.py`，重载后发送 `/isquestion 现在几点了？`。`yes_no()` 在肯定答案的概率达到阈值时返回 `True`。
<!-- #endregion decision -->

<!-- #region questions -->
### 选择和批量判断 {#decision-questions}

`choose()` 从多个选项中选出一个，返回值的 `.choice` 是选项 ID。用 `ask({问题名: 问题对象}, state=...)` 可以一次回答多个问题，结果按问题名返回。`state` 可以是文本、列表或字典。默认使用当前判断提供商，也可以传入 `provider_id` 指定。

| 问题类型 | 配置 | 返回类型及主要字段 |
| --- | --- | --- |
| `DecisionBooleanQuestion` | `instructions`：待判断的陈述。 | `DecisionBooleanAnswer.probability`：陈述为真的概率。 |
| `DecisionChoiceQuestion` | `instructions` 和 `criteria`：选项 ID 到描述的映射。 | `DecisionChoiceAnswer.choice`：选中的选项 ID。 |
| `DecisionScoreQuestion` | `instructions` 和 `criteria`：由低到高的等级描述：Gemini 支持 2～255 档，OpenAI 和 System One 支持 2～10 档。 | `DecisionScoreAnswer.score`：从 0 到等级数减 1 的评分，可为小数。 |

提供商不可用、请求失败或返回结果无效时抛出 `DecisionError`。`yes_no()` 可通过 `default=False` 在这类错误发生时返回默认值。
<!-- #endregion questions -->
