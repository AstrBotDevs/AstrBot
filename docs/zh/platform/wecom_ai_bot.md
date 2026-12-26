# 接入企业微信智能机器人平台

企业微信智能机器人是企业微信官方推出的 AI 友好的机器人平台，可在单聊或群聊（企业微信内部群）中直接使用，并且支持流式传输。AstrBot 从 v4.3.5 起支持该平台。

## 支持的基本消息类型

> 版本 v4.15.0。

| 消息类型 | 是否支持接收 | 是否支持发送 | 备注 |
| --- | --- | --- | --- |
| 文本 | 是 | 是 | |
| 图片 | 是 | 是 | 仅限配置了消息推送 Webhook URL。|
| 语音 | 否 | 是 | 仅限配置了消息推送 Webhook URL。|
| 视频 | 否 | 是 | 仅限配置了消息推送 Webhook URL。|
| 文件 | 否 | 是 | 仅限配置了消息推送 Webhook URL。|

主动消息推送：支持。唤醒流程之外的主动消息使用消息推送 Webhook；Agent 唤醒（含未来任务及其后续后台或子代理回合）指定已有企业微信会话时，通过长连接发送到该会话。

## 配置智能机器人

1. 登录到[企业微信后台](https://work.weixin.qq.com/wework_admin)。

2. 在左侧导航栏中，点击 `管理工具`，找到 `智能机器人`，点击进入，然后点击创建机器人。

![管理工具-智能机器人](https://files.astrbot.app/docs/source/images/wecom_ai_bot/image-1.png)

3. 在创建智能机器人页面下方选择连接方式：

   - **长连接模式（默认推荐）**：创建后记下机器人的 `BotID` 和 `Secret`，不需要公网 IP 或回调域名。
   - **API / Webhook 模式**：在页面下方点击 `API模式创建`，填写机器人名称、头像等基本信息，并通过 `随机获取` 生成 `Token` 与 `EncodingAESKey`。生成之后先不要点击创建，接下来先配置 AstrBot。

![创建智能机器人账号](https://files.astrbot.app/docs/source/images/wecom_ai_bot/image.png)

## 配置 AstrBot

1. 进入 AstrBot 的管理面板，点击左侧栏 `机器人`，点击机器人列表上方的 `创建机器人`，选择 `企业微信智能机器人`，进入配置页面。

2. 按在企业微信后台选择的连接方式填写对应配置（ID 可任意填写以区分不同实例，也可以按需设置好友欢迎语）：

   - **长连接模式（默认）**：填入前面获得的 `BotID` 与 `Secret`，点击 `保存` 即可完成连接，不用配置回调地址。
   - **Webhook 模式**：将连接方式切到 Webhook，填入机器人名称、`Token`、`EncodingAESKey`（端口默认 `6198`），建议保持开启 `统一 Webhook 模式`，点击 `保存`。

3. （仅 Webhook 模式）回到企业微信智能机器人创建页面，填写 `URL`：

   - 如果开启了 `统一 Webhook 模式`，点击保存之后，AstrBot 将会自动为你生成唯一的 Webhook 回调链接，你可以在 `数据与日志 → 日志` 中查看，或在 `机器人` 页选中该机器人，点击 `查看 Webhook 链接`，将该链接填入 `URL` 处。

   - 如果没有开启 `统一 Webhook 模式`，填写 `http://IP:port/webhook/wecom-ai-bot`，其中 `IP` 替换为你的 AstrBot 服务器的公网 IP 地址，`port` 替换为上一步填写的端口号。

> 建议有能力的用户自行配置域名和反向代理，将请求转发到 AstrBot 所在服务器的 `6185` 端口（如果开启了统一 Webhook 模式）或配置指定的端口（如果没有开启统一 Webhook 模式），并使用 HTTPS 协议。如果没有域名，也可以使用 [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-apps/install-and-setup/tunnel-guide/)。

4. （仅 Webhook 模式）点击 `创建` 按钮，如果一切无误，将进入智能机器人详情页面。如果报错 `服务没有正确响应，请确认后重试`，请检查 AstrBot 的配置、服务器防火墙端口放行规则等。

![创建智能机器人详情页面](https://files.astrbot.app/docs/source/images/wecom_ai_bot/image-3.png)

5. [可选，推荐] 配置企业微信消息推送 Webhook URL。默认情况下，企业微信智能机器人只能在用户主动发送消息时被动回复消息。如果希望实现机器人主动消息推送功能，可以配置企业微信的消息推送 Webhook URL。只需要在企业微信内部群中，点击群设置 -消息推送，创建一个推送机器人，然后将下方生成的 Webhook URL 填入配置中即可。要求 AstrBot 版本不低于 v4.15.0。企业微信智能机器人之支持图片和文本消息类型，如果配置了该选项，在发送其他类型消息（如视频、音频、文件）时，AstrBot 将会调用消息推送的接口去发送消息。**强烈建议配置该选项以获得更完整的消息类型支持。**

6. [可选，推荐] 企业微信智能机器人只支持对用户的一个消息回复最多一个消息气泡。如果您希望机器人发送更复杂的消息（例如连续发送多条消息、包含图片或文件的消息等），您可打开 「仅使用 Webhook 发送消息」。这将仅使用 Webhook 方式发送消息，绕过企业微信智能机器人的回复限制。**如果您不需要类似企业微信智能机器人那样的打字机效果，强烈建议您打开此选项。**此选项需要您配置第 5 步中的消息推送 Webhook URL。

未来任务或后续后台、子代理唤醒在「投递到」中选择企业微信会话后，会通过长连接向所选私聊或群聊发送文本、Markdown 和按钮卡片。请启用长连接并关闭「仅使用 Webhook 发送消息」；长连接不可用时不会改发到群 Webhook。图片、语音、视频和文件等组件暂不支持通过该方式发送。未指定投递目标的未来任务不会自动投递结果，唤醒流程之外的主动消息仍使用已配置的 Webhook。

## 使用智能机器人

### 将机器人添加到群聊

在企业微信客户端的企业内部群中，点击添加成员，点击智能机器人，找到刚刚创建的智能机器人，点击添加即可。

![点击添加成员](https://files.astrbot.app/docs/source/images/wecom_ai_bot/image-4.png)

![添加成功](https://files.astrbot.app/docs/source/images/wecom_ai_bot/image-5.png)

### 使用机器人

在单聊或群聊中，直接发送消息即可与机器人进行对话。

如果您需要类似实时打字机的效果，请确保在 AstrBot 中开启了 `流式回复` 功能。

![流式回复](https://files.astrbot.app/docs/source/images/wecom_ai_bot/image-6.png)

## 帮助与支持

如您在配置或使用过程中遇到问题，或需要其他企业支持服务，可发送邮件至 [community@astrbot.app](mailto:community@astrbot.app)。
