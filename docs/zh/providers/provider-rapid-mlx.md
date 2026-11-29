# 接入 Rapid-MLX 使用本地模型

[Rapid-MLX](https://github.com/raullenchai/Rapid-MLX) 可在 Apple Silicon Mac 上运行本地模型，并提供兼容 OpenAI 的 API。

### 下载并安装 Rapid-MLX

在搭载 Apple Silicon 芯片的 macOS 设备上，使用 Homebrew 或 pip 安装：

```bash
brew install rapid-mlx
# Or:
pip install rapid-mlx
```

### 下载并运行模型

```bash
rapid-mlx serve qwen3.5-4b-4bit --port 8000
```

兼容 OpenAI 的 API 地址为 `http://localhost:8000/v1`。模型 ID 请以 `GET /v1/models` 返回的结果为准，例如 `mlx-community/Qwen3.5-4B-MLX-4bit`。

### 配置 AstrBot

在 AstrBot 上：

打开「模型提供商」→「对话」，点击「新增」，选择 `OpenAI Compatible`。

API Base URL 填写 `http://localhost:8000/v1`。

API Key 填写任意非空占位值，例如 `rapid-mlx`。如果服务端启动时设置了 API 密钥，请填写实际密钥。

> 在 Mac 上使用 Docker Desktop 部署 AstrBot 时，需注意 Rapid-MLX 默认只监听 `127.0.0.1`，且会拒绝未知的 Host 请求头。请在 Mac 上使用以下命令启动 Rapid-MLX：
>
> ```bash
> export RAPID_MLX_API_KEY="<choose a key>"
> rapid-mlx serve qwen3.5-4b-4bit --port 8000 --host 0.0.0.0 --trusted-hosts localhost 127.0.0.1 host.docker.internal
> ```
>
> 将 `<choose a key>` 替换为自行设置的密钥。API Base URL 填写 `http://host.docker.internal:8000/v1`，API Key 填写上述密钥。请通过环境变量设置密钥，不要将密钥作为命令行参数传入。

填写提供商名称并确认 `API Base URL`。点击「保存并获取模型」。在模型列表中点击所需模型右侧的 `+`，确认模型已启用；也可先「保存配置」，再通过「自定义模型」填写准确的模型 ID。点击已配置模型旁的「测试模型」按钮可检查是否可用。

进入「配置文件」，选择要使用的配置文件，在「AI」→「模型」中将「对话模型」设为刚添加的模型，点击右下角「保存配置」。此项用于 AstrBot 内置 AI。

> 输入 `/provider` 查看 AstrBot 配置的模型。
