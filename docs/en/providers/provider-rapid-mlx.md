# Connect Rapid-MLX to Use Local Models

[Rapid-MLX](https://github.com/raullenchai/Rapid-MLX) runs local models on Apple Silicon Macs and provides an OpenAI-compatible API.

### Download and Install Rapid-MLX

On macOS with Apple Silicon, install with Homebrew or pip:

```bash
brew install rapid-mlx
# Or:
pip install rapid-mlx
```

### Download and Run a Model

```bash
rapid-mlx serve qwen3.5-4b-4bit --port 8000
```

The OpenAI-compatible API is available at `http://localhost:8000/v1`. Use the exact model ID returned by `GET /v1/models`, e.g. `mlx-community/Qwen3.5-4B-MLX-4bit`.

### Configure AstrBot

In AstrBot:

Open **Providers → Chat Completion**, click **Add**, and select `OpenAI Compatible`.

Set `API Base URL` to `http://localhost:8000/v1`.

Set `API Key` to any non-empty placeholder, e.g. `rapid-mlx`. If the server was started with an API key, use that key instead.

> For users deploying AstrBot via Docker Desktop on Mac, Rapid-MLX binds to `127.0.0.1` and rejects unknown Host headers by default. Start Rapid-MLX on the Mac with:
>
> ```bash
> export RAPID_MLX_API_KEY="<choose a key>"
> rapid-mlx serve qwen3.5-4b-4bit --port 8000 --host 0.0.0.0 --trusted-hosts localhost 127.0.0.1 host.docker.internal
> ```
>
> Set `API Base URL` to `http://host.docker.internal:8000/v1` and `API Key` to the key chosen above. Rapid-MLX reads the key from `RAPID_MLX_API_KEY`, which keeps it out of the server's process arguments.

Enter the provider name and check the `API Base URL`. Click **Save and Fetch Models**. Click `+` beside the desired model and make sure it is enabled. Alternatively, click **Save Configuration**, then **Custom Model** and enter the exact model ID. Use **Test Model** beside the configured model to check availability.

Open **Config**, select the profile to use, and go to **AI → Model**. Set **Chat Model** to the model you just added, then click **Save Configuration** at the bottom right. This setting is for AstrBot built-in AI.

> Run `/provider` to view the models configured in AstrBot.
