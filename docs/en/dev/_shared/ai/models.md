<!-- #region intro -->
Call a model to generate a reply or make a structured decision. For automatic tool execution or conversation history, see [Agents](./agent.md). Try each complete example as `main.py` in the [glossary plugin](../ai.md).

## Chat models {#chat-models}
<!-- #endregion intro -->

<!-- #region decision -->
## Decision models {#decision-models}

Configure a decision model under **Providers → Decision** in the WebUI. Replace `main.py` with the code below, reload the plugin, and send `/isquestion Why?`. `yes_no()` returns `True` when the probability of a positive answer reaches the threshold.
<!-- #endregion decision -->

<!-- #region questions -->
### Choose an option or ask several questions {#decision-questions}

Read `.choice` on the result of `choose()` for the selected option ID. To ask several questions about the same material, call `ask({name: question}, state=...)`. Answers use the same keys. Supply context in `state` as text, a list, or a dictionary. Pass `provider_id` to override the current decision provider.

| Question type | Configuration | Answer type and main field |
| --- | --- | --- |
| `DecisionBooleanQuestion` | `instructions`: a statement to evaluate. | `DecisionBooleanAnswer.probability`: probability that the statement is true. |
| `DecisionChoiceQuestion` | `instructions` and `criteria`: option IDs mapped to descriptions. | `DecisionChoiceAnswer.choice`: the selected option ID. |
| `DecisionScoreQuestion` | `instructions` and `criteria`: Level descriptions ordered lowest to highest: 2–255 for Gemini, 2–10 for OpenAI and System One. | `DecisionScoreAnswer.score`: a possibly fractional rating from 0 to the number of levels minus 1. |

An unavailable provider, failed request, or invalid response raises `DecisionError`. Pass `default=False` to `yes_no()` to return a fallback value for these errors.
<!-- #endregion questions -->
