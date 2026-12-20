# Connect Xindu

[Xindu](https://xindu.xyz) is an OpenAI-compatible model gateway supporting both Chat Completions and Responses APIs across mainstream foundation models with a unified API key.

## Configure the Chat Model

1. Sign up and log in at [Xindu](https://xindu.xyz), then create an API key in the console.
2. In the AstrBot WebUI, open **Providers → Chat Completion**, click **Add**, and select `Xindu` (if you prefer the Responses endpoint, select `OpenAI Responses` and set `API Base URL` to `https://xindu.xyz/v1`).
3. Enter the provider name and `API Key`, confirm `API Base URL` is `https://xindu.xyz/v1`, and click **Save and Fetch Models**.
4. Click `+` beside the desired model and make sure it is enabled. Alternatively, click **Save Configuration**, then **Custom Model** and enter the exact model ID. Use **Test Model** beside the configured model to check availability.

## Apply the Chat Model

Open **Config**, select the profile to use, and go to **AI → Model**. Set **Chat Model** to the model you just added, then click **Save Configuration** at the bottom right. This setting is for AstrBot built-in AI.

You can also send the `/provider` command to the bot to switch the current session to the Xindu model you just added.
