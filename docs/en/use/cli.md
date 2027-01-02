# AstrBot CLI {#cli-commands}

The AstrBot CLI initializes instances, starts AstrBot, updates common config values, and manages plugins.

If you install AstrBot with `uv`:

```bash
uv tool install astrbot --python 3.12
```

`uv` creates the `astrbot` executable and puts it on `PATH`. You can inspect the path with:

::: code-group

```bash [Linux / macOS]
which astrbot
```

```powershell [Windows]
where.exe astrbot
```

:::

> [!TIP]
> Run the commands below from the AstrBot working directory.

## Quick Start

Initialize the directory once, then start AstrBot:

```bash
astrbot init
astrbot run
```

`astrbot init` creates the data directories and configuration files required by AstrBot. After initialization, use `astrbot run` for later starts. For unattended setup, pass `-y` / `--yes` to skip confirmation prompts, and optionally set `ASTRBOT_DASHBOARD_INITIAL_PASSWORD` to pre-set the initial WebUI password.

## Top-Level Commands

| Command | Purpose |
| --- | --- |
| `astrbot init` | Initialize the current directory as an AstrBot working directory. |
| `astrbot run` | Start AstrBot in the foreground. |
| `astrbot conf` | Read or update common config values. |
| `astrbot password` | Change the WebUI login password interactively. |
| `astrbot plug` | Create, install, update, remove, or search plugins. |
| `astrbot help` | Show CLI help. |
| `astrbot --version` | Show the AstrBot CLI version. |

## Start AstrBot

```bash
astrbot run
```

Common options:

| Option | Purpose |
| --- | --- |
| `-p, --port <PORT>` | Set the WebUI port. |
| `-r, --reload` | Enable plugin auto-reload for plugin development. |
| `--reset-password` | Reset the WebUI initial password on startup and print the new password in startup logs. |

Examples:

```bash
astrbot run --port 6185
astrbot run --reload
astrbot run --reset-password
```

If you forget the WebUI login password, run this from the AstrBot working directory:

```bash
astrbot run --reset-password
```

AstrBot regenerates the initial password during startup and prints it in startup logs. After logging in, change the password in the WebUI immediately.

When starting directly from source, you can also run:

```bash
python main.py --reset-password
```

You can also set `ASTRBOT_RESET_DASHBOARD_PASSWORD=1` for a single launch of `astrbot run` or `python main.py`. Restarting from the WebUI will not reset the password again.

> [!WARNING]
> If your shell or container configuration keeps this variable set, each new launch from that environment will reset the password again. Remove it from the launch environment after the reset.

## Config

`astrbot conf` reads and updates common config values.

```bash
astrbot conf get
astrbot conf get dashboard.port
astrbot conf set dashboard.port 6185
```

Supported keys:

| Key | Description |
| --- | --- |
| `timezone` | Time zone, for example `Asia/Shanghai`. |
| `log_level` | Log level: `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL`. |
| `dashboard.port` | WebUI port. |
| `dashboard.username` | WebUI username. |
| `dashboard.password` | WebUI password. |
| `callback_api_base` | Callback API base URL. Must start with `http://` or `https://`. |

### Recover the WebUI password locally

Stop the instance first. In a directory initialized by `astrbot init`, run either command and enter the new password twice. The second form changes the username too.

```bash
astrbot password
astrbot password --username admin
```

The legacy `astrbot conf set dashboard.password` command still works offline. Prefer the interactive prompt to keep passwords out of shell history and process arguments.

### Local interface for instance managers

Use the Python interpreter and Core code of the **target instance**. Check capabilities before requesting a password change.

```bash
python -m astrbot.manage capabilities
python -m astrbot.manage password --root /srv/my-bot
```

The first command writes `{"protocol_version": 1, "commands": ["password"]}` to stdout without opening an instance. The second requires a local terminal and write access to an existing instance. Pass the directory containing `data/cmd_config.json`, without the final `data/`. No `.astrbot` marker is required. Without `--root`, Core uses its runtime root, normally `ASTRBOT_ROOT` or the current directory. Pass `--username NAME` to change the username too.

Keep the instance stopped during recovery. Disable automatic restarts and check for older processes that do not share the instance lock. A password change revokes trusted devices when two-factor authentication is enabled. It leaves two-factor authentication enabled. For a running instance, use the WebUI with the current password.

The management command exits with `0` on success, `1` for cancellation or validation failure, `2` for invalid usage or a missing terminal, `3` for a missing or invalid configuration, `4` for a busy instance, and `5` for a storage error.

## Plugins

`astrbot plug` manages plugins under `data/plugins`.

| Command | Purpose |
| --- | --- |
| `astrbot plug list` | List installed plugins. |
| `astrbot plug list --all` / `-a` | Also show uninstalled plugins. |
| `astrbot plug search <QUERY>` | Search plugins. |
| `astrbot plug install <NAME>` | Install from the market by name, or pass a local folder path to copy-install. |
| `astrbot plug install -e <PATH>` / `--editable <PATH>` | Link-install a local plugin folder (code edits take effect without re-copying). |
| `astrbot plug update [NAME]` | Update one plugin, or all updatable plugins if no name is given. |
| `astrbot plug remove <NAME>` | Remove an installed plugin. |
| `astrbot plug new <NAME>` | Create a new plugin from the template. |

Use a GitHub proxy when installing or updating plugins:

```bash
astrbot plug install example-plugin --proxy https://gh-proxy.example.com/
astrbot plug update --proxy https://gh-proxy.example.com/
```

Creating a new plugin asks for the author, description, version, and repository URL:

```bash
astrbot plug new my-plugin
```

## Help

Show general CLI help:

```bash
astrbot help
```

Show help for a specific command:

```bash
astrbot help run
astrbot run --help
astrbot help conf
astrbot plug --help
```

Show the version:

```bash
astrbot --version
```
