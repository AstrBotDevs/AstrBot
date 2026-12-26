# MCP

MCP (Model Context Protocol) is an open protocol that connects AI applications to external tools and data services. Think of an MCP server as a collection of tools that an AI can call: the server provides capabilities, while AstrBot connects to it, makes its tools available to the Agent, and uses their results to answer the user.

For example, a paper-search server lets the Agent respond to “Find recent papers about RAG” by actually searching for papers. A calendar server may let it look up appointments. The available actions depend on the server's tools and account permissions. MCP does not automatically grant access to every website or computer.

## Before You Start {#initial-configuration}

- Configure a working chat model that supports tool calling, and use AstrBot's built-in AI execution mode. Support in third-party Agent execution modes depends on their integration.
- Choose an MCP server and read its instructions for the transport, configuration, dependencies, and access token requirements.
- Check that it provides the **tools** you need. This integration primarily makes MCP tools available to the AstrBot Agent.

MCP works alongside [plugins](./plugin.md) and [Skills](./skills.md): plugins extend AstrBot's commands and message handling; MCP connects tools provided by independent services; Skills supply reusable task workflows.

## Choose a Connection Method

Open `Extensions → MCP Servers` in WebUI. The entry previously shown on the standalone tools page is now in the MCP tab of the Extensions workspace.

AstrBot supports these three transports. **If a provider gives you a remote endpoint, start with Streamable HTTP. It does not require a local Node.js or uv installation.**

| Transport | When to use it | What to prepare |
| --- | --- | --- |
| Streamable HTTP | A provider's service or a remotely deployed MCP server | MCP endpoint and optional authentication headers |
| SSE | A remote server using the older SSE transport | SSE endpoint and optional authentication headers |
| stdio | Launching an MCP program in AstrBot's runtime environment | Python, uv, Node.js, or other dependencies required by that server |

Use the transport specified by the server. A regular webpage or REST API URL is not necessarily an MCP endpoint; an SSE endpoint is not interchangeable with a Streamable HTTP endpoint.

### Prepare a stdio Environment

**Install only what your chosen server requires.** Python servers may use `uv` / `uvx`, while Node.js servers often use `npx`. Remote connections do not require installing both.

Install dependencies in **the environment where AstrBot runs**. For a source deployment, use the same account and environment as AstrBot. For Docker, install them inside the container; installing them only on the host is insufficient.

The official Docker image built from the current repository includes Node.js and uv. Older or third-party images may differ. Check first, replacing `astrbot` with your container name:

```bash
docker exec astrbot uv --version
docker exec astrbot node --version
docker exec astrbot npx --version
```

If uv is missing, use `Install pip Package` on `Data & Logs → Logs` to install `uv`, or run:

```bash
docker exec astrbot python -m pip install uv
```

For Node.js in a source deployment, follow the [Node.js download instructions](https://nodejs.org/en/download). For Docker, update to an image with the required dependencies or add them to your Dockerfile. Packages manually installed inside a container may disappear when it is recreated.

If AstrBot cannot find a newly installed command, restart AstrBot to pick up environment changes, or use an absolute executable path in `command`. Escape Windows paths in JSON, for example `C:\\tools\\node.exe`.

## Add Your First MCP Server {#installing-mcp-servers}

1. Open `Extensions → MCP Servers` and click the **+** button at the bottom right.
2. Enter a recognizable **Server Name**, such as `arxiv`. Once saved, the name field is disabled in the edit dialog.
3. Choose **stdio** or **HTTP / SSE**. For **stdio**, enter the executable, add each argument separately, and enter environment variables as one `KEY=value` pair per line. For **HTTP / SSE**, enter the server URL and choose **None** or **Bearer Token**. Enter just the token value. AstrBot detects the HTTP transport for new connections. Additional headers and timeouts are under **Advanced Settings**.
4. Click **Test Connection** to check connectivity and discover tools.
5. Click **Save**. When adding a server, AstrBot checks the connection again and connects it. The list should then show **Connected** and its available tools.

Connecting to external MCP servers may pose security risks. Only connect to MCP servers you trust.

![The Add MCP Server configuration dialog](./images/mcp-config-en.png)

When adding a server, open **Advanced Settings → Import JSON** to fill the form from an existing configuration. It accepts a single server object or the first server in an `mcpServers` wrapper.

### Remote Streamable HTTP Example

This illustrates the configuration format. `example.com` is a placeholder and cannot be used for a real connection test. Use the endpoint and authentication scheme provided by your service:

```json
{
  "transport": "streamable_http",
  "url": "https://example.com/mcp",
  "headers": {
    "Authorization": "Bearer YOUR_TOKEN"
  },
  "timeout": 30,
  "sse_read_timeout": 300
}
```

If authentication is unnecessary, remove `headers` or set it to `{}`. For an SSE server, change `transport` to `sse` and enter its SSE endpoint.

### stdio Example: Search Papers {#an-example}

[arxiv-mcp-server](https://github.com/blazickjp/arxiv-mcp-server) documents a uv-based launch configuration:

```json
{
  "command": "uv",
  "args": [
    "tool",
    "run",
    "arxiv-mcp-server",
    "--storage-path",
    "data/arxiv"
  ]
}
```

The first launch may download dependencies. Follow the server's latest README for current arguments. In Docker, store downloaded papers and other persistent files under your mounted `data` directory, using container paths.

For environment variables, use the JSON `env` object directly. This is a format example; replace the command, package, and variable names with those required by your server:

```json
{
  "command": "uvx",
  "args": ["your-mcp-package"],
  "env": {
    "API_TOKEN": "YOUR_TOKEN",
    "API_URL": "https://example.com"
  }
}
```

`command` identifies an executable, and `args` contains separate arguments rather than a complete shell command. Current versions validate stdio launchers. The older `command: "env"` example and shell wrappers such as `bash -c` are not supported; put environment variables in `env` instead.

> [!NOTE]
> stdio launches a local process in AstrBot's runtime environment. Use trusted servers and configure their permissions as needed. The Agent's local isolation settings do not automatically isolate this MCP server process.

## Let the Agent Use MCP Tools

After connecting, make sure the tools are available to the current conversation:

1. Open **Personas** and edit the persona used by that conversation.
2. Under **Persona Capabilities**, you can select all tools, select specific tools, or select no tools. To configure an MCP server individually, choose **Select specific tools**. Then select the server to include its current and future available tools, or open its cog menu to choose all, specific, or no tools from that server. Save the persona.
3. Make sure the conversation uses that persona and describe the task naturally, for example, “Search for recent multimodal RAG papers and give me their titles and links.”

The default persona uses all available capabilities. Create or edit a custom persona to restrict the selection. Selecting a globally disabled tool in a persona does not enable it again.

AstrBot registers tools as `mcp__<server>__<tool>`, for example `mcp__github__list_issues`. Chinese server names use a stable six-letter namespace derived from the server name. The persona capabilities panel shows selections missing from the current list under **Selected tools currently unavailable**. When editing a persona, click **Remove** to mark an entry for removal or **Undo** to restore it before saving. Select a tool by its full name to use it after a rename.

![Saved tool names in the persona capabilities panel](./images/mcp-saved-persona-en.png)

You can still edit existing personas. In the persona capabilities editor, choose **Preview upgrade** to review the resulting selections by MCP server, plugin, or local source. Verify suggested matches, then choose a source or remove each ambiguous item. The upgrade removes legacy selections with no matching source. Apply the preview to your draft, then save the persona to persist it.

Persona selections and global tool settings are matched by server name and original tool name. If you delete a server and add it again with the same name, matching tools inherit any saved selections and settings that were kept.

Open **Extensions → Handlers → Function Tools** to manage the enabled state and permissions of registered MCP tools. Saved disabled states and permissions with no matching tool appear as **Unregistered**. Click the trash icon on that row and confirm to clear its saved global permission and disabled state. Reapply the settings you need to the tool's full name after an upgrade.

![An MCP tool and unregistered saved entries in Function Tools](./images/mcp-saved-settings-en.png)

If an MCP tool returns structured data instead of plain text, AstrBot automatically converts it for the model to use.

**Connected means the service is reachable; it does not guarantee the model will call a tool.** Tool use depends on the model, persona, task, and tool descriptions. External tools such as MCP searches do not require Computer Use. Configure an [execution environment and permissions](./astrbot-agent-sandbox.md) only when AstrBot itself needs to execute code or access files.

## Manage long-running MCP tasks {#mcp-tasks}

Ask the Agent to use a tool as usual. If the server starts a task, you can keep chatting while AstrBot checks its progress. Run `/mcptask` in the original chat to find your task's local handle. Use that handle in place of `abc123` below.

| Command | What it does |
| --- | --- |
| `/mcptask` or `/mcptask list` | List your tasks in this chat. |
| `/mcptask get abc123` | Check progress, view a pending input request, or read the result or error. |
| `/mcptask update abc123 {"req1":{"action":"accept","content":{"name":"Luca"}}}` | Reply to a pending request. Replace `req1` and `name` with the request ID and field from the server. |
| `/mcptask cancel abc123` | Ask the server to stop the task. The server may finish before cancellation takes effect. |

Only the user who started the task can manage it in the original chat. AstrBot sends the result there if the platform supports proactive messages. In a group, others can see your input and the result. Use a private chat for sensitive work. Handles expire with the task or the MCP connection. Reconnecting the server or restarting AstrBot stops polling but may leave the remote task running.

If a reply times out, check `/mcptask get abc123` before sending it again. Only retry if the server still requests that input. You can also use `get` to read a result when the platform could not deliver the notification.

Over Streamable HTTP with the [2026-07-28 Tasks extension](https://tasks.extensions.modelcontextprotocol.io/specification/2026-07-28/tasks), the server chooses between returning a result immediately and starting a task. AstrBot also supports [2025-11-25 tools requiring task execution](https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/tasks#tool-level-negotiation). These older tasks do not support `/mcptask update`. If the SDK or server lacks the required task capability, AstrBot excludes the tool from the Agent's choices and logs the reason.

## Manage and Sync Servers

- **View tools:** click the available-tool count to see the server's tool names.
- **Edit:** click a server entry, update its form fields, and save.
- **Connect / Disconnect:** use the switch on the right. Its tools become unavailable when disconnected.
- **Delete:** remove the server configuration from AstrBot. This does not uninstall a stdio program or delete a remote service.
- **Sync from ModelScope:** use the sync button at the bottom right. Follow the dialog to obtain a personal access token and synchronize servers. Configure the desired MCP services on ModelScope first.

## Troubleshooting

| Symptom | What to check first |
| --- | --- |
| Invalid JSON | Missing quotes, trailing commas, or explanatory text pasted into the configuration |
| `uv`, `npx`, or `node` not found | Whether the executable is available in AstrBot's environment; Docker users must check inside the container |
| stdio command not allowed | Do not put a whole shell command in `command`; use the supported Python/Node.js/uv launcher and put variables in `env` |
| Remote service returns 401 / 403 | Token validity and the authentication headers required by the provider |
| Docker cannot reach `localhost` | Inside a container, `localhost` means that container. Use a reachable host address; Docker Desktop commonly supports `host.docker.internal` |
| Connected but no tools | Whether the server provides MCP tools and the account has permission; inspect server logs and `Data & Logs → Logs` |
| Tools exist but the Agent does not call them | Model tool-calling support, persona selection, and global tool status; try a task that clearly needs the tool |
| Tool times out | Separate connection delays from slow tool execution. Connection settings belong in MCP JSON; search for the tool-call timeout setting in Config to adjust execution time |

Hide real tokens before sharing configuration, screenshots, or logs. Keep field names visible when troubleshooting.

## Further Reading

- [Official MCP documentation](https://modelcontextprotocol.io/docs/getting-started/intro)
- [Official MCP server examples](https://github.com/modelcontextprotocol/servers)
- [awesome-mcp-servers](https://github.com/punkpeye/awesome-mcp-servers)
- [ModelScope MCP directory](https://www.modelscope.cn/mcp)
