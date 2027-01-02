# AstrBot CLI {#cli-指令}

AstrBot CLI 用于初始化实例、启动 AstrBot、修改常用配置和管理插件。

如果你使用 `uv` 安装：

```bash
uv tool install astrbot --python 3.12
```

`uv` 会生成 `astrbot` 可执行文件，并把它放到 `PATH` 中。可以用下面的命令确认路径：

::: code-group

```bash [Linux / macOS]
which astrbot
```

```powershell [Windows]
where.exe astrbot
```

:::

> [!TIP]
> 下面的命令都需要在 AstrBot 工作目录中执行。

## 快速开始

第一次部署时先初始化目录，再启动 AstrBot：

```bash
astrbot init
astrbot run
```

`astrbot init` 会在当前目录创建 AstrBot 所需的数据目录和配置文件。初始化完成后，后续启动只需要执行 `astrbot run`。自动化或无人值守场景下，可以加 `-y` / `--yes` 跳过确认提示，并通过环境变量 `ASTRBOT_DASHBOARD_INITIAL_PASSWORD` 提前设置 WebUI 初始密码。

## 顶层指令

| 指令 | 用途 |
| --- | --- |
| `astrbot init` | 初始化当前目录为 AstrBot 工作目录。 |
| `astrbot run` | 在前台启动 AstrBot。 |
| `astrbot conf` | 查看或修改常用配置项。 |
| `astrbot password` | 交互式修改 WebUI 登录密码。 |
| `astrbot plug` | 创建、安装、更新、删除或搜索插件。 |
| `astrbot help` | 查看 CLI 帮助。 |
| `astrbot --version` | 查看 AstrBot CLI 版本。 |

## 启动 AstrBot

```bash
astrbot run
```

常用选项：

| 选项 | 用途 |
| --- | --- |
| `-p, --port <PORT>` | 指定 WebUI 端口。 |
| `-r, --reload` | 启用插件自动重载，适合插件开发调试。 |
| `--reset-password` | 启动时重置 WebUI 初始密码，并在启动日志中打印新密码。 |

示例：

```bash
astrbot run --port 6185
astrbot run --reload
astrbot run --reset-password
```

如果你忘记了 WebUI 登录密码，可以在 AstrBot 工作目录中执行：

```bash
astrbot run --reset-password
```

AstrBot 会在启动时重新生成初始密码，并在启动日志中打印。登录后请立即在 WebUI 中修改密码。

使用源码方式直接启动时，也可以执行：

```bash
python main.py --reset-password
```

也可以只为本次启动设置环境变量 `ASTRBOT_RESET_DASHBOARD_PASSWORD=1`。`astrbot run` 和 `python main.py` 都支持这种方式。通过 WebUI 重启时不会再次重置密码。

> [!WARNING]
> 如果在 Shell 或容器配置中长期保留这个变量，每次从外部启动 AstrBot 都会再次重置密码。重置后请从启动环境中移除它。

## 配置

`astrbot conf` 用于查看和修改常用配置项。

```bash
astrbot conf get
astrbot conf get dashboard.port
astrbot conf set dashboard.port 6185
```

支持的配置项：

| 配置项 | 说明 |
| --- | --- |
| `timezone` | 时区，例如 `Asia/Shanghai`。 |
| `log_level` | 日志等级：`DEBUG`、`INFO`、`WARNING`、`ERROR`、`CRITICAL`。 |
| `dashboard.port` | WebUI 端口。 |
| `dashboard.username` | WebUI 用户名。 |
| `dashboard.password` | WebUI 密码。 |
| `callback_api_base` | 回调 API 基础地址，需要以 `http://` 或 `https://` 开头。 |

### 在本机恢复 WebUI 密码

先停止目标实例。在执行过 `astrbot init` 的工作目录里，任选一条命令，按提示输入两次新密码。第二条命令会同时更新用户名。

```bash
astrbot password
astrbot password --username admin
```

旧命令 `astrbot conf set dashboard.password` 仍可在停机后使用。建议优先使用交互式输入，避免密码出现在终端历史和进程参数中。

### 供实例管理工具调用的本地接口

使用**目标实例**的 Python 解释器和 Core 代码。改密前先查询该版本支持的操作。

```bash
python -m astrbot.manage capabilities
python -m astrbot.manage password --root /srv/my-bot
```

第一条命令向标准输出写入 `{"protocol_version": 1, "commands": ["password"]}`，不会打开实例。第二条命令要求本地交互式终端和已有实例的写权限。`--root` 指向包含 `data/cmd_config.json` 的实例根目录，无需 `.astrbot` 标记。省略时使用 Core 的运行根目录，通常为 `ASTRBOT_ROOT` 或当前目录。可加 `--username NAME` 同时更新用户名。

恢复期间请保持实例停止，关闭自动拉起服务，并确认没有仍在写入数据的旧版进程。旧版本可能没有使用同一把锁。已启用双重验证时，改密会撤销受信任设备，双重验证保持开启。运行中的实例请在 WebUI 中验证原密码后修改。

管理命令的退出码为 `0` 成功、`1` 取消或校验失败、`2` 参数错误或缺少交互式终端、`3` 配置缺失或无效、`4` 实例忙、`5` 存储错误。

## 插件

`astrbot plug` 用于管理 `data/plugins` 下的插件。

| 指令 | 用途 |
| --- | --- |
| `astrbot plug list` | 查看已安装插件。 |
| `astrbot plug list --all` / `-a` | 同时显示未安装插件。 |
| `astrbot plug search <QUERY>` | 搜索插件。 |
| `astrbot plug install <NAME>` | 按名称从插件市场安装，或传入本地目录路径复制安装。 |
| `astrbot plug install -e <PATH>` / `--editable <PATH>` | 以链接方式安装本地插件目录（修改代码后无需重新复制）。 |
| `astrbot plug update [NAME]` | 更新指定插件；不传名称时更新所有可更新插件。 |
| `astrbot plug remove <NAME>` | 删除已安装插件。 |
| `astrbot plug new <NAME>` | 基于模板创建新插件。 |

安装或更新插件时可以使用 GitHub 代理：

```bash
astrbot plug install example-plugin --proxy https://gh-proxy.example.com/
astrbot plug update --proxy https://gh-proxy.example.com/
```

创建新插件会交互式询问作者、描述、版本和仓库地址：

```bash
astrbot plug new my-plugin
```

## 帮助

查看全部 CLI 帮助：

```bash
astrbot help
```

查看指定指令帮助：

```bash
astrbot help run
astrbot run --help
astrbot help conf
astrbot plug --help
```

查看版本：

```bash
astrbot --version
```
