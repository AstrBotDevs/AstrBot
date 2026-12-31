"""Fallback reply translations owned by the AstrBot plugin."""

MESSAGES = {
    "zh-CN": {
        "empty_mention": "想要问什么呢？😄",
        "empty_mention_prompt": (
            "注意，你正在社交媒体上中与用户进行聊天，用户只是通过@来唤醒你，但并未在这条消息中输入内容，他可能会在接下来一条发送他想发送的内容。"
            "你友好地询问用户想要聊些什么或者需要什么帮助，回复要符合人设，不要太过机械化。"
            "请注意，你仅需要输出要回复用户的内容，不要输出其他任何东西"
        ),
        "error": "发生错误，请联系管理员: {detail}",
    },
    "en-US": {
        "empty_mention": "What would you like to ask? 😄",
        "empty_mention_prompt": (
            "Note: You are chatting with a user on social media. The user just mentioned or called your name without typing a message yet, "
            "and will probably send their actual message next. "
            "Greet them warmly in character and ask what they would like to talk about or need help with, keeping it natural and not robotic. "
            "Output only your reply to the user and nothing else."
        ),
        "error": "An error occurred. Please contact an administrator: {detail}",
    },
}
