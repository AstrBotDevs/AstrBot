# Deploy AstrBot with Docker

> [!WARNING]
> Docker provides a convenient way to deploy AstrBot on Windows, Mac, and Linux.
>
> This tutorial assumes you have Docker installed in your environment. If not, please refer to the [Docker official documentation](https://docs.docker.com/get-docker/) for installation.

## Deploy with Docker Compose

::: details Deploy AstrBot Only (General Method)

First, clone the AstrBot repository to your local machine:

```bash
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
```

Then, run Compose:

```bash
sudo docker compose up -d
```

> [!TIP]
> If your network environment is in mainland China, the above command will not pull properly. You may need to modify the compose.yml file and replace `image: soulter/astrbot:latest` with `image: m.daocloud.io/docker.io/soulter/astrbot:latest`.
:::

::: details Deploy with Agent Sandbox Environment

Supports native Python code execution, Shell code execution, and other features.

Deployment method:

```bash
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
# Modify the environment variable configuration in the compose-with-shipyard.yml file, such as Shipyard's access token, etc.
docker compose -f compose-with-shipyard.yml up -d
docker pull soulter/shipyard-ship:latest
```

For configuration and usage details, see the [Agent Sandbox Environment](../../use/astrbot-agent-sandbox.md) documentation.
:::


## Deploy with Docker

```bash
mkdir astrbot
cd astrbot
sudo docker run -itd -p 6185:6185 -p 6199:6199 -v $PWD/data:/AstrBot/data -v /etc/localtime:/etc/localtime:ro -v /etc/timezone:/etc/timezone:ro --name astrbot soulter/astrbot:latest
```

> [!TIP]
> If your network environment is in mainland China, the above command will not pull properly. Please use the following command to pull the image:
>
> ```bash
> sudo docker run -itd -p 6185:6185 -p 6199:6199 -v $PWD/data:/AstrBot/data -v /etc/localtime:/etc/localtime:ro -v /etc/timezone:/etc/timezone:ro --name astrbot m.daocloud.io/docker.io/soulter/astrbot:latest
> ```
>
> (Thanks to DaoCloud ❤️)

> No need to add sudo on Windows, same below
> Sync Host Time on Windows (requires WSL2)

```
-v \\wsl.localhost\(your-wsl-os)\etc\timezone:/etc/timezone:ro
-v \\wsl.localhost\(your-wsl-os)\etc\localtime:/etc/localtime:ro
```

View AstrBot logs with the following command:

```bash
sudo docker logs -f astrbot
```


## Deploy via Docker Desktop on Windows

### For Windows CMD

Set `TZ` to the standard IANA time zone format (Region/City). Use `Asia/Shanghai` for China.

```bash
docker run -itd -p 6185:6185 -p 6199:6199 -e TZ=Asia/Shanghai -v "%cd%\data:/AstrBot/data" --name astrbot soulter/astrbot:latest
```
> [!TIP]
> If your network environment is in mainland China, the above command will not pull properly. Please use the following command to pull the image:
>
> ```bash
> docker run -itd -p 6185:6185 -p 6199:6199 -e TZ=Asia/Shanghai -v "%cd%\data:/AstrBot/data" --name astrbot m.daocloud.io/docker.io/soulter/astrbot:latest
> ```
>
> (Thanks to DaoCloud ❤️)

### For PowerShell

Set `TZ` to the standard IANA time zone format (Region/City). Use `Asia/Shanghai` for China.

```powershell
docker run -itd -p 6185:6185 -p 6199:6199 -e TZ=Asia/Shanghai -v "${PWD}\data:/AstrBot/data" --name astrbot soulter/astrbot:latest
```
> [!TIP]
> If your network environment is in mainland China, the above command will not pull properly. Please use the following command to pull the image:
>
> ```powershell
> docker run -itd -p 6185:6185 -p 6199:6199 -e TZ=Asia/Shanghai -v "${PWD}\data:/AstrBot/data" --name astrbot m.daocloud.io/docker.io/soulter/astrbot:latest
> ```
>
> (Thanks to DaoCloud ❤️)

## 🎉 All Done

If everything goes well, you will see logs printed by AstrBot.

If there are no errors, you will see a log message similar to `🌈 Dashboard started, accessible at` with several links. Open one of the links to access the AstrBot dashboard.

> [!TIP]
> Since Docker isolates the network environment, you cannot use `localhost` to access the dashboard.
>
> New users must use the random password printed in the startup logs to log in for the first time. Use the username shown in the logs (usually `astrbot`) and change the password after first login.
>
> If deployed on a cloud server, you need to open ports `6180-6200` and `11451` in the cloud provider's console.

Next, you need to deploy any messaging platform to use AstrBot on that platform.

## Reset the Dashboard Password

If you forget the dashboard password, you can reset it with the built-in AstrBot CLI inside the container:

```bash
sudo docker exec -it astrbot astrbot password
```

The first `astrbot` is the container name; replace it with your actual container name (check with `sudo docker ps`).

Follow the prompt to enter a new password. To also change the username:

```bash
sudo docker exec -it astrbot astrbot password --username <new-username>
```

> [!TIP]
> The new password takes effect after restarting the container: `sudo docker restart astrbot`.

## Configure an HTTP proxy in Docker

Set the HTTP proxy in the WebUI under `Settings → Network → Proxy & Dependency Sources → HTTP Proxy`. AstrBot reaches that address **from inside its own container**, so `http://127.0.0.1:7890` points at the AstrBot container itself rather than the host or another container.

If the proxy runs on the host, or in another container with the port published to the host:

- Mac / Windows (Docker Desktop): `http://host.docker.internal:7890`
- Linux: `http://172.17.0.1:7890` (replace `172.17.0.1` with your docker0 gateway if it differs)

If AstrBot and the proxy share a Docker network, use the proxy container name, for example `http://clash:7890`.

Clash-style clients commonly use HTTP on `7890` and SOCKS on `7891`. Use `http://` or `socks5://` to match the protocol. For a host-installed proxy, it must listen on a host interface reachable from Docker, such as `0.0.0.0` or the Docker gateway interface, rather than only `127.0.0.1`; publish the proxy port to the host.


## Accessing the Dashboard Behind a Reverse Proxy (HTTPS / Domain) {#reverse-proxy}

When the dashboard is exposed through a reverse proxy such as Nginx (domain + HTTPS), make the proxy forward the real client IP to AstrBot. Otherwise AstrBot sees the proxy address and every visitor shares one login rate-limit bucket — a single client retrying logins can make everyone else (including you) unable to log in.

This Nginx example assumes you already have a TLS certificate. Replace the domain name and the paths to the certificate chain and private key:

```nginx
server {
    listen 443 ssl;
    server_name astrbot.example.com;
    ssl_certificate /etc/letsencrypt/live/astrbot.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/astrbot.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:6185;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
    }
}
```

"Trust Proxy Headers" is disabled by default and "Trusted Proxy Networks" starts as an empty list; loopback, private ranges and IPv6 ULA are not trusted implicitly. With host Nginx + Docker, enable "Trust Proxy Headers" under **System Settings → Security** and add the peer address the container sees to "Trusted Proxy Networks" (on Docker's default bridge this is usually `172.17.0.1/32`; use the address you actually see — when the port is published to `127.0.0.1` only, the host proxy normally reaches the container through the bridge gateway).

Publishing the container port on loopback only prevents clients from bypassing the proxy:

```bash
docker run -itd -p 127.0.0.1:6185:6185 ...
```

> [!WARNING]
> - If the dashboard port is exposed directly to clients (for example `-p 6185:6185` without source restrictions), keep "Trust Proxy Headers" disabled;
> - The same applies when the dashboard is reached through L4 port forwarders such as Docker Desktop, rootless Docker or WSL2 (they pass request headers through unchanged) — keep it disabled;
> - List only the actual reverse proxy addresses in "Trusted Proxy Networks"; do not add loopback, private ranges or `0.0.0.0/0` as a whole;
> - With multiple proxy layers (e.g. Cloudflare proxied → Nginx), every trusted hop has to be covered by the trusted networks. See [WebUI docs → Accessing Behind a Reverse Proxy](../../use/webui.md#reverse-proxy).
