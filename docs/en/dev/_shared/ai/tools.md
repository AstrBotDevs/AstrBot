<!-- #region intro -->
Register a function as a tool so an agent can call it in a conversation. This example converts miles to kilometers. To give a tool to just one agent, [pass it when creating that agent](./agent.md#build-agent).

## Register a tool with a decorator {#tool-decorator}
<!-- #endregion intro -->

<!-- #region test-tool -->
Reload the plugin, select a model with tool support, and check that the current persona allows the tool. Ask the agent to use a tool to convert 20 miles to kilometers. If the model calls `demo_miles_to_km`, the tool returns `32.18688` to the model for its reply.
<!-- #endregion test-tool -->
