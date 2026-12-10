
# 接入 Telegram

## 支持的基本消息类型

> 版本 v4.15.0。

| 消息类型 | 是否支持接收 | 是否支持发送 | 备注 |
| --- | --- | --- | --- |
| 文本 | 是 | 是 | |
| 图片 | 是 | 是 | 接收贴纸时按图片处理；动态/视频贴纸使用静态缩略图，并附带对应 emoji 文本 |
| 语音 | 是 | 是 | 接收语音消息与音频文件时会自动转为 WAV |
| 视频 | 是 | 是 | 支持接收圆形视频留言（video note） |
| 文件 | 是 | 是 | |

同一媒体组（相册）内在防抖窗口内到达的多条媒体消息会被聚合处理；当发送者未设置用户名时，会回退使用显示名称。

主动消息推送：支持。

## 1. 创建 Telegram Bot

首先，打开 Telegram，搜索 `BotFather`，点击 `Start`，然后发送 `/newbot`，按照提示输入你的机器人名字和用户名。

创建成功后，`BotFather` 会给你一个 `token`，请妥善保存。

如果需要在群聊中使用，需要关闭Bot的 [Privacy mode](https://core.telegram.org/bots/features#privacy-mode)，对 `BotFather` 发送  `/setprivacy` 命令，然后选择bot， 再选择 `Disable`。

## 2. 配置 AstrBot

1. 进入 AstrBot 的管理面板
2. 点击左边栏 `机器人`
3. 点击机器人列表上方的 `创建机器人`
4. 选择 `telegram`

弹出的配置项填写：

- ID(id)：随意填写，用于区分不同的消息平台实例。
- 启用(enable): 勾选。
- Bot Token: 你的 Telegram 机器人的 `token`。

以下可选配置可根据实际需求调整：

- Start 命令回复（`start_message`）：用户向机器人发送 `/start` 时的回复内容，默认为 `Hello, I'm AstrBot!`。
- API 地址（`telegram_api_base_url`）与文件 API 地址（`telegram_file_base_url`）：分别默认为 `https://api.telegram.org/bot` 与 `https://api.telegram.org/file/bot`，使用自建 Bot API 服务或反向代理时可修改。
- 命令注册（`telegram_command_register`，默认开启）、命令自动刷新（`telegram_command_auto_refresh`，默认开启，仅在开启命令注册时生效）与命令自动刷新间隔（`telegram_command_register_interval`，默认 `300` 秒）：控制是否自动同步并定期刷新 Telegram 机器人指令菜单。
- 轮询重启延迟（`telegram_polling_restart_delay`，默认 `5.0` 秒，下限为 `0.1` 秒）：轮询意外结束后尝试重启前的等待时间。

请确保你的网络环境可以访问 Telegram。你可能需要使用 `设置 → 网络 → 代理与依赖源 → HTTP 代理` 来设置代理。

## 流式输出

Telegram 平台支持流式输出。需要进入 `配置文件`，选择 Telegram 机器人使用的配置文件，在 `AI → 通用设置 → 消息处理` 中开启 `流式输出`，再点击 `保存配置`。

### 私聊流式输出

在私聊中，AstrBot 使用 Telegram Bot API v9.3 新增的 `sendMessageDraft` API 实现流式输出。这种方式会在私聊界面展示一个「正在输入」的草稿预览动画，体验更接近「打字机」效果，且避免了传统方案的消息闪烁、推送通知干扰和 API 编辑频率限制等问题。

### 群聊流式输出

在群聊中，由于 `sendMessageDraft` API 仅支持私聊，AstrBot 会自动回退到传统的 `send_message` + `edit_message_text` 方案。

:::warning
`sendMessageDraft` 功能需要 `python-telegram-bot>=22.6`。
:::
