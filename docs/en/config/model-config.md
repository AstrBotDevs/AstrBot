# Configure Custom Model Parameters

You can configure model parameters in the WebUI:

1. Open `Providers` and select the provider containing your model.
2. In its configured models list, click the model name or its settings icon to open the model configuration dialog.
3. Set `Reasoning Effort` in the main dialog if the model supports it. Expand `Advanced Configuration...` and click `Modify` on `Custom request body parameters` to add or edit request parameters by key, such as `temperature`, `top_p`, and `max_tokens` or `max_output_tokens` depending on your provider.
4. Click `Save`.

Available fields depend on the provider. Refer to your provider's documentation for supported parameters and values. For OpenAI Responses models, use `max_output_tokens` rather than `max_tokens` in custom request body parameters; empty optional fields are omitted when saving.

For `Model context window size`, select `Use default` or select `Custom` and enter the maximum number of context tokens. When model metadata is available, the default option shows the context limit, for example `Use default (1M)`.

The old **Model configuration → Custom request body parameters → Modify** entry moved to **Model configuration → Advanced Configuration... → Custom request body parameters → Modify**. For native Gemini 3 and Gemini 4 models, **Reasoning Effort** replaces the previous provider-level Thinking Level setting and is configured in each model's main dialog (available options vary by model, such as `xhigh` on Gemini 4 Neon and Hydrogen). Leave **Reasoning Effort** blank or select **Auto** to use the model's default.
