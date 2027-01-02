<!-- #region intro -->
要确定这条消息使用的人格，请按会话查询。要查看管理员已保存的人格，请按 ID 查询或列出全部人格。

## 查询当前会话的人格 {#session-persona}
<!-- #endregion intro -->

<!-- #region read -->
`resolve_selected_persona()` 使用会话地址和平台类型，依次返回人格 ID、人格字典和是否使用 WebChat 默认提示词。示例只返回名称，避免把系统提示词发给聊天用户。

## 读取已保存的人格 {#saved-personas}

| 异步方法 | 结果 |
| --- | --- |
| `get_persona(persona_id="support")` | 返回指定的 `Persona`，找不到时抛出 `ValueError` |
| `get_all_personas()` | 返回已保存的 `Persona` 列表 |

通过 `persona.persona_id` 等属性读取字段。对 `persona.tools` 和 `persona.skills`，`None` 表示人格不限制可用项，空列表表示全部禁用。
<!-- #endregion read -->
