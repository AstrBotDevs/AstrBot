<!-- #region source -->
<span id="识别消息来源"></span>

## 识别消息来源 {#platform}

用下面的代码替换[最小实例](./simple.md)中的 `main.py`，发送 `/platform` 查看适配器类型。一个 AstrBot 实例可以连接多个同类型的机器人。区分它们时要读取平台实例 ID。
<!-- #endregion source -->

<!-- #region plugins -->
<span id="查询已安装插件"></span>

## 查询已安装插件 {#plugins}

用下面的示例替换 `main.py`，发送 `/plugin_count` 查看已启用的插件数量。要调用其他插件的功能，请看[插件间服务调用](./plugin-services.md)。
<!-- #endregion plugins -->
