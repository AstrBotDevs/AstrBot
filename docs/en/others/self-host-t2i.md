# Self-host the Text-to-Image Service

AstrBot uses [AstrBotDevs/astrbot-t2i-service](https://github.com/AstrBotDevs/astrbot-t2i-service) as the default text-to-image service. The default service endpoints are:

```plain
https://t2i.soulter.top/text2img
https://t2i.rcfortress.site/text2img
```

This interface can ensure normal response for most of the time. However, due to the deployment of servers in New York, the response speed may be slower in some areas.

> [!TIP]
> If you'd like to support us to help pay for server costs, please consider supporting us on [Afdian](https://afdian.com/a/astrbot_team).

You can choose to self-host the text-to-image service to improve response speed.

## AstrBot deployed with Docker Compose

In the `compose.yml` used to deploy AstrBot, add `t2i` under the existing `services` key alongside `astrbot`.

```yaml
services:
  # Keep the existing astrbot service here
  t2i:
    image: soulter/astrbot-t2i-service:latest
```

Run the following command from the directory containing `compose.yml`.

```bash
docker compose up -d t2i
```

Both services join the same Compose network by default. AstrBot can reach the service by the name `t2i` without publishing port `8999` to the host. If `astrbot` uses a custom network, attach `t2i` to that same network.

Use `http://t2i:8999/text2img` as the endpoint in AstrBot. Inside the AstrBot container, `localhost` refers to that container itself.

## AstrBot running directly on the host

Start the text-to-image container on the same machine and bind its port to the host's loopback address.

```bash
docker run -d -p 127.0.0.1:8999:8999 soulter/astrbot-t2i-service:latest
```

Use `http://127.0.0.1:8999/text2img` as the endpoint in AstrBot.

## Set the endpoint in AstrBot

In the AstrBot Dashboard, go to **Config → Extensions → Text-to-Image**. Enable **Text-to-Image Output** and set **Text-to-Image Strategy** to `remote`. Enter the endpoint in **Text-to-Image Service API Endpoint** and save.
