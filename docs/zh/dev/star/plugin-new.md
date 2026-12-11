---
outline: deep
---

# AstrBot 插件开发指南 🌠

欢迎来到 AstrBot 插件开发指南！本章节将引导您如何开发 AstrBot 插件。在我们开始之前，希望你能具备以下基础知识：

1. 有一定的 Python 编程经验。
2. 有一定的 Git、GitHub 使用经验。

## 快速导航

| 需求 | 推荐阅读 |
| --- | --- |
| 跑通第一个插件、了解 `Star` 生命周期与日志 | [最小实例](./guides/simple.md) |
| 查全部公开 API 签名、引入版本（`astrbot_version`）与废弃对照 | [插件 API 与版本速查](./guides/api-reference.md) |
| 指令、指令组、正则/权限/自定义过滤、Agent/工具/生命周期钩子 | [接收消息事件](./guides/listen-message-event.md) |
| 被动回复、主动推送、富媒体、流式输出与跨平台按钮 | [发送消息](./guides/send-message.md) |
| 定义 WebUI 插件配置面板与多语言文案 | [插件配置](./guides/plugin-config.md) · [插件国际化](./guides/plugin-i18n.md) |
| 调用聊天模型、判断模型、Agent 运行时、函数工具、技能、对话与人格 | [AI 开发指南](./guides/ai.md) · [插件技能](./guides/ai/skill.md) |
| KV 状态存储、插件数据目录、文转图、多轮会话等待与跨插件服务 | [存储](./guides/storage.md) · [文转图](./guides/html-to-pic.md) · [会话控制器](./guides/session-control.md) · [插件服务](./guides/plugin-services.md) |
| 会话配置读取、知识库、定时任务、群聊历史、`StarTools` 与平台底层 API | [其他核心接口与杂项](./guides/other.md) |
| 独立插件页、ChatUI 交互卡片、工作台与自定义 HTTP API | [插件可视化视图](./guides/plugin-views/index.md) |
| 接入新消息平台 / 打包上架市场 | [开发平台适配器](../plugin-platform-adapter.md) · [发布插件](./plugin-publish.md) |

## 环境准备

> [!NOTE]
> 自 AstrBot `v4.30.0` 起，运行环境强制要求 **Python `>= 3.12`**。

### 获取插件模板

1. 打开 AstrBot 插件模板: [helloworld](https://github.com/Soulter/helloworld)
2. 点击右上角的 `Use this template`
3. 然后点击 `Create new repository`。
4. 在 `Repository name` 处填写您的插件名。插件名格式:
   - 推荐以 `astrbot_plugin_` 开头；
   - 不能包含空格；
   - 保持全部字母小写；
   - 尽量简短。
5. 点击右下角的 `Create repository`。

### 克隆项目到本地

克隆 AstrBot 项目本体和刚刚创建的插件仓库到本地。

```bash
git clone https://github.com/AstrBotDevs/AstrBot
mkdir -p AstrBot/data/plugins
cd AstrBot/data/plugins
git clone 插件仓库地址
```

然后，使用 `VSCode` 打开 `AstrBot` 项目。找到 `data/plugins/<你的插件名字>` 目录。

### 填写插件元数据 {#plugin-metadata}

插件元数据用于描述插件的基本信息，AstrBot 和插件市场会在加载插件时读取这些信息。

AstrBot 插件的元数据存储在**插件根目录下的 `metadata.yaml` 文件中**。

打开 `metadata.yaml`，参照下面的示例替换模板中的值。

前四个字段必填，且均须为非空字符串。其余字段可按需取消注释并填写。

```yaml
name: astrbot_plugin_example
author: your-name
version: "1.0.0"
desc: 查询天气并返回未来三天的预报。

# display_name: 天气助手
# short_desc: 查询三天天气预报。
# repo: https://github.com/your-name/astrbot_plugin_example
# category: utility
# tags:
#   - weather
# social_link: https://github.com/your-name
# support_platforms:
#   - telegram
#   - discord
# astrbot_version: ">=4.16,<5"

# contributors:
#   - name: Alice
#     contact:
#       email: plugins@example.org
#       homepage: https://alice.example.org
#   - name: Bob
# links:
#   homepage: https://example.org/plugin
#   issues: https://github.com/your-name/astrbot_plugin_example/issues
#   documentation: https://example.org/docs
#   community: https://example.org/community
#   funding:
#     github: https://github.com/sponsors/your-name
#     afdian: https://afdian.com/a/your-name
#     open_collective: https://opencollective.com/your-project
#     buy_me_a_coffee: https://buymeacoffee.com/your-name
#     patreon: https://www.patreon.com/your-name
#     ko_fi: https://ko-fi.com/your-name
#     custom:
#       - https://example.org/support

# views:
#   - name: forecast # 对应 views/forecast/index.html
#     target: plugin_page
#     title: 天气预报
#     description: 查看未来三天的天气预报
```

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `name` | 是 | 插件的包名。**须为合法 Python 标识符且非关键字（不能包含 `-` 或空格）**，建议使用小写英文字母和下划线，并以 `astrbot_plugin_` 开头。 |
| `author` | 是 | 作者或组织的标识。`author` 和 `name` 共同组成插件 ID（`author/name`，如 `zhangsan/astrbot_plugin_example`），**如果您未来要发布插件，发布后请保持稳定**。 |
| `version` | 是 | 插件版本，建议遵循语义化版本规范。请用引号确保 YAML 将版本解析为字符串。 |
| `desc` | 是 | 插件功能描述，支持 Markdown。可以用 YAML 的 `\|` 写多行。 |
| `display_name` | 否 | 在 WebUI 和插件市场中显示的人类友好名称。 |
| `short_desc` | 否 | 插件市场卡片上的一句话介绍。省略时使用 `desc`。 |
| `repo` | 否 | 插件的 GitHub 仓库地址。 |
| `category` | 否 | [插件市场分类 ID](#推荐的插件市场分类)。 |
| `tags` | 否 | 用于插件市场搜索的标签列表。 |
| `social_link` | 否 | 作者或项目主页的 HTTPS 地址。 |
| `support_platforms` | 否 | 插件支持的[平台适配器 ID 列表](#声明支持平台)。 |
| `astrbot_version` | 否 | 插件要求的 [AstrBot 版本范围](#声明-astrbot-版本范围)。 |
| `contributors` | 否 | 插件详情页按顺序展示的贡献者列表。每项需要 `name`，可选填公开邮箱和 HTTPS 主页。没有有效条目时显示 `author`。 |
| `links` | 否 | 项目相关的 HTTPS 链接。每个赞助平台填写一个地址，`funding.custom` 可填写多个地址。 |
| `views` | 否 | [插件视图](./guides/plugin-views/index.md)声明列表。 |

插件展示名、短描述和描述都支持按 WebUI 语言显示，详见[插件国际化](./guides/plugin-i18n.md)。

#### 声明支持平台

你可以在 `metadata.yaml` 中新增 `support_platforms` 字段（`list[str]`），声明插件支持的平台适配器。WebUI 插件页会展示该字段。省略此字段时，视为支持所有平台。

```yaml
support_platforms:
  - telegram
  - discord
```

`support_platforms` 使用下表中的适配器 ID，对应代码中 `ADAPTER_NAME_2_TYPE` 的键。

| 适配器 ID | 平台或接入方式 |
| --- | --- |
| `aiocqhttp` | QQ（OneBot v11） |
| `qq_official` | QQ 官方机器人（WebSocket） |
| `qq_official_webhook` | QQ 官方机器人（Webhook） |
| `telegram` | Telegram |
| `wecom` | 企业微信应用、微信客服 |
| `wecom_ai_bot` | 企业微信智能机器人 |
| `lark` | 飞书 / Lark |
| `dingtalk` | 钉钉 |
| `discord` | Discord |
| `slack` | Slack |
| `kook` | KOOK |
| `vocechat` | VoceChat |
| `weixin_official_account` | 微信公众号 |
| `weixin_oc` | 个人微信 |
| `satori` | Satori 协议 |
| `misskey` | Misskey |
| `line` | LINE |
| `matrix` | Matrix |
| `mattermost` | Mattermost |
| `webchat` | WebChat（AstrBot 内置聊天） |

#### 声明 AstrBot 版本范围

你可以在 `metadata.yaml` 中新增 `astrbot_version` 字段，声明插件要求的 AstrBot 版本范围。格式与 `pyproject.toml` 依赖版本约束一致（PEP 440），且不要加 `v` 前缀。

```yaml
astrbot_version: ">=4.16,<5"
```

可选示例：

- `>=4.17.0`
- `>=4.16,<5`
- `~=4.17`

如果你只想声明最低版本，可以直接写：

- `>=4.17.0`

当当前 AstrBot 版本不满足该范围时，插件会被阻止加载并提示版本不兼容。
在 WebUI 安装插件时，你可以选择“无视警告，继续安装”来跳过这个检查。

不确定某个接口是从哪个版本引入的？可查阅[插件 API 与版本速查](./guides/api-reference.md)。

#### 推荐的插件市场分类

在插件根目录的 `metadata.yaml` 中，可以用可选的 `category` 字段指定插件的市场分类。按插件的主要用途选择一个分类 ID。例如，提供通用工具的插件可以这样填写：

```yaml
category: utility
```

市场索引收录这个值后，用户就可以按相应分类找到你的插件。[市场源分类格式](../plugin-market/2026-11-25.md#_4-1-市场分类)

| ID | 中文名称 | 适用插件 |
| --- | --- | --- |
| `utility` | 实用工具 | 通用小工具、生活信息查询 |
| `ai_context` | AI 对话 | 与修改模型上下文、对话有关的插件，如知识库、长期记忆、主动回复等。 |
| `entertainment` | 娱乐 | 泛娱乐、群内小游戏 |
| `game` | 游戏 | 连接外部游戏 |
| `media` | 媒体 | 图片、音频、视频的处理与生成 |
| `productivity` | 效率 | 待办、日程、笔记、个人工作流 |
| `integration` | 外部集成 | 第三方平台或服务集成 |
| `platform_adapter` | 平台适配器 | 接入消息平台或协议 |
| `provider_adapter` | 提供商适配器 | 接入模型、语音或向量服务 |
| `other` | 其他 | 市场源主动归入其他类的插件 |

### 设置插件 Logo

可以在插件目录下添加 `logo.png` 文件作为插件的 Logo。请保持长宽比为 1:1，推荐尺寸为 256x256。

![插件 logo 示例](https://files.astrbot.app/docs/source/images/plugin/plugin_logo.png)

### 调试插件

AstrBot 采用在运行时注入插件的机制。因此，在调试插件时，需要启动 AstrBot 本体。

您可以使用 AstrBot 的热重载功能简化开发流程。

插件的代码修改后，在 AstrBot WebUI 的 `插件` 页找到自己的插件，点击插件卡片上的刷新图标（`重载插件`）。

如果插件加载失败，在 `已安装` 页面找到标记为 `加载失败` 的插件卡片。修复后点击卡片上的刷新图标重载插件。

### 声明 AstrBot 插件依赖

如果插件依赖另一个 AstrBot 插件，在 `metadata.yaml` 的 `dependencies` 下声明。键使用提供方元数据中的 `author/name`，值使用加引号的 PEP 440 版本范围。

```yaml
dependencies:
  zhangsan/astrbot_plugin_foo: ">=1,<2"
```

加载消费方之前，先安装并启用它依赖的插件。AstrBot 会先初始化提供方，遇到依赖缺失、被禁用、版本不兼容或存在循环时，会拒绝加载消费方。要禁用、卸载提供方或将它替换为不兼容的版本，先禁用正在运行的消费方。

> [!NOTE]
> - `dependencies` 的键在内部会自动转为小写；提供方 `metadata.yaml` 的 `version` 必须是合法的 PEP 440 版本号（如 `"1.2.0"`），否则依赖校验会直接拒绝加载。
> - 与 `astrbot_version` 不同，`dependencies` 的版本匹配默认**不包含**预发布版本（如 `1.0.0a1` / `1.0.0rc1`），如需匹配预发布版本请在范围中显式写出。

### 声明第三方 Python 依赖

如果插件使用第三方 Python 库，请在插件根目录的 `requirements.txt` 中声明依赖。AstrBot 会通过 pip 安装这些依赖。

> `requirements.txt` 的完整格式可以参考 [pip 官方文档](https://pip.pypa.io/en/stable/reference/requirements-file-format/)。

## 开发原则

感谢您为 AstrBot 生态做出贡献，开发插件请遵守以下原则，这也是良好的编程习惯。

- 功能需经过测试。
- 需包含良好的注释。
- 持久化数据请存储于 `data` 目录下，而非插件自身目录，防止更新/重装插件时数据被覆盖。
- 良好的错误处理机制，不要让插件因一个错误而崩溃。
- 在进行提交前，请使用 [ruff](https://docs.astral.sh/ruff/) 工具格式化您的代码。
- 不要使用 `requests` 库来进行网络请求，可以使用 `aiohttp`, `httpx` 等异步网络请求库。
- 如果是对某个插件进行功能扩增，请优先给那个插件提交 PR 而不是单独再写一个插件（除非原插件作者已经停止维护）。
- 如果直接借鉴了其他项目的设计、功能创意或实现思路，请在 README 中清楚说明灵感来源并附上相关项目链接。
- 如果使用、修改或移植了其他项目的代码或资源，请遵守原项目的开源许可协议，并按协议要求保留版权及许可声明。

## 其他

欢迎加入我们的开发者专用 QQ 群 `1039761811`。
