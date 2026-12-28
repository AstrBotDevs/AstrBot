<p align="center">
  <img src="./docs/public/images/astrbot-banner-zh-CN.webp" alt="AstrBot – 在聊天工具中打造你想要的 AI Agent。">
</p>

<p align="center">
  <a href="https://trendshift.io/repositories/21369">
    <img src="https://trendshift.io/api/badge/repositories/21369" alt="AstrBot | Trendshift" width="250">
  </a>
  <a href="https://hellogithub.com/repository/AstrBotDevs/AstrBot">
    <img src="https://api.hellogithub.com/v1/widgets/recommend.svg?rid=d127d50cd5e54c5382328acc3bb25483&claim_uid=ZO9by7qCXgSd6Lp&t=2" alt="AstrBot | HelloGitHub" width="250">
  </a>
</p>

<p align="center">
  <a href="#快速开始"><strong>快速开始</strong></a>
  &nbsp; · &nbsp;
  <a href="https://astrbot.app/"><strong>文档</strong></a>
  &nbsp; · &nbsp;
  <a href="https://cloud.astrbot.app/market"><strong>插件市场</strong></a>
  &nbsp; · &nbsp;
  <a href="https://blog.astrbot.app/"><strong>博客</strong></a>
</p>

<p align="center">
  <a href="https://github.com/AstrBotDevs/AstrBot/releases/latest"><img src="https://img.shields.io/github/v/release/AstrBotDevs/AstrBot?color=76bad9" alt="最新版本"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.12+-blue.svg" alt="Python"></a>
  <a href="https://hub.docker.com/r/soulter/astrbot"><img src="https://img.shields.io/docker/pulls/soulter/astrbot.svg?color=76bad9" alt="Docker 拉取次数"></a>
  <a href="https://deepwiki.com/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/Ask-DeepWiki-007ec6" alt="Ask DeepWiki"></a>
  <a href="https://zread.ai/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/Ask-Zread-00b0aa" alt="Ask Zread"></a>
  <a href="https://gitcode.com/AstrBotDevs/AstrBot"><img src="https://gitcode.com/AstrBotDevs/AstrBot/star/badge.svg" alt="G-Star"></a>
</p>

---

<p align="center">AstrBot 是一个用于创建和部署聊天机器人的开源 AI 智能体平台。你可以接入 AI 模型，用插件扩展机器人的功能，让它在 QQ、微信、飞书、Telegram、Discord 等聊天应用中运行。</p>

<p align="center">
  <a href="./README.md">English</a> ·
  <a href="./README_zh-TW.md">繁體中文</a> ·
  <a href="./README_ja.md">日本語</a> ·
  <a href="./README_fr.md">Français</a> ·
  <a href="./README_es.md">Español</a> ·
  <a href="./README_ru.md">Русский</a>
</p>

<p align="center">
  <img src="./docs/public/images/astrbot-dashboard-zh-CN.webp" alt="AstrBot 控制面板和插件市场">
</p>

## 主要功能

1. 💯 免费 & 开源。
2. ✨ 内置出色的智能体运行框架（Agent Harness）。
3. 🧩 [3000+ 个插件](https://cloud.astrbot.app/)可一键安装。
4. 🌐 支持接入 QQ、微信、飞书、钉钉、Telegram、Slack 以及[更多平台](#支持的消息平台)。
5. 🛡️ [Agent Sandbox](https://docs.astrbot.app/use/astrbot-agent-sandbox.html) 支持在隔离环境中安全地执行代码、调用 Shell，并在会话内复用资源。
6. 🌈 支持 Web ChatUI。

## 快速开始

### 在雨云上一键部署

对于希望一键部署并让 AstrBot 24 小时在线、且不想自行管理服务器的用户，我们推荐使用雨云的一键云部署服务 ☁️：

[![Deploy on RainYun](https://rainyun-apps.cn-nb1.rains3.com/materials/deploy-on-rainyun-en.svg)](https://app.rainyun.com/apps/rca/store/5994?ref=NjU1ODg0)

### 一键部署

macOS / Linux / WSL:

```bash
curl -fsSL https://docs.astrbot.app/install.sh | bash
```

Windows (PowerShell):

```powershell
irm https://docs.astrbot.app/install.ps1 | iex
```

后续升级请运行 `uv tool upgrade astrbot --python 3.12`。

### Docker 部署

适合熟悉容器、需要更稳定的生产环境部署方式的用户。

请参考官方文档 [使用 Docker 部署 AstrBot](https://docs.astrbot.app/deploy/astrbot/docker.html#%E4%BD%BF%E7%94%A8-docker-%E9%83%A8%E7%BD%B2-astrbot)。

### 桌面客户端部署

适合在桌面端使用 AstrBot、并以 ChatUI 为主要入口的用户。

前往 [AstrBot-desktop](https://github.com/AstrBotDevs/AstrBot-desktop) 下载并安装；该方式面向桌面使用，不推荐服务器场景。

### 启动器部署

适合希望快速部署、让多个实例在独立环境中运行的桌面用户。

前往 [AstrBot Launcher](https://github.com/Raven95676/astrbot-launcher) 下载并安装。

**更多部署方式**

若你需要面板化或更高自定义部署，可参考 [宝塔面板](https://docs.astrbot.app/deploy/astrbot/btpanel.html)、[1Panel](https://docs.astrbot.app/deploy/astrbot/1panel.html)、[CasaOS](https://docs.astrbot.app/deploy/astrbot/casaos.html) 和 [源码部署](https://docs.astrbot.app/deploy/astrbot/cli.html)。

## ❤️ 赞助商

欢迎通过 [Afdian](https://afdian.com/a/astrbot_team) 或者[通过邮件](mailto:community@astrbot.app) 赞助我们。

<p align="center">
  <a target="_blank" href="https://astrbot.app/#/sponsors">
    <img alt="sponsors" src="https://sponsors.astrbot.app/?v=1">
  </a>
</p>


## 支持的消息平台

将 AstrBot 连接到你常用的聊天平台。

| 平台 | 维护方 |
|---------|---------------|
| **QQ** | 官方维护 |
| **OneBot v11** | 官方维护 |
| **个人微信** | 官方维护 |
| **Telegram** | 官方维护 |
| **企微应用 & 企微智能机器人** | 官方维护 |
| **微信公众号** | 官方维护 |
| **飞书** | 官方维护 |
| **钉钉** | 官方维护 |
| **Slack** | 官方维护 |
| **Discord** | 官方维护 |
| **LINE** | 官方维护 |
| **Satori** | 官方维护 |
| **KOOK** | 官方维护 |
| **Misskey** | 官方维护 |
| **Mattermost** | 官方维护 |
| **WhatsApp（将支持）** | 官方维护 |
| [**Matrix**](https://github.com/stevessr/astrbot_plugin_matrix_adapter) | 社区维护 |
| [**Rocket.Chat**](https://github.com/NET-Homeless/astrbot_plugin_rocket_chat_adapter) | 社区维护 |
| [**VoceChat**](https://github.com/HikariFroya/astrbot_plugin_vocechat) | 社区维护 |

## 支持的模型提供商

| 提供商 | 类型 |
|---------|---------------|
| OpenAI 及兼容服务 | LLM |
| Anthropic | LLM |
| Google Gemini | LLM |
| Moonshot AI | LLM |
| 智谱 AI | LLM |
| DeepSeek | LLM |
| Ollama (本地部署) | LLM |
| LM Studio (本地部署) | LLM |
| [MiraRouter](https://mirarouter.com/) | LLM (API 网关, 支持所有模型) |
| [胜算云](https://www.shengsuanyun.com/?from=CH_T70U2X9L) | LLM |
| [AIHubMix](https://aihubmix.com/?aff=4bfH) | LLM (API 网关, 支持所有模型) |
| [优云智算](https://www.compshare.cn/?ytag=GPU_YY-gh_astrbot&referral_code=FV7DcGowN4hB5UuXKgpE74) | LLM (API 网关, 支持所有模型) |
| [302.AI](https://share.302.ai/rr1M3l) | LLM (API 网关, 支持所有模型)|
| [小马算力](https://www.tokenpony.cn/3YPyf) | LLM (API 网关, 支持所有模型)|
| [硅基流动](https://docs.siliconflow.cn/cn/usercases/use-siliconcloud-in-astrbot) | LLM (API 网关, 支持所有模型)  |
| [PPIO 派欧云](https://ppio.com/user/register?invited_by=AIOONE) | LLM (API 网关, 支持所有模型) |
| ModelScope | LLM |
| OneAPI | LLM |
| Dify | LLMOps 平台 |
| 阿里云百炼应用 | LLMOps 平台 |
| Coze | LLMOps 平台 |
| OpenAI Whisper | 语音转文本 |
| SenseVoice | 语音转文本 |
| Xiaomi MiMo Omni | 语音转文本 |
| [DeepSeek STT](https://api-docs.deepseek.com/zh-cn/guides/asr/) | 语音转文本 |
| OpenAI TTS | 文本转语音 |
| [DeepSeek TTS](https://api-docs.deepseek.com/zh-cn/guides/tts/) | 文本转语音 |
| Gemini TTS | 文本转语音 |
| GPT-Sovits-Inference | 文本转语音 |
| GPT-Sovits | 文本转语音 |
| FishAudio | 文本转语音 |
| Edge TTS | 文本转语音 |
| 阿里云百炼 TTS | 文本转语音 |
| Azure TTS | 文本转语音 |
| Minimax TTS | 文本转语音 |
| Xiaomi MiMo TTS | 文本转语音 |
| 火山引擎 TTS | 文本转语音 |

## ❤️ 贡献

欢迎任何 Issues/Pull Requests！只需要将你的更改提交到此项目 ：)

### 如何贡献

你可以通过查看问题或帮助审核 PR（拉取请求）来贡献。任何问题或 PR 都欢迎参与，以促进社区贡献。当然，这些只是建议，你可以以任何方式进行贡献。对于新功能的添加，请先通过 Issue 讨论。

### 开发环境

AstrBot 使用 `uv` 管理依赖，并使用 `ruff` 进行代码格式化和检查。

```bash
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
uv sync --group dev
pip install pre-commit
pre-commit install
uv run ruff format .
uv run ruff check .
```

## 🌍 社区

### QQ 群组

我们有 18 个以上的交流群，详情请参阅[社区](https://docs.astrbot.app/community.html)。

### Discord 频道

<a href="https://discord.gg/hAVk6tgV36"><img alt="Discord_community" src="https://img.shields.io/badge/Discord-AstrBot-purple?style=for-the-badge&color=76bad9"></a>

## ❤️ Special Thanks

特别感谢所有 Contributors 和插件开发者对 AstrBot 的贡献 ❤️

<a href="https://github.com/AstrBotDevs/AstrBot/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=AstrBotDevs/AstrBot&max=500&columns=17" />
</a>

开源伙伴 ❤️

- [NapNeko/NapCatQQ](https://github.com/NapNeko/NapCatQQ) - 出色的猫猫框架
- [Mai-with-u/MaiBot](https://github.com/Mai-with-u/MaiBot) - QQ 中强大的“数字生命”！

## ⭐ Star History

> [!TIP]
> 如果本项目对您的生活 / 工作产生了帮助，或者您关注本项目的未来发展，请给项目 Star，这是我们维护这个开源项目的动力 <3

<div align="center">

[![Star History Chart](https://api.star-history.com/svg?repos=astrbotdevs/astrbot&type=Date)](https://star-history.com/#astrbotdevs/astrbot&Date)

</div>

<div align="center">

_陪伴与能力从来不应该是对立面。我们希望创造的是一个既能理解情绪、给予陪伴，也能可靠完成工作的机器人。_

_私は、高性能ですから!_

<img src="https://files.astrbot.app/watashiwa-koseino-desukara.gif" width="100"/>

</div>
