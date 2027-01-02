# Agent Sandbox Environment

## What is this?

AstrBot provides persistent workspace files and an optional execution environment to Core tasks and registered agent runtimes. The built-in agent uses both services. Other runtimes choose which services to use. Switching runtimes keeps the workspace files and gives each runtime its own execution session.

Agent Computer Use currently supports two runtime environments:

- **Local environment**: AstrBot Agent executes code and file operations **directly in the environment running AstrBot**, accessing its files and commands. Using `Seatbelt` on macOS or `bubblewrap (bwrap)` on Linux, AstrBot can provide **restricted file access and code execution**, limiting file access scope and network permissions for different bot users to improve the security of the local environment.
- **Third-party sandbox environment**: AstrBot Agent executes code and file operations in a **separate environment**, avoiding direct access to files and commands on the host or inside the AstrBot container. This separation can provide stronger isolation, with file access, networking, and isolation between users depending on the sandbox's capabilities and configuration. Third-party sandboxes usually require additional deployment and configuration, as well as more computing resources.

Open **Config → AI → Common Settings → Agent Computer Use** and set **Computer Use Runtime** to **Local machine** or **Third-party sandbox**.

For Local machine, AstrBot attempts to enable isolation in its runtime environment. Availability depends on the operating system, kernel, account permissions, and system security policies. See [Local environment](#local-environment) below.

For Third-party sandbox, also select a **Sandbox Driver** and configure its endpoint, access token, and other settings. See [Third-party sandbox environment](#third-party-sandbox-environment) below.

## Workspace and execution permissions

Open **Config → AI → Common Settings → Agent Computer Use → Workspace and execution permissions**. Set the persistent workspace separately for members and administrators. A workspace belongs to a message origin (UMO), which can represent a private chat or a group. WebChat projects keep their configured shared or custom folders.

| Persistent workspace | Tools on the persistent directory | Can run code |
| --- | --- | --- |
| Off | None | No |
| Read only | Read and search | No |
| Read and write | Read, search, edit and write | Only with a separate execution grant |

Select **No environment** to work with persistent files alone. Local commands start in the workspace. An unmounted sandbox uses its own directory for all file tools, even if the same filename exists locally. Neo Cargo is separate. Explicit transfers are still possible. Changes do not sync automatically.

Upgrading preserves previous Local file limits. Profiles with no environment or only a remote sandbox start with persistent access off. To resume execution, select **Read and write**, then enable **Allow code execution** for the selected environment. Check the sandbox administrator requirement too. Only grant write access to roles that should be able to change persistent files.

Lowering access blocks new operations, including further input to running commands. Existing jobs may continue writing until they finish or time out. A new conversation keeps the same execution session for the same runtime and UMO. Switching the primary agent runtime retires its old session and may interrupt jobs. Files remain in the workspace. Legacy Shipyard cannot confirm that remote processes stopped.

For origins that cannot be mapped unambiguously to an old directory, AstrBot uses a new directory with a digest of the full UMO. Existing files stay in their old location. Verify ownership before moving them.

## Local environment {#local-environment}

Open **Config → AI → Common Settings → Agent Computer Use** and set **Computer Use Runtime** to **Local machine** (`local`).

AstrBot gives the Agent a set of tools, including Shell, Python, and filesystem tools, to access the local environment.

> [!NOTE]
> If AstrBot runs in Docker, the local environment is the Linux environment inside the AstrBot container, rather than the Docker host. File and network access remain subject to the container's configuration.

In **Workspace and execution permissions**, select the role, set **Persistent workspace** to **Read and write**, then choose **Workspace** under **File access scope** to limit local access. Leave code execution off if the role only needs files.

Enabling **Allow code execution** gives the Agent the `astrbot_execute_shell` and `astrbot_execute_python` tools to execute Shell commands and Python code in the local environment.

Under **Shell commands**, select **Blocklist** or **Allowlist** for each role, click **Edit**, then confirm and save the profile. The lists are stored separately. The default blocklist matches text patterns without regard to case. An empty blocklist blocks nothing. The allowlist requires an exact, case-sensitive match of the entire command line. An empty allowlist blocks everything. Select **Unrestricted** to turn off filtering.

If the mode or active list is invalid, AstrBot identifies the affected role and uses the default blocklist. If an inactive list is invalid, click **Edit** in the warning to correct it without switching modes, then save the profile.

This check helps prevent mistakes when starting local shell commands. It does not cover Python, actions inside scripts, or input to existing sessions. Use a restricted workspace or an external sandbox for isolation.

Enabling **Allow network during execution** permits network access during Shell/Python execution. Otherwise, network access during execution is restricted.

> [!TIP]
> This network setting controls whether Shell/Python can access the network through commands such as `curl` or `wget`. It does not control the [Web Search](./websearch.md) feature.

**File access scope** has three options: **Disabled**, **Workspace**, and **Entire environment**:

- **Disabled**: The Agent can only use the persistent workspace as authorized above. Local code execution is disabled.
- **Workspace**: Filesystem tools are limited to the following directories. Read-only workspace access blocks writes in all of them.
  - Workspace directory, under `data/workspaces/<normalized_umo>/`: **read/write**. ChatUI projects can also use a shared project workspace or a custom workspace.
  - AstrBot temporary directory, `data/temp/`: **read/write**.
  - Tool temporary directory, `<system temporary directory>/.astrbot/`: **read/write**.
  - Installed Agent skills, `data/skills/`: **read-only for members; read/write for administrators**.
  - Plugin-provided skills, `data/plugins/<plugin_name>/skills/`: **read-only**.
  - Built-in plugin skills, `<AstrBot source or installation directory>/astrbot/builtin_stars/<plugin_name>/skills/`: **read-only**.
- **Entire environment**: The Agent can access files throughout the local environment, subject to the permissions of the account running AstrBot.

AstrBot provides `astrbot_file_read_tool`, `astrbot_file_write_tool`, `astrbot_file_edit_tool`, and `astrbot_grep_tool` for file reading, writing, editing, and content searching, respectively. When restricted code execution is enabled, the isolation backend also exposes the system tools, libraries, and Python runtime needed to execute code.

> [!IMPORTANT]
> **File access scope** applies only to AstrBot's built-in local file and code-execution tools. Plugin and MCP tools can access files according to the permissions of the environment where they run:
>
> - **Plugins:** After the per-tool permission check, AstrBot calls the plugin's `@filter.llm_tool` handler in AstrBot's Python environment.
> - **Local MCP (stdio):** AstrBot starts the server as a child process in its local environment.
> - **Remote MCP (Streamable HTTP or SSE):** AstrBot connects to an existing server. The tools run in that server's environment, which may be on another machine.
>
> Switching to a **third-party sandbox** isolates only Agent Computer Use tools. It does **not** automatically isolate plugin handlers or MCP servers.
>
> Under **Extensions → Handlers → Function Tools**, disable plugin and MCP tools you do not need and restrict who can use each remaining tool. These permissions control who can call a tool, not which files it can access.

New installations use the same default permissions on Windows, Linux, and macOS:

| Role | Execute code | Network during execution | File access |
| --- | --- | --- | --- |
| Member | No | No | Workspace |
| Administrator | No | No | Entire environment |

Both roles start with persistent workspace access off. The file access scope takes effect once workspace access is enabled.

The permission matrix applies these dependencies:

- When **Allow code execution** is unchecked, **Allow network during execution** cannot be checked, because **network permissions only apply during code execution**.
- When **File access scope** is **Disabled**, neither execution nor networking can be enabled, because **code execution and network access require file access**.

Saving configuration succeeds even when Local isolation is unavailable, including selecting **Yes** for computer access on the Overview page. Tools check isolation availability when resolving access. If bubblewrap is missing, the startup probe fails (including timeout or container restrictions), or isolation is unsupported, **execution policies that require isolation fail closed for both members and administrators**:

- Code execution and execution network access are disabled. The saved file scope stays unchanged; workspace access never expands to the entire environment.
- Policies that need no isolation, including workspace files without execution and entire-environment execution with networking, stay effective as configured. Explicitly disabled file access stays disabled.
- Saved permissions are not overwritten. After restoring isolation and restarting AstrBot, tools use the saved execution policy again.
- The permission matrix preserves saved execution checkboxes and marks unavailable execution as **Inactive**. Hover over, focus, or select the **Inactive** badge to see the cause; the permission can still be unchecked. The LLM receives the explanation in rejected Shell, Python, and shell-session tool responses; it is not added to the system prompt. Missing dependencies, unsupported platforms, and startup failures have distinct messages; startup failures include the probe diagnostic.

When isolation is unavailable, the permission matrix keeps all columns visible while reflecting actual availability: workspace code execution is disabled and labeled **Requires isolation**, network control is locked (showing **Always on** when entire-environment execution is active), and a warning banner explains why isolation is unavailable (with an expandable **View diagnostic details** section when a startup probe error is reported); use the operating system and Docker instructions below to configure isolation, or switch to a third-party sandbox.

For example, if an administrator saved workspace-only execution and bubblewrap is missing, the LLM receives this Shell tool response:

```text
error: Local isolation unavailable. Shell execution was blocked. The saved execution restrictions require isolation, but bubblewrap is not installed. Code execution and execution network access are disabled; file access keeps its configured scope (workspace). Saved permissions have not been changed. Ask the administrator to restore isolation and restart AstrBot. Do not bypass this restriction using another tool, command, or runtime.
```

The same rule applies to administrators and members. Role defaults apply only when a role has no saved policy; they never replace an incompatible saved policy.

### macOS users {#local-macos}

Seatbelt is macOS's built-in sandbox mechanism. AstrBot uses `/usr/bin/sandbox-exec` to invoke Seatbelt and restrict the Agent's file access scope and network permissions. macOS normally includes `/usr/bin/sandbox-exec`.

1. On the Mac running AstrBot, check that the system tool exists:

   ```bash
   ls -l /usr/bin/sandbox-exec
   ```

2. Check whether the system permits launching it:

   ```bash
   /usr/bin/sandbox-exec -p '(version 1) (allow default)' /usr/bin/true
   ```

   Exit code `0` means this simple check passed. AstrBot also checks the actual workspace restrictions at startup.

If the system does not provide the tool or its policies prevent using it, switch to a [third-party sandbox environment](#third-party-sandbox-environment).

If AstrBot runs in Docker on a Mac, follow [Docker users](#local-docker) below. The host's Seatbelt is not used directly for processes inside a Linux container.

### Linux users {#local-linux}

[bubblewrap](https://github.com/containers/bubblewrap) is a userspace sandboxing tool for Linux.

AstrBot uses bubblewrap's `--size` option to limit the size of the temporary filesystem `/tmp` inside the sandbox. This option requires bubblewrap **0.7.0 or later**. Check whether bubblewrap is installed, whether the version meets the requirement, and whether it can start:

```bash
command -v bwrap
bwrap --version
bwrap --unshare-all --ro-bind / / --dir /tmp --size 268435456 --tmpfs /tmp --proc /proc --dev /dev /bin/sh -c 'echo "AstrBot is good to go!"'
```

If the command prints `AstrBot is good to go!`, bubblewrap is installed, the version meets the requirement, and it passes this basic startup check.

If bubblewrap is not installed, use your distribution's package manager:

::: code-group

```bash [Debian / Ubuntu]
sudo apt update
sudo apt install bubblewrap
```

```bash [Fedora]
sudo dnf install bubblewrap
```

```bash [Arch Linux]
sudo pacman -S bubblewrap
```

:::

If startup fails:

- **`bwrap` not found**: check that it is installed in the environment running AstrBot and is on the process's startup `PATH`.
- **`Unknown option --size`**: upgrade bubblewrap to **0.7.0 or later**, then repeat the check above.
- **`Operation not permitted` or user namespace errors**: inspect user namespace limits, AppArmor, and other system security policies. Use `sysctl user.max_user_namespaces` to check the namespace limit and `sudo journalctl -k` for relevant kernel logs.
- **AppArmor denial**: follow your distribution's instructions to permit user namespace creation for the actual runtime. Do not disable security policies across the entire machine merely to pass the check.
- **Container deployment**: follow [Docker users](#local-docker). Installing `bwrap` on the host does not install it inside the container.

Restart AstrBot after fixing the environment. Its startup check determines whether Workspace execution and network control are available. When the warning banner disappears and Workspace code execution and **Allow execution network access** can be toggled normally, local isolation has been enabled successfully.

### Docker users {#local-docker}

AstrBot's Docker image runs as a Linux container.

Docker already provides container-level isolation. By default, AstrBot can access files inside the container and mounted volumes, rather than the host's entire filesystem. Network access is also subject to Docker's network configuration. Local isolation uses bubblewrap inside the container to further restrict **workspace file access and network access during execution**. If you only need container and mounted files, you can continue using Entire environment; bwrap is not required for every Computer Use deployment.

Installing bwrap is only one part of the setup. Enabling local isolation inside Docker is **relatively complex**, and **default Docker deployments may not allow it to start**, because host user namespace settings, seccomp, AppArmor, and container permissions also apply. For isolated execution, consider a [third-party sandbox environment](#third-party-sandbox-environment). If you still need local isolation inside the container, consult guidance for your container platform and configure policies such as seccomp to permit the user namespaces required by bwrap.

### Windows users {#local-windows}

Windows 10/11, including Home editions, supports local isolation for file access and code execution.

1. Open **Config → AI → Common Settings → Agent Computer Use** and set **Computer Use Runtime** to **Local machine**.
2. Under **Workspace and execution permissions**, choose **Read and write** under **Persistent workspace** and **Workspace** under **File access scope** for the role that needs to run code.
3. Check **Allow code execution** to let that role run code. Check **Allow execution network access** if the code needs network access. Leave execution unchecked if only file access is needed.
4. Save the configuration and restart AstrBot. If Windows asks for permission during startup, select **Yes** to complete setup. Later startups usually need no further confirmation.

Select **Entire environment** to access files outside the workspace with the AstrBot account’s permissions. Execution networking is always enabled in this scope. Select **Workspace** to control execution network access.

If you see a sandbox setup message or an **Inactive** badge, select the badge or expand **View diagnostic details** to see the cause. If you previously declined the Windows permission prompt, restart AstrBot and approve it to complete setup.

![Windows sandbox initialization prompt](/windows-sandbox/setup-zh.jpg)

On upgrade, a Windows member policy with file access, execution, and networking all disabled is migrated once to **Workspace** file access. This includes manually disabled policies. To keep file access disabled, select **Disabled** and save after upgrading; later restarts preserve that choice.

## Third-party sandbox environment {#third-party-sandbox-environment}

Third-party sandboxes are an optional AstrBot capability. They let the Agent execute code and file operations in a **separate environment**, avoiding direct access to files and commands on the host or inside the AstrBot container. Supported sandbox drivers include:

- **Shipyard Neo**: The currently recommended driver. It consists of Bay, Ship, and Gull, providing the control-plane API, Python/Shell/filesystem capabilities, and browser automation, respectively.
- **CUA**: A Computer Use sandbox runtime that can create Linux, macOS, Windows, Android, and other sandbox types and expose Shell, screenshot, mouse, keyboard, and filesystem interfaces.
- **Shipyard**: The legacy driver, retained for compatibility with existing deployments. Bay provides the control-plane API, and Ship provides Python/Shell/filesystem capabilities.

> [!TIP]
> Third-party sandbox capabilities remain in technical preview. Report problems on [GitHub](https://github.com/AstrBotDevs/AstrBot/issues).

<span id="configuring-astrbot-to-use-the-sandbox-environment"></span>

### Enabling the Sandbox Environment {#enabling-the-sandbox-environment}

1. Open **Config → AI → Common Settings → Agent Computer Use** and set **Computer Use Runtime** to **Third-party sandbox** (`sandbox`).
2. Choose **Shipyard Neo**, **Shipyard**, or **CUA** as the sandbox driver.
3. **Deploy the service using the corresponding instructions below**, then configure its endpoint, token, or image settings.
4. To enable execution, choose **Read and write** for the role under **Persistent workspace**, then check **Allow code execution**. Check **Require Admin Permission for Sandbox** before granting access to members.
5. Click **Save** in the bottom-right corner of the page, then test whether the environment works.

### Performance Requirements {#performance-requirements}

Resource limits depend on the driver and profile; there is no single CPU or memory limit shared by all drivers. A host with at least **4 CPUs and 8 GB of memory** is recommended. Actual resource use depends heavily on the number of bot users, how often they use the feature, and their workloads.

<span id="recommended-use-shipyard-neo"></span>

### Shipyard Neo {#shipyard-neo}

`Shipyard Neo` is now the default driver. It consists of Bay, Ship, and Gull:

- **Bay**: the control-plane API responsible for creating and managing sandboxes
- **Ship**: provides Python / Shell / filesystem capabilities
- **Gull**: provides browser automation capabilities

For `Shipyard Neo`, the workspace root is fixed at `/workspace`. When using filesystem tools in AstrBot, you should pass **paths relative to the workspace root**, for example `reports/result.txt`, not `/workspace/reports/result.txt`.

> [!TIP]
> Browser capability is not available in every `Shipyard Neo` profile. AstrBot only mounts browser-related tools when the selected profile supports the `browser` capability. A typical example is `browser-python`.

#### Deploy Shipyard Neo Separately

If you plan to use `Shipyard Neo` for the long term, it is generally better to **deploy it separately on a machine with more resources**, such as your homelab, a LAN server, or a dedicated cloud host, and then let AstrBot connect to Bay remotely.

The reason is that `Shipyard Neo` can become fairly resource-heavy when browser capability is enabled, because it needs to run a full browser runtime. **On resource-constrained cloud servers**, deploying AstrBot and `Shipyard Neo` on the same machine usually puts significant pressure on CPU and memory, which can negatively affect both stability and overall experience.

A basic deployment flow looks like this:

```bash
git clone https://github.com/AstrBotDevs/shipyard-neo
cd shipyard-neo/deploy/docker
# Modify the key settings in config.yaml, such as security.api_key
docker compose up -d
```

After deployment:

- Bay listens on `http://<your-host>:8114` by default
- In the AstrBot console, choose the `Shipyard Neo` driver
- Set `Shipyard Neo API Endpoint` to the corresponding address, for example `http://<your-host>:8114`
- Set `Shipyard Neo Access Token` to the Bay API key; if AstrBot can access Bay's `credentials.json`, you may also leave it empty and let AstrBot auto-discover it

#### Reference: Full `config.yaml` Example (with Notes)

If you want to customize the deployment parameters of `Shipyard Neo`, you can refer to the complete example below, adapted from [`deploy/docker/config.yaml`](https://github.com/AstrBotDevs/shipyard-neo/blob/main/deploy/docker/config.yaml). It keeps the default structure and adds explanatory notes to make each option easier to understand.

> [!TIP]
> The minimum required change is `security.api_key`. If you are not sure what the other options do, it is usually best to keep the defaults first and only adjust profiles, resource limits, and warm pool settings as needed.

```yaml
# Bay Production Config - Docker Compose (container_network mode)
#
# Bay runs inside Docker and communicates with Ship/Gull containers
# through a shared Docker network.
# In this mode, sandbox containers do not need to expose ports to the host.
#
# At minimum, update:
#   1. security.api_key  — set a strong random secret

server:
  # Bay API listen address
  host: "0.0.0.0"
  # Bay API listen port
  port: 8114

database:
  # SQLite is the default for single-node deployment.
  # For multi-instance / HA deployments, you can switch to PostgreSQL, for example:
  # url: "postgresql+asyncpg://user:pass@db-host:5432/bay"
  url: "sqlite+aiosqlite:///./data/bay.db"
  echo: false

driver:
  # Docker is the default driver
  type: docker

  # Whether to pull images when creating new sandboxes.
  # In production, always is usually recommended so you get the latest images.
  image_pull_policy: always

  docker:
    # Docker Socket endpoint
    socket: "unix:///var/run/docker.sock"

    # When Bay, Ship, and Gull all run in containers,
    # container_network is recommended for direct container-network communication.
    connect_mode: container_network

    # Shared network name; must match the network in docker-compose.yaml
    network: "bay-network"

    # Whether to expose sandbox container ports to the host.
    # Disabling this is generally recommended in production.
    publish_ports: false
    host_port: null

cargo:
  # Cargo storage root path on the Bay side
  root_path: "/var/lib/bay/cargos"
  # Default workspace size limit (MB)
  default_size_limit_mb: 1024
  # Path mounted inside the sandbox. This is AstrBot/Neo's workspace root.
  mount_path: "/workspace"

security:
  # Required: set a strong random secret, for example openssl rand -hex 32
  api_key: "CHANGE-ME"
  # Whether anonymous access is allowed. false is recommended for production.
  allow_anonymous: false

# Proxy environment variable injection for containers.
# When enabled, Bay injects HTTP(S)_PROXY and NO_PROXY into sandbox containers.
proxy:
  enabled: false
  # http_proxy: "http://proxy.example.com:7890"
  # https_proxy: "http://proxy.example.com:7890"
  # no_proxy: "my-internal.service"

# Warm Pool: keep standby sandboxes pre-warmed to reduce cold-start latency.
# When a user creates a sandbox, Bay will first try to claim a pre-warmed instance.
warm_pool:
  enabled: true
  # Number of warmup queue workers
  warmup_queue_workers: 2
  # Maximum warmup queue size
  warmup_queue_max_size: 256
  # Policy when the queue is full
  warmup_queue_drop_policy: "drop_newest"
  # Useful threshold for operational alerts
  warmup_queue_drop_alert_threshold: 50
  # Warm pool maintenance interval (seconds)
  interval_seconds: 30
  # Whether to start warm-pool maintenance when Bay starts
  run_on_startup: true

profiles:
  # ── Standard Python sandbox ────────────────────────
  - id: python-default
    description: "Standard Python sandbox with filesystem and shell access"
    image: "ghcr.io/astrbotdevs/shipyard-neo-ship:latest"
    runtime_type: ship
    runtime_port: 8123
    resources:
      cpus: 1.0
      memory: "1g"
    capabilities:
      - filesystem  # includes upload/download
      - shell
      - python
    # Idle timeout (seconds)
    idle_timeout: 1800
    # Keep 1 warm instance ready
    warm_pool_size: 1
    env: {}
    # Optional profile-level proxy override
    # proxy:
    #   enabled: false

  # ── Data-science sandbox (more resources) ──────────
  - id: python-data
    description: "Data science sandbox with extra CPU and memory"
    image: "ghcr.io/astrbotdevs/shipyard-neo-ship:latest"
    runtime_type: ship
    runtime_port: 8123
    resources:
      cpus: 2.0
      memory: "4g"
    capabilities:
      - filesystem  # includes upload/download
      - shell
      - python
    idle_timeout: 1800
    warm_pool_size: 1
    env: {}

  # ── Browser + Python multi-container sandbox ───────
  - id: browser-python
    description: "Browser automation with Python backend"
    containers:
      - name: ship
        image: "ghcr.io/astrbotdevs/shipyard-neo-ship:latest"
        runtime_type: ship
        runtime_port: 8123
        resources:
          cpus: 1.0
          memory: "1g"
        capabilities:
          - python
          - shell
          - filesystem  # includes upload/download
        # These capabilities are primarily handled by the ship container
        primary_for:
          - filesystem
          - python
          - shell
        env: {}
      - name: browser
        image: "ghcr.io/astrbotdevs/shipyard-neo-gull:latest"
        runtime_type: gull
        runtime_port: 8115
        resources:
          cpus: 1.0
          memory: "2g"
        capabilities:
          - browser
        env: {}
    idle_timeout: 1800
    warm_pool_size: 1

gc:
  # Automatic GC is recommended in production
  enabled: true
  run_on_startup: true
  # GC interval (seconds)
  interval_seconds: 300

  # Must be unique in multi-instance deployments
  instance_id: "bay-prod"

  idle_session:
    enabled: true
  expired_sandbox:
    enabled: true
  orphan_cargo:
    enabled: true
  orphan_container:
    # Recommended in production to clean up leaked containers
    enabled: true
```

A practical way to think about this file:

- **Minimum required change**: `security.api_key`
- **Most commonly adjusted options**: resource limits, `warm_pool_size`, and `idle_timeout` under `profiles`
- **If you need browser capability**: use or customize the `browser-python` profile
- **If you want to reduce cold-start time**: keep `warm_pool.enabled: true` and increase `warm_pool_size` for frequently used profiles
- **If resources are limited**: reduce `warm_pool_size`, or even disable `warm_pool`
- **If outbound proxy access is needed**: configure the top-level `proxy`, or override it per profile

#### About Shipyard Neo Reuse and Persistence

`Shipyard Neo` has several important concepts:

- **Sandbox**: the stable, externally visible resource unit
- **Session**: the actual running container session, which may be stopped or rebuilt
- **Cargo**: the persistent workspace volume mounted at `/workspace`

From AstrBot's perspective, the current implementation caches the sandbox booter by request `session_id`; in the default main-agent flow, this `session_id` usually equals the message-session identifier `unified_msg_origin`. As a result, follow-up requests from the same message session will usually continue using the same Neo sandbox; if the sandbox becomes unavailable, it will be rebuilt automatically.

For more detailed explanations of TTL and persistence behavior, see the later sections on “`Shipyard Neo Sandbox TTL`” and “Data Persistence in the Sandbox Environment”.

#### Configuring Shipyard Neo

If you choose `Shipyard Neo`, the main configuration items are:

- `Shipyard Neo API Endpoint`
  - For a combined deployment, use `http://bay:8114`
  - For a separated deployment, use the actual address, such as `http://<your-host>:8114`
- `Shipyard Neo Access Token`
  - Fill in the Bay API key
  - For an official combined deployment where AstrBot can access Bay's `credentials.json`, you may leave it empty for automatic discovery
- `Shipyard Neo Profile`
  - For example `python-default` or `browser-python`
  - If left empty, AstrBot will try to choose a profile with richer capabilities, preferring one that includes the `browser` capability, and fall back to `python-default` if needed
- `Shipyard Neo Sandbox TTL`
  - The upper lifetime limit of the sandbox, defaulting to 3600 seconds (1 hour)

#### About `Shipyard Neo Sandbox TTL`

In `Shipyard Neo`:

- TTL represents the upper lifetime bound of the sandbox
- The selected profile also defines a separate idle timeout (`idle_timeout`)
- Capability calls from AstrBot usually refresh the idle timeout, rather than directly extending the TTL
- `keepalive` only extends the idle timeout; it does not automatically start a new session and does not extend the TTL

<span id="about-data-persistence-in-the-sandbox-environment"></span>

#### Data persistence {#shipyard-neo-persistence}

The workspace root of `Shipyard Neo` is fixed at `/workspace`.

Persistence is provided by Cargo:

- Filesystem data is stored in Cargo and mounted at `/workspace`
- Even if the underlying Session is stopped or rebuilt, the data in Cargo is usually retained
- For profiles with browser capability, browser state may also be persisted together, for example under `/workspace/.browser/profile/`

<span id="cua-runtime"></span>

### CUA {#cua}

[CUA](https://github.com/trycua/cua) is a sandbox runtime for Computer Use.

The Agent can use the following tools in a CUA sandbox. Actual availability depends on the selected image and runtime:

| Capability | Tool exposed to the Agent | Purpose |
| --- | --- | --- |
| Shell execution | `astrbot_execute_shell` | Execute commands and launch programs |
| Python execution | `astrbot_execute_ipython` | Execute Python code |
| File reading | `astrbot_file_read_tool` | Read files |
| File writing | `astrbot_file_write_tool` | Create or overwrite files |
| File editing | `astrbot_file_edit_tool` | Replace specified text in files |
| File searching | `astrbot_grep_tool` | Search file contents by pattern |
| File upload | `astrbot_upload_file` | Upload files from the environment running AstrBot to the sandbox |
| File download | `astrbot_download_file` | Download files from the sandbox, optionally sending them to the user |
| Desktop screenshot | `astrbot_cua_screenshot` | Capture a screenshot for model inspection or send it to the user |
| Mouse click | `astrbot_cua_mouse_click` | Click at coordinates with a specified mouse button |
| Keyboard input | `astrbot_cua_keyboard_type` | Type text into the currently focused control |

> [!WARNING]
> CUA is optional and is not installed by default with AstrBot. If you select CUA without installing the `cua` package in AstrBot's Python environment, sandbox startup reports the missing dependency.

#### When to choose CUA

Choose CUA when you:

- Need GUI automation, including desktop screenshots, mouse clicks, and keyboard input.
- Need to test behavior across OS images, such as Linux, Windows, and Android.
- Already have a local or cloud CUA runtime deployed.

If you only need a reliable Python/Shell/filesystem sandbox without desktop GUI interaction, prefer Shipyard Neo. It fits AstrBot's workspace, Skills synchronization, and long-running usage more closely.

#### Install CUA dependencies

In the WebUI, open **Data & Logs → Logs**, click **Install Pip Package**, and enter `cua` to install the dependency. You can also install it directly in AstrBot's Python environment:

- For source or virtual-environment deployments:

  ```bash
  pip install cua
  ```

- For AstrBot environments managed with `uv`, run this in the project directory:

  ```bash
  uv pip install cua
  ```

CUA also has requirements specific to its runtime:

- Local Linux containers usually require Docker.
- Local Linux/Windows VMs usually require QEMU or the corresponding CUA runtime.
- macOS VMs usually require the CUA/Lume runtime.
- Cloud CUA requires a CUA API key.

See the [CUA documentation](https://cua.ai/docs) for host requirements, supported images, and local runtime installation.

#### Configure CUA in AstrBot

Open **Config → AI → Common Settings → Agent Computer Use**, then set:

- **Computer Use Runtime**: `sandbox` (Third-party sandbox).
- **Sandbox Driver**: `CUA`.

CUA settings include:

- `CUA Image`: The image to launch, commonly `linux`, `macos`, `windows`, or `android`. Default: `linux`.
- `CUA OS Type`: The image's operating system. Default: `linux`. This determines whether AstrBot can use POSIX Shell fallbacks.
- `CUA Sandbox TTL`: Sandbox lifetime in seconds. Default: `3600`.
- `CUA Telemetry Enabled`: Whether CUA telemetry is enabled. Disabled by default.
- `CUA Local Runtime`: Whether to use the local runtime. Enabled by default. Disable it to use the CUA SDK's cloud runtime.
- `CUA API Key`: The API key for cloud CUA. Only provide it when using the cloud runtime.

A minimal local Linux container configuration is:

```text
Computer Use Runtime = sandbox
Sandbox Driver = CUA
CUA Image = linux
CUA OS Type = linux
CUA Local Runtime = true
CUA Sandbox TTL = 3600
```

For cloud CUA, use:

```text
Computer Use Runtime = sandbox
Sandbox Driver = CUA
CUA Image = linux
CUA OS Type = linux
CUA Local Runtime = false
CUA API Key = <your-cua-api-key>
```

> [!WARNING]
> Do not include the CUA API key in public logs, screenshots, or issues.

#### Notes on using CUA

- The `linux` image is generally suitable for Shell, Python, filesystem, and desktop automation tests.
- Non-POSIX images, such as `windows` and `android`, may not support commands such as `sh`, `cat`, `ls`, `rm`, or `base64`. AstrBot returns explicit errors for fallback operations that require unavailable commands.
- To open a browser or GUI application in the sandbox, use Shell background execution where supported, for example `background=true`, to avoid blocking subsequent tool calls.
- Sending a sandbox file path directly to the user usually does not work. Use AstrBot's sandbox download tool to download the file into AstrBot's temporary directory before sending it.
- CUA and Shipyard Neo have different workspace semantics. Shipyard Neo uses a fixed `/workspace` root; CUA's working directory and paths depend on the image and runtime.

<span id="legacy-option-shipyard"></span>

### Shipyard (Legacy) {#shipyard}

The following content describes the older `Shipyard` driver. It is kept for compatibility with existing legacy deployments.

#### Deploying AstrBot and Shipyard with Docker Compose

If you have not deployed AstrBot yet, or want to use the older recommended deployment method with sandbox support, you can still deploy AstrBot with Docker Compose using the following commands:

```bash
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
# Modify the environment variables in compose-with-shipyard.yml, such as the Shipyard access token
docker compose -f compose-with-shipyard.yml up -d
docker pull soulter/shipyard-ship:latest
```

This starts a Docker Compose stack containing the AstrBot main program and the sandbox environment.

#### Deploying Shipyard Separately

If AstrBot is already deployed but the sandbox environment is not, you can deploy Shipyard separately.

```bash
mkdir astrbot-shipyard
cd astrbot-shipyard
wget https://raw.githubusercontent.com/AstrBotDevs/shipyard/refs/heads/main/pkgs/bay/docker-compose.yml -O docker-compose.yml
# Modify the environment variables in docker-compose.yml, such as the Shipyard access token
docker compose -f docker-compose.yml up -d
docker pull soulter/shipyard-ship:latest
```

After successful deployment, Shipyard listens on `http://<your-host>:8156` by default.

> [!TIP]
> If you deploy AstrBot with Docker, you can also place Shipyard on the same Docker network as AstrBot so you do not need to expose Shipyard's port to the host.

#### Configuring Shipyard (Legacy)

If you choose the legacy `Shipyard` driver, the relevant configuration items are:

- `Shipyard API Endpoint`
  - If you use the Docker Compose deployment above, set it to `http://shipyard:8156`
  - If Shipyard is deployed separately, use the corresponding address, such as `http://<your-host>:8156`
- `Shipyard Access Token`
  - Fill in the access token you configured when deploying Shipyard
- `Shipyard Ship Lifetime (seconds)`
  - Defines the lifetime of each sandbox instance, default 3600 seconds (1 hour)
- `Shipyard Ship Session Reuse Limit`
  - Defines the maximum number of sessions that can reuse the same sandbox instance, default 10

#### About `Shipyard Ship Lifetime (seconds)`

The following explanation applies only to the legacy `Shipyard` driver:

The lifetime of a sandbox instance defines the maximum amount of time that instance can exist before being destroyed. This value should be chosen according to your use case and available resources.

- When a new session joins an existing sandbox instance, the instance automatically extends its lifetime to the TTL requested by that session
- When an operation is performed on a sandbox instance, the instance automatically extends its lifetime to the current time plus TTL

#### Data persistence {#shipyard-persistence}

Shipyard allocates a working directory for each session under `/home/<unique session ID>`.

Shipyard automatically mounts the `/home` directory from the sandbox environment to `${PWD}/data/shipyard/ship_mnt_data` on the host. When a sandbox instance is destroyed and a session later requests the sandbox again, Shipyard recreates a new instance and remounts the previously persisted data to preserve continuity.
