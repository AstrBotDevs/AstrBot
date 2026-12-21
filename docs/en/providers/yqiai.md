# Connect YQI AI

YQI AI is an AI API gateway for users outside mainland China: 64 models with one key (Claude / GPT / Gemini and more), multipliers from ×0.67, top-ups from ¥10 with unused balance refundable. Join QQ group 1036990067 for $10 trial credit.

## Configure a chat model

Register and sign in at [YQI AI](https://api.yqiai.ai?utm_source=astrbot) (users outside mainland China only).

Create an API key in the console and note the model names you want from the model plaza.

In the AstrBot WebUI, go to "Model Providers" → "Chat", click "Add", and choose `YQI AI`.

Fill in the provider name and `API Key`, confirm the `API Base URL` is `https://api.yqiai.ai/v1`, then click "Save and fetch models". Enable models with the `+` button, or save first and add exact model IDs via "Custom models". Use "Test model" to verify connectivity.

## Apply the chat model

Go to "Profiles", choose your profile, set "Chat model" under "AI" → "Models" to the model you added, and save.
