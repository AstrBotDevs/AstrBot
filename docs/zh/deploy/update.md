# 更新项目

下面列出了各种安装方式的推荐升级流程。

## 桌面客户端 {#desktop}

有两种更新方式，一种是应用内手动更新，一种是直接在 GitHub Releases 页手动更新。

当 AstrBot 发布新版本时，您会客户端的右上角收到「AstrBot 有新版本！」的通知。点击这个通知，或从右上角功能菜单选择「更新」。确认安装并按提示重新打开应用即可完成更新。

当没有收到更新，或者应用内更新异常时，您还可以前往[桌面客户端发布页](https://github.com/AstrBotDevs/AstrBot-desktop/releases)手动下载更新。

## 图形化启动器 {#launcher}

打开 AstrBot Launcher，在实例列表的「版本」列点击「可更新」，确认升级该实例。要选择特定版本，可以先停止实例，再打开该实例的「设置」，在「版本」下拉框选择目标版本并保存。升级完成后，确认实例已用新版本启动。[AstrBot Launcher](https://github.com/AstrBotDevs/astrbot-launcher)

## 官方安装脚本、uv 和 pip {#package}

如果您是通过[官方安装脚本](https://docs.astrbot.app/deploy/astrbot/package.html)、uv 或者 pip 安装的 AstrBot，您将无法在应用内直接安装 AstrBot。更新时，请先停止当前 AstrBot 进程，然后参考以下简便的更新流程：

通过官方安装脚本、uv 安装时，请直接在系统的终端执行以下指令来升级：

```bash
uv tool upgrade astrbot --python 3.12
```

通过 `pip install astrbot` 安装时，先进入安装 AstrBot 时使用的 Python 环境，再运行：

```bash
python -m pip install --upgrade astrbot
```

升级后，在原工作目录执行 `astrbot run`。

> [!NOTE]
> 我们不推荐您直接使用 pip 部署 AstrBot，推荐使用 uv。

## Docker {#docker}

如果您通过 Docker 部署 AstrBot，您可以直接在应用内升级 AstrBot，您会在 AstrBot 右上角收到「AstrBot 有新版本！」的通知，点击这个通知，或从右上角功能菜单选择「更新」。找到要安装到的新版本，点击 “切换” 按钮即可完成更新。

相比在应用内更新 AstrBot，我们更建议您通过重新拉取新版本镜像的方式来升级 AstrBot 以获得更好的稳定性。详请参考下方内容。

### Docker Compose

进入原 Compose 项目目录，拉取新镜像并重建 AstrBot 服务。以下命令使用官方 Compose 文件中的服务名 `astrbot`：

```bash
docker compose pull astrbot
docker compose up -d astrbot
```

继续沿用部署时的 Compose 文件与选项。例如使用 `compose-with-shipyard.yml` 时，在两条命令的 `docker compose` 后都加上 `-f compose-with-shipyard.yml`。如果 `image` 使用固定版本标签，先改成目标版本标签。

### docker run

> [!NOTE]
> 我们推荐您通过 Docker Compose 的方式来部署 AstrBot。

先用 `docker inspect astrbot` 核对当前容器的镜像、端口、环境变量和挂载。**确认 `/AstrBot/data` 已正确挂载到宿主机**后（否则数据将丢失），拉取目标镜像，再停止、移除旧容器：

```bash
docker pull soulter/astrbot:latest
docker stop astrbot
docker rm astrbot
```

最后重新执行部署时的 `docker run` 命令，使用已拉取的镜像，保留原来的端口、环境变量、网络和数据挂载。上面的命令以官方教程的默认镜像和容器名为例，使用镜像加速地址、固定标签或自定义容器名时，换成实际值。[Docker 部署示例](./astrbot/docker.md#通过-docker-部署)

## Kubernetes {#kubernetes}

在部署清单 `k8s/astrbot/02-deployment.yaml` 中，把 AstrBot 容器的 `image` 改成目标版本的镜像标签。应用更新后的 Deployment 并等待滚动状态完成，沿用原来的 PVC：

```bash
kubectl apply -f k8s/astrbot/02-deployment.yaml
kubectl rollout status deployment/astrbot-standalone -n astrbot-standalone-ns
```

命令中的 Deployment 和命名空间使用仓库清单的默认值。[Kubernetes 部署](./astrbot/kubernetes.md)

## 源码部署 {#source}

停止 AstrBot 后，在原 Git 仓库目录运行 `git pull --ff-only` 更新当前跟踪的分支。如果按发布标签部署，先执行 `git fetch --tags`，再用 `git switch --detach <版本标签>` 切换到目标版本。如果有本地代码改动，先保存并处理这些改动。

在更新后的源码目录同步依赖，再按原方式启动。使用 `uv` 管理源码依赖时运行 `uv sync`，然后运行 `uv run main.py`。使用 Python 虚拟环境时，在该环境中运行 `python -m pip install -r requirements.txt`，然后运行 `python main.py`。[源码部署](./astrbot/cli.md)

WebUI 的「更新 AstrBot」会在 Git 检出目录中被拒绝：该操作用发布包覆盖源码文件，会把受版本控制的文件改成本地未提交改动，和当前 Git 历史脱节。检测会向上查找 `.git`，因此 AstrBot 位于更大仓库的子目录时同样会被拒绝。源码部署请始终按上面的 Git 流程更新。若你运行的是下载解压的发布版源码（自身及上级目录都没有 `.git`），仍可在 WebUI 使用「⋮ → 更新 AstrBot」。

## 只更新 WebUI {#webui-only}

如果需要刷新管理面板静态资源，可以使用 WebUI 的「单独更新管理面板到最新版本」。这个操作只更新管理面板文件，AstrBot 后端版本保持原样。[更新管理面板](../use/webui.md#更新管理面板)

## 相关资源

- 阅读目标版本的[发布说明](https://github.com/AstrBotDevs/AstrBot/releases)。
