# FAQ

## Dashboard Related

### Encountering 404 Error When Opening the Dashboard

Download `AstrBot-vxxxxx-dashboard.zip` from the [release](https://github.com/AstrBotDevs/AstrBot/releases) page, extract it, and move it to `AstrBot/data`. If it still doesn't work, try restarting your computer (based on community feedback).

### First Login Account and Random Password

The default WebUI username is `astrbot`. Unless you preset a password during deployment, AstrBot generates a random initial password on first startup. The following log shows an example.

```text
[00:27:40.590] [Core] [INFO] [dashboard.server:523]:
 ✨✨✨
  AstrBot v4.24.3 WebUI is ready

   ➜  Local: http://localhost:6185
   ➜  Initial username: astrbot
   ➜  Initial password: UiYVpZxnW8k22IWqf0ru5pOy
   ➜  Change it after logging in
 ✨✨✨
Set dashboard.host in data/cmd_config.json to enable remote access.
```

Sign in with your instance's initial password, then follow the prompts to [set your administrator username and a new password](./use/webui.md#login-and-first-run-setup).

### Forgot Dashboard Password

If you forgot your AstrBot dashboard password, choose the reset method that matches your deployment method.

#### Docker Deployment

The image ships with the AstrBot CLI, so you can reset the password inside the container:

```bash
sudo docker exec -it astrbot astrbot password
sudo docker restart astrbot # the new password takes effect after a restart
```

The first `astrbot` is the container name; replace it with your actual container name (check with `sudo docker ps`).

To also change the username, add the `--username` option: `sudo docker exec -it astrbot astrbot password --username <new-username>`.

#### uv / pip Package Deployment

Run the following in the AstrBot working directory (the one initialized with `astrbot init`):

```bash
astrbot password
```

To also change the username, add the `--username` option: `astrbot password --username <new-username>`.

Then restart AstrBot for the change to take effect.

#### Other Deployment Methods

For deployments without an available CLI (such as source or panel-based deployments), you can edit the config file directly. Find the `"dashboard"` field in `AstrBot/data/cmd_config.json`, for example:

```json
  "dashboard": {
    "enable": true,
    "username": "astrbot",
    "password": "81e0c3dxxxxxxxxxxx78862e78",
    "pbkdf2_password": "pbkdf2_sha256$600000$1xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
    "password_storage_upgraded": true,
    "password_change_required": true,
    "jwt_secret": "5e1b0280bcxxxxxxxxxxxxxxxxf4a",
    "host": "127.0.0.1",
    "port": 6185,
    "disable_access_log": true,
    "ssl": {
      "enable": false,
      "cert_file": "",
      "key_file": "",
      "ca_certs": ""
    }
  },
```

Delete the `username`, `password`, `pbkdf2_password`, `password_storage_upgraded`, `password_change_required`, and `jwt_secret` fields (with their values), then save.
The segment should look like:

```json
  "dashboard": {
    "enable": true,
    "host": "127.0.0.1",
    "port": 6185,
    "disable_access_log": true,
    "ssl": {
      "enable": false,
      "cert_file": "",
      "key_file": "",
      "ca_certs": ""
    }
  },
```

After restart, AstrBot will automatically generate a random password with the fixed username `astrbot`; check the startup logs.

### Correct Password Cannot Log In After Upgrading AstrBot

If you are sure the dashboard password is correct but still cannot log in after upgrading AstrBot, the old WebUI static files may be incompatible with the newer backend.

Solution:

1. Stop AstrBot.
2. Delete the `dist` folder under AstrBot's `data` directory: `AstrBot/data/dist`.
3. Restart AstrBot.
4. Access the dashboard in your browser. Press `Ctrl+Shift+R` or `Ctrl+F5` (or `Cmd+Shift+R` on macOS) to force refresh the page.

After restart, AstrBot will reload or download WebUI files that match the current version.

## AstrBot Usage Related

### How to Let AstrBot Control My Mac / Windows / Linux Computer?

1. In the AstrBot WebUI, open `Config`, select the profile used by your bot, and go to `AI → Capabilities → Agent Computer Use`. Set `Computer Use Runtime` to `local`. This section requires the built-in AstrBot AI runner.
2. In the same profile, go to `Access Control → Administrators → Administrator IDs` and add your user ID (available through the `/sid` command).
3. Click `Save Configuration` in the bottom-right corner.

> [!TIP]
> For security reasons, when runtime environment is set to `local`, AstrBot only allows AstrBot administrators to use computer capabilities by default.
> You can select `sandbox` for the runtime environment, which allows all users to use computer capabilities (in an isolated sandbox). For more details, see [AstrBot Sandbox Environment](./use/astrbot-agent-sandbox.md)

### Where Is the `data` Directory for AstrBot Installed via the Desktop Client?

By default, the `data` directory is at `.astrbot/data` under your home directory:

- Windows: `C:\Users\<your-username>\.astrbot\data`
- macOS / Linux: `/Users/<your-username>/.astrbot/data` or `/home/<your-username>/.astrbot/data`

### Where Is the `data` Directory for AstrBot Installed via AstrBot Launcher?

If you are using an older version of AstrBot Launcher (PowerShell), the `data` directory is located in the same directory as the Launcher `.bat` script.

If you are using a newer version of AstrBot Launcher (GUI), each instance has its own independent `data` directory; the default path is `instances/<instance-id>/core/data` under the Launcher data directory:

- Windows: `C:\Users\<your-username>\.astrbot_launcher\instances\<instance-id>\core\data`
- macOS / Linux: `/Users/<your-username>/.astrbot_launcher/instances/<instance-id>/core/data` or `/home/<your-username>/.astrbot_launcher/instances/<instance-id>/core/data`

`<instance-id>` is the directory name that the Launcher generates for each instance; you can find it under the `instances` directory. If you changed the data directory in the Launcher settings, replace `.astrbot_launcher` in the paths above with your custom directory while keeping the trailing `instances/<instance-id>/core/data`.

### Bot Cannot Chat in Group Conversations

1. In group chats, to prevent message flooding, the bot will not respond to every monitored message. Please try mentioning (@) the bot or using a wake word to chat, such as the default `/`, for example: `/hello`.

### No Permission to Execute Admin Commands

The built-in commands `/name`, `/provider`, and `/dashboard_update` require admin permission. With `builtin_commands_extension` installed, admin commands also include `/op`, `/deop`, `/persona`, `/llm`, `/model`, `/groupnew`, `/plugin on`, `/plugin off`, and `/plugin get`. By default, anyone can use `/plugin ls` and `/plugin help`.

To add an administrator, get the user's ID with `/sid`. Open **Config**, select your bot's profile, add the ID under **Access Control → Administrators → Administrator IDs**, and click **Save Configuration**.

### Chinese Characters Garbled When Locally Rendering Markdown Images (t2i)

You can customize the font. See details -> [#957](https://github.com/AstrBotDevs/AstrBot/issues/957#issuecomment-2749981802)

Recommended font: [Maple Mono](https://github.com/subframe7536/maple-font).

### Cannot Parse API Returned Completion & LLM Returns `<empty content>`

This is because the provider's API returned empty text. Try the following steps:

1. Check if the API key is still valid
2. Check if the API call limit or quota has been reached
3. Check network connection
4. Try `/reset`
5. Lower the maximum conversation count setting
6. Switch to another model from the same provider / a different provider

## Plugin Related

### Cannot Install Plugin

1. Plugins are installed via GitHub. Access to GitHub from mainland China can indeed be unstable. Configure and save a proxy under `Settings → Network → Proxy & Dependency Sources → HTTP Proxy`. You can also set a `GitHub Proxy Address` on the same page, or download the plugin archive and install it from the Plugins page.

### Error `No module named 'xxx'` After Installing Plugin

![image](https://files.astrbot.app/docs/source/images/faq/image.png)

This is because the plugin's dependencies were not installed properly. Normally, AstrBot automatically installs plugin dependencies after installing the plugin, but installation may fail in the following situations:

1. Network issues preventing dependency downloads
2. Plugin author did not include a `requirements.txt` file
3. Python version incompatibility

Solution:

Based on the error message, refer to the plugin's README to manually install dependencies. You can install dependencies in the AstrBot WebUI under `Data & Logs → Logs → Install pip Package`.

Enter the package name in the dialog, optionally specify a PyPI repository URL, and click `Install`.

If you find that the plugin author did not include a `requirements.txt` file, please submit an issue in the plugin repository to remind the author to add it.

## OneBot v11 Connection Issues

### I followed the guide, why can't the protocol implementation connect to AstrBot?

1. If **both** AstrBot and the OneBot v11 implementation are deployed with Docker, try running:

```bash
sudo docker network create newnet           # create a shared network
sudo docker network connect newnet astrbot
sudo docker network connect newnet onebot11inst   # connect both containers
sudo docker restart astrbot
sudo docker restart onebot11inst                  # restart both containers
```

If that succeeds without errors, open your protocol implementation's WebUI network settings and change `ws://127.0.0.1:6199/ws` to `ws://astrbot:6199/ws`.

2. If only the protocol implementation is deployed in Docker, change `ws://127.0.0.1:6199/ws` in its WebUI network settings to `ws://<host-IP>:6199/ws`.
3. If neither is deployed in Docker, change `ws://127.0.0.1:6199/ws` in its WebUI network settings to `ws://localhost:6199/ws` or `ws://127.0.0.1:6199/ws`.
