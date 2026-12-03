# Unreleased

- QQ Official: `At(qq="all")` now sends an `@everyone` mention instead of being silently discarded.

### Model configuration / 模型配置

- 将「模型配置 → 自定义请求体参数 → 修改」移至「模型配置 → 高级设置」。温度、Top-p 和输出上限可按键名添加，已有值可继续编辑。「思考强度」在模型配置主区域显示。
- Move **Model configuration → Custom request body parameters → Modify** to **Model configuration → Advanced Settings**. Add temperature, Top-p, and output limits by key, or edit existing values. Reasoning Effort appears in the main model dialog.
- 将 Gemini 提供商的「思考级别」移至各模型的「思考强度」，未设置时使用模型默认值。
- Move Gemini's provider-level **Thinking Level** setting to **Reasoning Effort** in each model's configuration. Use the model's default when unset.
