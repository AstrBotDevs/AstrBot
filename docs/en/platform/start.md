# Messaging Platforms

AstrBot supports integration with many mainstream instant messaging platforms, so you can use AstrBot on the IM platform your team already uses.

In WebUI, click **Platforms** in the left sidebar to open the messaging platform integration page.
Then click **Add Adapter** above the bot list, choose the platform you want to connect, and follow the platform-specific guide in the left sidebar of this documentation.

To edit an existing bot, select it in the list, update **Connection settings**, and click **Save changes**. Use **Conversation configuration** to choose its default configuration profile or bind profiles to specific conversations. Connection status appears in the bot list; detailed logs are under **Data & Logs → Logs**.

## Delete a bot and its associated data

Click the delete button in the bot list, then choose which data to remove in the confirmation dialog. Hover over or click the information icon next to an option to see what it removes.

![Choose associated data when deleting a bot](../use/images/platform-delete-en.png)

- **Custom rules, Preferences, Configuration routes, and Future tasks** are selected by default. Preferences include the selected conversation, session variables, external service conversation IDs, adapter delivery mappings, and this bot's members in custom session groups. The groups themselves are kept.
- **AI conversations, Message history, Trace logs, and Usage statistics** are kept by default. Select them individually or use **Select all** in the history section.
- AI conversations contain model context; message history contains platform messages. Removing message history also removes the associated session names, aliases, and sender names. Trace logs refer to the local Trace store. Usage statistics removes this bot’s model-call, token and response-timing records; message totals aggregated by adapter type are kept.

Selected data is permanently deleted. Shared configuration profiles, personas, knowledge bases, model providers, attachments, and plugin-managed data are kept. Only routing rules whose platform part exactly matches this bot's ID are removed; cross-platform wildcard rules are preserved. Selecting future tasks cancels this bot's schedules and deletes their records.

Canceling and reopening the dialog restores the default selections. If deletion fails, some selected data may already have been removed; the bot configuration is retained so you can check the logs and retry.

## Message queue and concurrency control

At the bottom of the WebUI sidebar, open **System Settings → General → Message Queue and Concurrency Control**. Wait for the changes to save automatically, then restart AstrBot. These settings are stored under `message_ingress` in `data/cmd_config.json` and apply to all bots and profiles.

**Enable message queue and concurrency control** (`message_ingress.enabled`) is off by default. Turn it on to configure the four settings below. Turning it off hides and disables them while preserving their values. Each profile's [session rate limits](#session-rate-limits) still apply.

| Setting | Default | Description |
| --- | ---: | --- |
| Queue capacity `queue_capacity` | 512 | Messages waiting to start and messages paused by a rate limit share this capacity. |
| Global concurrency limit `max_in_flight` | 64 | Maximum number of messages all bots can process at once. |
| Per-bot concurrency limit `max_in_flight_per_platform` | 16 | Maximum number of messages one bot instance can process at once. Other bots can still use any free global slots. |
| Maximum queue wait (seconds) `queue_ttl` | 180 | Only the wait before a message first enters the pipeline counts. Later pauses for rate limiting are excluded. Set to `0` to disable only queue expiration. |

Queue capacity and both concurrency limits must be at least 1. AstrBot drops new ordinary messages when the queue is full. If queue expiration is enabled, AstrBot also drops ordinary messages that have reached the time limit when they first leave the queue. In either case, WebChat returns an error and closes the response stream.

With tracing enabled, open **Data & Logs → Trace** to check the bot instance, queue wait time and depth, global and per-instance concurrency, processing time, and overload reasons. Pending messages stay in memory. Stopping a bot or shutting down AstrBot cancels its pending work.

### Session rate limits

Open **Config**, select a profile, then go to **Platforms & Messages → Rate Limiting**. Set the time window, message count, and strategy, then click **Save Configuration**. By default, each session can process up to 30 messages in any 60-second window. Set the count to 0 to disable rate limiting. Only messages that pass the wake, whitelist, and session status checks reach the rate limiter.

- **Wait (`stall`)** is the default. AstrBot releases the processing slot and resumes the message when both the session's rate limit and the concurrency limits allow it. AstrBot drops the message if there is no room to wait.
- **Drop (`discard`)** discards excess messages immediately.

For example, after group A uses its 30-message allowance, its 31st message waits. Group B on the same bot can use the slot that group A released.

With queue and concurrency control enabled, a session can pause up to half the shared queue capacity, rounded down with a minimum of 1 message. The default capacity of 512 allows up to 256 paused messages per session. AstrBot drops messages above this limit.

Agent wakeups, interactive buttons, WebChat view actions, and Discord slash commands bypass chat expiration and `stall` waiting. With global controls enabled, up to `queue_capacity` asynchronous calls can wait to submit these events. Additional submissions fail and AstrBot logs the reason.

An empty mention can also wait for a follow-up without occupying a processing slot. With global controls enabled, AstrBot allows up to `queue_capacity` such waits and logs any additional requests it rejects.
