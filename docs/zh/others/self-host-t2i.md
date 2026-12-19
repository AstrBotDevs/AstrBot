# 自行部署文转图服务

AstrBot 使用 [AstrBotDevs/astrbot-t2i-service](https://github.com/AstrBotDevs/astrbot-t2i-service) 项目作为默认的文本转图像服务。默认使用的文转图服务接口是

```plain
https://t2i.soulter.top/text2img
https://t2i.rcfortress.site/text2img
```

此接口能够保障大部分时间正常响应。但是由于部署在国外的（纽约）服务器，因此响应速度可能会比较慢。

> [!TIP]
> 欢迎通过 [爱发电](https://afdian.com/a/astrbot_team) 支持我们，以帮助我们支付服务器费用。

您可以选择自行部署文转图服务，以提升响应速度。

## AstrBot 使用 Docker Compose 部署

在用于部署 AstrBot 的 `compose.yml` 中，将 `t2i` 添加到现有的 `services` 下，与 `astrbot` 服务并列。

```yaml
services:
  # 保留现有的 astrbot 服务
  t2i:
    image: soulter/astrbot-t2i-service:latest
```

在 `compose.yml` 所在目录执行以下命令。

```bash
docker compose up -d t2i
```

这两个服务默认会加入同一 Compose 网络。AstrBot 可以通过服务名 `t2i` 访问文转图服务，无需向宿主机发布 `8999` 端口。如果 `astrbot` 使用了自定义网络，请将 `t2i` 加入同一网络。

将 AstrBot 中的文转图服务地址设为 `http://t2i:8999/text2img`。AstrBot 容器内的 `localhost` 指向该容器自身。

## AstrBot 直接运行在宿主机上

在同一台机器上启动文转图容器，并将端口绑定到宿主机的回环地址。

```bash
docker run -d -p 127.0.0.1:8999:8999 soulter/astrbot-t2i-service:latest
```

将 AstrBot 中的文转图服务地址设为 `http://127.0.0.1:8999/text2img`。

## 在 AstrBot 中配置服务地址

在 AstrBot 仪表盘中前往 **配置文件 → 扩展功能 → 文本转图像**。开启 **文本转图像输出**，将 **文本转图像策略** 设为 `remote`，然后在 **文本转图像服务 API 地址** 字段中填入对应的地址并保存。
