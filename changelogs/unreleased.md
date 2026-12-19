# Unreleased

### ChatUI voice input / ChatUI 语音输入

- ChatUI 输入框的两个语音按钮合成一个：点发送按钮旁的麦克风直接「转成文字」，旁边的 ˄ 打开菜单，可选「转成文字」或「发送语音」。没有语音转文字模型时，点麦克风会打开菜单，「转成文字」一行写明原因并可直接去配置。录音时同一位置变成取消按钮，也可以按 Esc 取消；在聊天页任何位置按住 Ctrl+B 约半秒即开始录音、松开发送（以前要先点一下输入框），小箭头的提示里写明了这个快捷键（macOS 上是 Control+B）。
- The two ChatUI voice buttons become one: the mic next to send starts **Dictate text** right away, and the ˄ beside it opens a menu with **Dictate text** and **Send audio**. Without a speech-to-text model, the mic opens that menu, where **Dictate text** says why and links to the settings. While recording, the same spot cancels, and so does Esc; holding Ctrl+B for about half a second now records anywhere on the chat page, not only in the input box, and the caret's tooltip mentions it (Control+B on macOS).
