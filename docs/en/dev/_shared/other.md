<!-- #region source -->
<span id="identify-the-message-source"></span>

## Identify the message source {#platform}

Replace `main.py` in the [minimal example](./simple.md) with this code. Send `/platform` to see the adapter type. One AstrBot installation can run several bots using the same adapter. Use their platform instance IDs to tell them apart.
<!-- #endregion source -->

<!-- #region plugins -->
<span id="inspect-installed-plugins"></span>

## Inspect installed plugins {#plugins}

Replace `main.py` with this example and send `/plugin_count` to count enabled plugins. To call a function provided by another plugin, see [inter-plugin service calls](./plugin-services.md).
<!-- #endregion plugins -->
