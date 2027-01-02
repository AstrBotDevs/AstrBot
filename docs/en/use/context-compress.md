# Context Compression

As a conversation grows, AstrBot sends more previous messages and tool results to the model. This material forms the model's **context**, consumes its context window, and increases the number of input tokens.

When the context window is nearly full, AstrBot asks a model to summarize older material and keeps recent messages intact. This applies to **AstrBot Built-in AI**. Third-party runtimes such as Dify and Coze manage their own context.

> [!NOTE]
> Compression helps with long conversations but cannot preserve every detail. Store long-term reference material in a [knowledge base](./knowledge-base.md) or files rather than relying only on chat history.

## Quick Setup

1. Open **Config** in the WebUI sidebar and select the profile your bot uses.
2. Go to **AI → Advanced → Context Management Strategy**. If this section is missing, confirm that you are using AstrBot Built-in AI and that **Enable AI** is on. See [Agent Execution Mode](./agent-runner.md) for switching modes.
3. Choose a **Compression Model** or leave it empty to use the current chat model.
4. Expand **More Settings** to adjust **Context Compression Instruction**, **Recent Context Token Ratio to Keep**, or **Fallback context window size**.
5. Optionally enable **Show context compression status**. This is off by default. When automatic or manual compression takes longer than two seconds, AstrBot sends one notice per turn at most. Scheduled and background tasks stay silent.
6. Click **Save Configuration** at the bottom right.

These settings belong to the selected profile. Check each profile separately if your bots use different ones.

Use `/context` to check estimated usage or `/compact` to summarize earlier messages on demand. Use `/compact --all` to include all completed turns in the summary, even those normally kept verbatim. See [Built-in Commands](./command.md) for permissions and how tokens are counted.

## Compression Settings

After an upgrade, AstrBot ignores previous turn limits and truncation settings. Profiles that used to discard old turns now use model summaries. Each summary requires an extra model request and may incur a charge.

| Setting | Meaning and recommendation |
| --- | --- |
| Compression Model | Leave empty to use the current session's chat model, or choose a configured chat model. Its context window must be large enough for the material being summarized. |
| Recent Context Token Ratio to Keep | Set a fraction from `0` to `0.3`. The default of `0.15` reserves 15% of the current token count for recent messages. AstrBot keeps whole turns. A positive ratio preserves at least the latest turn in a multi-turn chat. If the chat contains just one completed turn, `/compact` may replace it with a summary. |
| Context Compression Instruction | Leave empty for the default prompt. A custom prompt can ask the summary to preserve the task goal, completed steps, key conclusions, file paths, and next actions. |

The default summary focuses on the user's goal, task progress, conclusions, useful tool results, and materials already read so work can continue.

## When Compression Runs

AstrBot checks context **before every model request**, including follow-up requests after an Agent calls tools. When usage exceeds approximately **82%** of the model's context window, AstrBot tries to summarize earlier messages.

When using Gemini's reported usage to decide whether to compress, AstrBot excludes separately reported internal thinking tokens. They still count toward model usage.

If you remove or disable the configured model, select another one or clear **Compression Model**. Otherwise, AstrBot reports the unavailable model when preparing a chat request.

AstrBot keeps the original context if the compression model fails, returns an empty summary, explicitly refuses or reports an unfinished response. If the model hits its output limit, request a shorter summary or raise the limit. If it runs out of context space during generation, choose a compression model with a larger window. These checks apply to automatic compression, `/compact` and `/compact --all`.

If the summary and recent messages are still too long, AstrBot keeps them together. The chat model may still report a context limit error. Reduce the size of the input or tool output, or choose a model with a larger context window.

## Set the Model's Context Window Correctly {#️-important-model-context-window-settings}

Compression depends on the actual chat model's context window. A value that is too large can allow requests to fail before compression starts; a value that is too small triggers compression unnecessarily early.

1. Open **Providers → Chat Completion**.
2. Select the provider on the left and edit the configured model on the right.
3. Set **Model context window size** (`max_context_tokens`) to the window size published by the provider and save.

See [Chat Models](../providers/llm.md) for model setup.

When `max_context_tokens` is `0`, AstrBot tries to look up the model ID in its built-in [MODELS.DEV](https://models.dev/) metadata. If the model is unknown, it uses **Fallback context window size**, which defaults to `128000`. Setting the value to `0` therefore does not disable compression, nor does it guarantee recognition of custom model names.

For an unrecognized model, set an accurate `max_context_tokens` value instead of relying on the default fallback.

## Common Questions

### Why Are Earlier Details Missing After Compression?

A summary does not retain every word. You can specify important information in the compression instruction, increase the recent context ratio, or put long-term reference material in a knowledge base. Increasing the ratio leaves less room to release through compression.

### Why Has Compression Not Started?

Check that you edited the profile used by the current session and saved it. Token compression normally waits until usage exceeds approximately 82% of the context window. An oversized window setting can delay it.

### Why Do I Still Get a Context Limit Error?

Check the window sizes of both the chat model and the compression model. One large message, file, or tool result can make the latest turn exceed the limit on its own. Reduce the input size and try again.

### How Do I Start Fresh?

Send `/reset` to clear the current conversation context or `/new` to create a new conversation. See [Built-in Commands](./command.md) for commands and wake-prefix settings.
