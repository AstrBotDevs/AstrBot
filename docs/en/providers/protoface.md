# Connect Protoface

[Protoface](https://www.protoface.com/) provides pay-as-you-go text models through an OpenAI-compatible API.

## Get an API Key

1. Create an account at [Protoface](https://app.protoface.com/signup).
2. Add credits to enable LLM access, then create an API key in the dashboard.

## Configure in AstrBot

1. In the AstrBot WebUI, open **Providers → Chat Completion**, click **Add**, and select `Protoface`.
2. Enter your Protoface API key and confirm that the **API Base URL** is `https://llm.protoface.com/v1`.
3. Click **Save and Fetch Models**, click `+` beside the desired model, and make sure it is enabled. If model discovery is unavailable, click **Save Configuration**, then **Custom Model** and enter the exact model ID.
4. Use **Test Model** beside the model to check connectivity.
5. Open **Config**, select the profile to use, and go to **AI → Model**. Set **Chat Model** to the model you just added, then click **Save Configuration** at the bottom right.

For example, use `deepseek/deepseek-v4.1-flash-1214` for DeepSeek V4.1 Flash. Model discovery also lists other available text models, including Kimi and GLM models.

See the [Protoface LLM quickstart](https://docs.protoface.com/guides/llm-inference) for API setup and the [DeepSeek V4.1 Flash model page](https://www.protoface.com/models/deepseek-deepseek-v4.1-flash-1214) for current pricing and capabilities.

> Keep API keys private. AstrBot also supports loading a key from an environment variable, for example `$PROTOFACE_API_KEY`.
