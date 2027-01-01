<!-- #region reply -->
<span id="回复文本和图片"></span>

## 回复文本和图片 {#reply}

把 `menu.png` 放在[最小实例](./simple.md)的 `main.py` 旁边，替换 `main.py` 并重载插件。发送 `/menu`，插件会按顺序把文字和图片组合成一条回复。如果找不到图片，则只回复文字。
<!-- #endregion reply -->

<!-- #region proactive -->
<span id="即时回复和主动发送"></span>

## 即时回复和主动发送 {#proactive}

发送 `/notifytest` 测试两种发送方式。第一条消息通过当前事件立即发出。第二条消息只需要目标会话地址，适合用于定时提醒。部分平台限制主动发送。
<!-- #endregion proactive -->

<!-- #region media -->
<span id="富媒体消息"></span>

## 富媒体消息 {#media}

一条消息可以包含多个消息段。以下示例在处理器中提及发送者，再发送文字和图片。请换成实际可访问的资源地址和路径。各平台对文件大小和格式的限制不同。
<!-- #endregion media -->

<!-- #region buttons -->
<span id="交互按钮"></span>

## 交互按钮 {#buttons}

发送 `/buttons`，点击确认按钮会触发插件的回调，点击文档按钮会打开链接。用 `ActionRow` 把多个 `Button` 放在同一行。

| 支持方式 | 平台 |
| --- | --- |
| 回调按钮和链接按钮 | QQ 官方机器人、Telegram、飞书（Lark）、钉钉、Discord、Slack、LINE、KOOK、Satori、企业微信（含微信客服）、企业微信 AI Bot、WebChat |
| 回调按钮，URL 动作显示为普通链接 | Mattermost |
| 文字或链接回退，不触发按钮回调 | OneBot v11（aiocqhttp）、Misskey、微信公众号、微信个人号（weixin_oc） |

Satori 的按钮支持取决于所连接的平台和客户端。Mattermost 的回调按钮需要配置可由 Mattermost 服务访问的回调地址。对于使用文字回退的平台，建议设置 `fallback_text`，说明可用的文字指令。
<!-- #endregion buttons -->

<!-- #region behavior -->
- `action_timeout` 是这一行回调按钮的有效期，单位为秒，必须是有限正数。默认 `None`，表示不限时。从这行按钮首次渲染发送时开始计时，同一行共享截止时间。
- 截止时间会随回调数据持久化，重启不会重置。到期后的点击会提示“按钮已过期，请重新发起操作。 / This button has expired. Please start again.”，不会执行插件处理器。Telegram 使用弹窗，Discord 和 Slack 使用仅点击者可见的回复，其余平台通过消息回复（企业微信 AI Bot 更新卡片）。重复点击仍会提示。已经受理的操作可以继续执行，按钮可能仍显示在原消息中。

回调数据必须能表示为 JSON。点击后通过 `event.get_button_interaction()` 读取 `interaction.data`，`interaction.action_id` 对应按钮 ID。建议给 ID 加插件名前缀。链接按钮只打开 URL，不触发回调，也不受 `action_timeout` 限制。

需要在 WebChat 中展示可更新的自定义卡片时，参见[消息交互组件](./plugin-views/chat-message.md)。
<!-- #endregion behavior -->

<!-- #region video -->
<span id="发送视频消息"></span>

## 发送视频消息 {#video}

把以下方法加入插件类，并将示例 URL 换成视频直链。
<!-- #endregion video -->

<!-- #region forward -->
![发送视频消息](https://files.astrbot.app/docs/source/images/plugin/db93a2bb-671c-4332-b8ba-9a91c35623c2.png)

<span id="发送群合并转发消息"></span>

## 发送群合并转发消息 {#forward}

OneBot v11 支持把多个节点合并成一条转发消息。每个 `Node` 描述一名发送者和一条消息链。下面的方法演示如何构造一个节点。
<!-- #endregion forward -->
