# Configure Custom Model Parameters

You can configure model parameters in the WebUI:

1. Open `Providers` and select the provider containing your model.
2. In its configured models list, click the model name or its settings icon to open the model configuration dialog.
3. Set `Reasoning Effort` in the main dialog if the model supports it. Expand `Advanced Configuration...` and click `Modify` on `Custom request body parameters` to add or edit request parameters by key, such as `temperature`, `top_p`, and `max_tokens` or `max_output_tokens` depending on your provider.
4. Click `Save`.

Available fields depend on the provider. Refer to your provider's documentation for supported parameters and values.

For `Model context window size`, select `Use default` or select `Custom` and enter the maximum number of context tokens. When model metadata is available, the default option shows the context limit, for example `Use default (1M)`.

`Reasoning in history` is available for OpenAI-compatible Chat Completions providers. It controls the `reasoning_content` field in past assistant messages, which matters when a fallback chain mixes providers or when a relay uses its own model names:

- `Auto` (default): AstrBot adds the field for the DeepSeek and MiMo models it knows. For other models, it sends the reasoning only if the message has it.
- `Required`: AstrBot also adds an empty field to messages that have no reasoning. Use it when the provider returns an error such as ``The `reasoning_content` in the thinking mode must be passed back to the API``.
- `Strip`: AstrBot removes the field. Use it when the provider rejects `reasoning_content`.

The setting changes only the request. The saved conversation stays the same.

The old **Model configuration → Custom request body parameters → Modify** entry moved to **Model configuration → Advanced Configuration... → Custom request body parameters → Modify**. For native Gemini 3 and Gemini 4 models, set **Reasoning Effort** in each model's configuration. Leave **Reasoning Effort** blank or select **Auto** to use the model's default.
