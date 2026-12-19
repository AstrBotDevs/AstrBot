# 使用 Docker 部署 AstrBot

> [!WARNING]
> 通过 Docker 可以方便地将 AstrBot 部署到 Windows, Mac, Linux 上。
>
> 以下教程默认您的环境已安装 Docker。如果没有安装，请参考 [Docker 官方文档](https://docs.docker.com/get-docker/) 进行安装。

## 通过 Docker Compose 部署

::: details 只部署 AstrBot（通用方式）

首先，需要 Clone AstrBot 仓库到本地：

```bash
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
```

然后，运行 Compose：

```bash
sudo docker compose up -d
```

> [!TIP]
> 如果您的网络环境在中国大陆境内，上述命令将无法正常拉取。您可能需要修改 compose.yml 文件，将其中的 `image: soulter/astrbot:latest` 替换为 `image: m.daocloud.io/docker.io/soulter/astrbot:latest`。
:::

::: details 带 Agent 沙盒环境的部署

支持原生的 Python 代码执行、Shell 代码执行等功能。

部署方式如下：

```bash
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
# 修改 compose-with-shipyard.yml 文件中的环境变量配置，例如 Shipyard 的 access token 等
docker compose -f compose-with-shipyard.yml up -d
docker pull soulter/shipyard-ship:latest
```

配置和使用详见 [Agent 沙盒环境](../../use/astrbot-agent-sandbox.md) 文档。
:::

## 通过 Docker 部署

```bash
mkdir astrbot
cd astrbot
sudo docker run -itd -p 6185:6185 -p 6199:6199 -v $PWD/data:/AstrBot/data -v /etc/localtime:/etc/localtime:ro -v /etc/timezone:/etc/timezone:ro --name astrbot soulter/astrbot:latest
```

> [!TIP]
> 如果您的网络环境在中国大陆境内，上述命令将无法正常拉取。请使用以下命令拉取镜像：
>
> ```bash
> sudo docker run -itd -p 6185:6185 -p 6199:6199 -v $PWD/data:/AstrBot/data -v /etc/localtime:/etc/localtime:ro -v /etc/timezone:/etc/timezone:ro --name astrbot m.daocloud.io/docker.io/soulter/astrbot:latest
> ```
>
> (感谢 DaoCloud ❤️)
> 
> Windows 下不需要加 sudo，下同
>
Windows 同步 Host Time（需要WSL2）

```
-v \\wsl.localhost\(your-wsl-os)\etc\timezone:/etc/timezone:ro
-v \\wsl.localhost\(your-wsl-os)\etc\localtime:/etc/localtime:ro
```

通过以下命令查看 AstrBot 的日志：

```bash
sudo docker logs -f astrbot
```

## 通过 Windows Docker Desktop 部署

### 使用`Windows CMD`

`TZ` 的值请设置为 **IANA 时区标准格式**（地区/城市），例如中国为 `Asia/Shanghai`

```bash
docker run -itd -p 6185:6185 -p 6199:6199 -e TZ=Asia/Shanghai -v "%cd%\data:/AstrBot/data" --name astrbot soulter/astrbot:latest
```
> [!TIP]
> 如果您的网络环境在中国大陆境内，上述命令将无法正常拉取。请使用以下命令拉取镜像：
>
> ```bash
> docker run -itd -p 6185:6185 -p 6199:6199 -e TZ=Asia/Shanghai -v "%cd%\data:/AstrBot/data" --name astrbot m.daocloud.io/docker.io/soulter/astrbot:latest
> ```
>
> (感谢 DaoCloud ❤️)
> 
### 使用`PowerShell`

`TZ` 的值请设置为 **IANA 时区标准格式**（地区/城市），例如中国为 `Asia/Shanghai`

```powershell
docker run -itd -p 6185:6185 -p 6199:6199 -e TZ=Asia/Shanghai -v "${PWD}\data:/AstrBot/data" --name astrbot soulter/astrbot:latest
```
> [!TIP]
> 如果您的网络环境在中国大陆境内，上述命令将无法正常拉取。请使用以下命令拉取镜像：
>
> ```powershell
> docker run -itd -p 6185:6185 -p 6199:6199 -e TZ=Asia/Shanghai -v "${PWD}\data:/AstrBot/data" --name astrbot m.daocloud.io/docker.io/soulter/astrbot:latest
> ```
>
> (感谢 DaoCloud ❤️)
> 



## 🎉 大功告成

如果一切顺利，你会看到 AstrBot 打印出的日志。

如果没有报错，你会看到一条日志显示类似 `🌈 管理面板已启动，可访问` 并附带了几条链接。打开其中一个链接即可访问 AstrBot 管理面板。

> [!TIP]
> 由于 Docker 隔离了网络环境，所以不能使用 `localhost` 访问管理面板。
>
> 首次登录请使用启动日志中打印的随机初始密码（用户名通常为 `astrbot`）。登录后请立即修改密码。
>
> 如果部署在云服务器上，需要在相应厂商控制台里放行对应端口。

接下来，你需要部署任何一个消息平台，才能够实现在消息平台上使用 AstrBot。

## 重置 Dashboard 密码

如果忘记了 Dashboard 密码，可以通过容器内置的 AstrBot CLI 重置：

```bash
sudo docker exec -it astrbot astrbot password
```

其中第一个 `astrbot` 是容器名，如果你的容器名不同，请相应替换（可通过 `sudo docker ps` 查看容器名）。

按提示输入新密码即可。如需同时修改用户名：

```bash
sudo docker exec -it astrbot astrbot password --username <新用户名>
```

> [!TIP]
> 修改后需要重启容器才能生效：`sudo docker restart astrbot`。

## 在 Docker 中配置 HTTP 代理

AstrBot 的 HTTP 代理在 WebUI：`设置 → 网络 → 代理与依赖源 → HTTP 代理`。填写的地址由 **AstrBot 容器内部**访问，因此 `http://127.0.0.1:7890` 会连到 AstrBot 容器自己，而不是宿主机或其他容器。

代理跑在宿主机、或另一个容器并把端口映射到宿主机时：

- Mac / Windows（Docker Desktop）：`http://host.docker.internal:7890`
- Linux：`http://172.17.0.1:7890`（把 `172.17.0.1` 换成本机 docker0 网关）

AstrBot 与代理在同一 Docker 网络时，用容器名，例如 `http://clash:7890`。

Clash 一类软件常见 HTTP `7890`、SOCKS `7891`，按实际协议写 `http://` 或 `socks5://`。请确认代理端口已映射到宿主机，且不是只绑在 `127.0.0.1`（写成 `127.0.0.1:7890:7890` 时，其他容器从网关进不去）。


## 通过反向代理（HTTPS / 域名）访问管理面板 {#reverse-proxy}

如果使用 Nginx 等反向代理，通过域名 + HTTPS 访问管理面板，需要让代理把真实客户端 IP 传给 AstrBot。否则 AstrBot 看到的连接地址是代理地址，所有访问者共用一个登录限速桶——任何一个人持续尝试登录，都可能让其他人（包括你自己）无法登录。

以下 Nginx 示例假设你已取得 TLS 证书。请将域名、证书链和私钥路径替换为实际值：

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

“信任代理请求头”默认关闭，“受信代理网段”默认是空列表，不会隐式信任回环、私有网段或 IPv6 ULA。使用宿主机 Nginx + Docker 时，请在 **系统设置 → 安全** 中开启“信任代理请求头”，并把容器看到的对端地址加入“受信代理网段”（Docker 默认网桥下通常是 `172.17.0.1/32`，请以实际看到的地址为准；如果端口只发布到 `127.0.0.1`，宿主机代理一般通过网桥网关访问容器）。

建议把容器端口只发布到回环，避免客户端绕过代理直连：

```bash
docker run -itd -p 127.0.0.1:6185:6185 ...
```

> [!WARNING]
> - 如果面板端口直接暴露给客户端（例如 `-p 6185:6185` 且未限制来源），请保持“信任代理请求头”关闭；
> - 通过 Docker Desktop、rootless Docker、WSL2 等 L4 端口转发访问时同理（这类转发会原样透传请求头），请保持关闭；
> - 只把真正的反向代理地址加入“受信代理网段”，不要整体加入回环、私有网段或 `0.0.0.0/0`；
> - 多层代理（例如 Cloudflare 橙云 → Nginx）需要把每一跳受信代理加入网段，详见 [WebUI 文档 → 通过反向代理访问](../../use/webui.md#reverse-proxy)。
