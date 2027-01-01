<!-- #region intro -->
`metadata.yaml` 放在插件根目录。AstrBot 用它识别和加载插件，WebUI 和插件市场用它展示插件信息。要让用户修改问候语等选项，请使用[插件配置](./plugin-config.md)。

## 完整示例 {#example}

下面的问候插件提供一个设置页面，并依赖另一个插件。创建第一个插件时，用[开始](../plugin-new.md#plugin-metadata)中的最小示例即可。按需添加字段，尤其是 `dependencies` 和 `views`，它们要求实际安装依赖、提供视图文件。
<!-- #endregion intro -->

<!-- #region fields -->
## 基本信息 {#identity}

以下四个字段都必须是非空字符串。AstrBot 将 `author` 和 `name` 转成小写，组成插件 ID，如 `zhangsan/astrbot_plugin_hello`。发布后请保持这两个字段不变，以免其他插件找不到依赖。

| 字段 | 说明 |
| --- | --- |
| `name` | 插件包名。建议以 `astrbot_plugin_` 开头，使用小写英文字母、数字和下划线。 |
| `author` | 作者或组织的标识。 |
| `version` | 插件自身的版本号。建议使用语义化版本并加引号，如 `"0.1.0"`。 |
| `desc` | 插件功能描述，支持 Markdown。用 YAML 的 `\|` 写多行。兼容旧字段 `description`，同时存在时优先读 `desc`。 |
<!-- #endregion fields -->

<!-- #region reference -->
## 展示信息 {#display}

以下字段均可选。插件名、短描述和描述可以随 WebUI 语言变化，详见[插件国际化](./plugin-i18n.md)。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `display_name` | 字符串 | WebUI 和插件市场中的展示名。 |
| `short_desc` | 字符串 | 市场卡片上的一句话介绍。省略时使用 `desc`。 |
| `repo` | 字符串 | 插件的 GitHub 仓库地址。 |
| `category` | 字符串 | 一个[插件市场分类 ID](#categories)。 |
| `tags` | 字符串列表 | 帮助用户搜索插件的标签。 |
| `social_link` | 字符串 | 作者或项目主页的 HTTPS 地址。 |
| `contributors` | 对象列表 | 按顺序展示的贡献者，每项必填 `name`，可选 `contact.email` 和 `contact.homepage`。没有有效条目时展示 `author`。 |
| `links` | 对象 | 项目链接，可填写 `homepage`、`issues`、`documentation`、`community` 和 `funding`。 |

`links.funding` 中每个赞助平台填写一个 HTTPS 地址，支持 `github`、`afdian`、`open_collective`、`buy_me_a_coffee`、`patreon` 和 `ko_fi`。其他赞助地址放入 `custom` 列表。只填写希望公开的联系方式。

如需添加插件图标，在插件根目录放置正方形的 `logo.png`，建议尺寸为 256 × 256 像素。

![插件图标示例](https://files.astrbot.app/docs/source/images/plugin/plugin_logo.png)

## 支持平台 {#platforms}

`support_platforms` 是可选的适配器 ID 列表。WebUI 在插件页展示这些平台。省略时视为支持所有平台。

```yaml
support_platforms:
  - telegram
  - discord
```

以下 ID 对应 `ADAPTER_NAME_2_TYPE` 的键。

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

## AstrBot 版本范围 {#astrbot-version}

可选的 `astrbot_version` 限定插件适用的 AstrBot Core 版本。使用带引号的 PEP 440 版本范围，不加 `v` 前缀。例如，`">=4.31"` 只指定最低版本，`">=4.31,<5"` 同时指定上限。

```yaml
astrbot_version: ">=4.31,<5"
```

版本不符合要求时，AstrBot 会阻止加载。WebUI 安装时可以选择「无视警告，继续安装」跳过检查。要在代码中读取版本，见[获取当前 AstrBot 版本](./other.md#version)。

## 插件依赖 {#dependencies}

依赖其他 AstrBot 插件时，在 `dependencies` 中将提供方的 `author/name` 映射到带引号的 PEP 440 版本范围。以下示例要求资料插件的版本至少为 1.0，且低于 2.0。

```yaml
dependencies:
  lisi/astrbot_plugin_profile: ">=1,<2"
```

请先安装并启用依赖。AstrBot 会先初始化提供方。如果依赖缺失、已禁用、版本不兼容或存在循环，依赖它的插件就无法加载。禁用、卸载提供方或换成不兼容的版本前，请先禁用依赖它的插件。

第三方 Python 包请按[开始](../plugin-new.md#python-dependencies)中的说明单独声明。调用其他插件的接口见[插件间服务调用](./plugin-services.md)。

## 插件视图 {#views}

可选的 `views` 列表声明插件提供的页面和消息组件。兼容旧字段 `pages`，同时存在时优先读 `views`。

| 字段 | 说明 |
| --- | --- |
| `name` | 必填，插件内唯一，只能含英文字母、数字、下划线和连字符。入口固定为 `views/<name>/index.html`。 |
| `target` | 默认 `plugin_page`（独立页面）。另可选 `chat_message`（消息组件）、`chat_workbench`（消息打开的工作台）或 `chat_workbench_with_launcher`（也可从「＋」打开）。 |
| `title`、`description` | 视图标题和说明，分别最多 200 和 500 个字符。 |
| `icon` | 图标文件相对插件根目录的路径。 |
| `version` | 视图版本，正整数，默认为 `1`。 |
| `actions` | 允许的操作名列表，例如 `["counter:increment"]`。独立页面使用 Web API，不能声明交互操作。 |

上例需要提供 `views/greeting/index.html` 和 `views/greeting/icon.svg`。具体交互方式见[插件可视化视图](./plugin-views/index.md)。

## 插件市场分类 {#categories}

可选的 `category` 表示插件的主要用途。下面是推荐的分类 ID，市场源也可按[插件市场规范](../../plugin-market/2026-11-25.md#_4-1-市场分类)定义自己的分类。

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
<!-- #endregion reference -->
