# Large Language Model Providers

In the WebUI, open **Providers → Chat Completion**, click **Add**, and select a provider type. For an OpenAI-compatible service, select `OpenAI Compatible` and enter the API Base URL and API key supplied by that service.

Enter the provider name and `API Key`, check the `API Base URL`, then click **Save and Fetch Models**. Click `+` beside the desired model and make sure it is enabled. Alternatively, click **Save Configuration**, then **Custom Model** and enter the exact model ID. Use **Test Model** beside the configured model to check availability.

Open **Config**, select the profile to use, and go to **AI → Model**. Set **Chat Model** to the model you just added, then click **Save Configuration** at the bottom right. This setting is for AstrBot built-in AI.

See [Connecting Model Services](./start.md) for detailed steps.

> Provider connection settings are stored in `provider_sources` in `data/cmd_config.json`; individual model configurations are stored in `provider`.

## Google Vertex AI

Select **Google Vertex AI**. Leave the project empty for an express-mode key, or set the project and location for a project-bound key (requires `google-genai>=2.15.0`). Leave the key empty to use Application Default Credentials (including `GOOGLE_APPLICATION_CREDENTIALS`). In the source’s advanced settings, enter the model IDs enabled for this credential. **Save and Fetch Models** shows those IDs. For a one-off model, use **Save Configuration → Custom Model** to enter a model ID your credential can call, then **Test Model** to verify access.
