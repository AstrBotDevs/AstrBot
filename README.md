<p align="center">
  <img src="./docs/public/images/astrbot-banner.webp" alt="AstrBot – The building blocks for your AI agent in every chat.">
</p>

<p align="center">
  <a href="https://trendshift.io/repositories/21369">
    <img src="https://trendshift.io/api/badge/repositories/21369" alt="AstrBot | Trendshift" width="250">
  </a>
</p>

<p align="center">
  <a href="#quick-start"><strong>Quick Start</strong></a>
  &nbsp; · &nbsp;
  <a href="https://astrbot.app/"><strong>Documentation</strong></a>
  &nbsp; · &nbsp;
  <a href="https://cloud.astrbot.app/market"><strong>Plugin Market</strong></a>
  &nbsp; · &nbsp;
  <a href="https://blog.astrbot.app/"><strong>Blog</strong></a>
</p>

<p align="center">
  <a href="https://github.com/AstrBotDevs/AstrBot/releases/latest"><img src="https://img.shields.io/github/v/release/AstrBotDevs/AstrBot?color=76bad9" alt="Release"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.12+-blue.svg" alt="Python"></a>
  <a href="https://hub.docker.com/r/soulter/astrbot"><img src="https://img.shields.io/docker/pulls/soulter/astrbot.svg?color=76bad9" alt="Docker Pulls"></a>
  <a href="https://deepwiki.com/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/Ask-DeepWiki-007ec6" alt="Ask DeepWiki"></a>
</p>

---

<p align="center">The open-source AI agent platform for creating and deploying bots across your messaging apps. Connect your AI models, extend your bots with plugins, and bring it to QQ, Weixin, Feishu, Telegram, Discord, and more.</p>

<p align="center">
  <a href="./README_zh.md">简体中文</a> ·
  <a href="./README_zh-TW.md">繁體中文</a> ·
  <a href="./README_ja.md">日本語</a> ·
  <a href="./README_fr.md">Français</a> ·
  <a href="./README_es.md">Español</a> ·
  <a href="./README_ru.md">Русский</a>
</p>


<p align="center">
  <img src="./docs/public/images/astrbot-dashboard.webp" alt="AstrBot Dashboard and Plugin Market">
</p>



## Key Features

1. 💯 Free & Open Source.
2. ✨ Excellent built-in agent harness.
3. 🧩 [3000+ plugins](https://cloud.astrbot.app/) available for one-click installation.
4. 🌐 Integration with QQ, WeChat, Feishu, DingTalk, Telegram, Slack, and [more](#supported-messaging-platforms).
5. 🛡️ [Agent Sandbox](https://docs.astrbot.app/use/astrbot-agent-sandbox.html) for isolated, safe execution of code, shell calls, and session-level resource reuse.
6. 🌈 Web ChatUI support.

## Quick Start

### One-Click Cloud Deployment (RainYun)

For users who want one-click 24-hour-online deployment and do not want to manage servers themselves, we recommend RainYun's one-click cloud deployment service ☁️:

[![Deploy on RainYun](https://rainyun-apps.cn-nb1.rains3.com/materials/deploy-on-rainyun-en.svg)](https://app.rainyun.com/apps/rca/store/5994?ref=NjU1ODg0)

### One-Click Deployment

macOS / Linux / Windows WSL:

```bash
curl -fsSL https://docs.astrbot.app/install.sh | bash
# For future upgrades, please use `uv tool upgrade astrbot --python 3.12`
```

Windows (PowerShell):

```powershell
irm https://docs.astrbot.app/install.ps1 | iex
# For future upgrades, please use `uv tool upgrade astrbot --python 3.12`
```

### Docker Deployment

For users familiar with containers and looking for a more stable, production-ready deployment method.

Please refer to the official documentation: [Deploy AstrBot with Docker](https://docs.astrbot.app/deploy/astrbot/docker.html#%E4%BD%BF%E7%94%A8-docker-%E9%83%A8%E7%BD%B2-astrbot).

### Desktop Application Deployment

For users who want to use AstrBot on desktop and mainly use ChatUI.

Visit [AstrBot-desktop](https://github.com/AstrBotDevs/AstrBot-desktop) to download and install; this method is designed for desktop usage and is not recommended for server scenarios.

### Launcher Deployment

For desktop users who also want fast deployment and isolated multi-instance usage.

Visit [AstrBot Launcher](https://github.com/Raven95676/astrbot-launcher) to download and install.

**More deployment methods**

If you need panel-based management or deeper customization, see [BT-Panel Deployment](https://docs.astrbot.app/deploy/astrbot/btpanel.html), [1Panel Deployment](https://docs.astrbot.app/deploy/astrbot/1panel.html), [CasaOS Deployment](https://docs.astrbot.app/deploy/astrbot/casaos.html), or [Source Deployment](https://docs.astrbot.app/deploy/astrbot/cli.html).


## ❤️ Sponsors

Welcome to sponsor us via [Afdian](https://afdian.com/a/astrbot_team) or [contact us](mailto:community@astrbot.app).

<p align="center">
  <a target="_blank" href="https://astrbot.app/#/sponsors">
    <img alt="sponsors" src="https://sponsors.astrbot.app/?v=1">
  </a>
</p>


## Supported Messaging Platforms

Connect AstrBot to your favorite chat platform.

| Platform | Maintainer |
|---------|---------------|
| QQ | Official |
| OneBot v11 protocol implementation | Official |
| Personal WeChat | Official |
| Telegram | Official |
| Wecom & Wecom AI Bot | Official |
| WeChat Official Accounts | Official |
| Feishu (Lark) | Official |
| DingTalk | Official |
| Slack | Official |
| Discord | Official |
| LINE | Official |
| Satori | Official |
| KOOK | Official |
| Misskey | Official |
| Mattermost | Official |
| WhatsApp (Coming Soon) | Official |
| [Matrix](https://github.com/stevessr/astrbot_plugin_matrix_adapter) | Community |
| [Rocket.Chat](https://github.com/NET-Homeless/astrbot_plugin_rocket_chat_adapter) | Community |
| [VoceChat](https://github.com/HikariFroya/astrbot_plugin_vocechat) | Community |

## Supported Model Services

| Service | Type |
|---------|---------------|
| OpenAI and Compatible Services | LLM Services |
| Anthropic | LLM Services |
| Google Gemini | LLM Services |
| Moonshot AI | LLM Services |
| Zhipu AI | LLM Services |
| DeepSeek | LLM Services |
| Ollama (Self-hosted) | LLM Services |
| LM Studio (Self-hosted) | LLM Services |
| [MiraRouter](https://mirarouter.com/) | LLM Services (API Gateway, supports all models) |
| [ShengSuanYun](https://www.shengsuanyun.com/?from=CH_T70U2X9L) | LLM Services |
| [AIHubMix](https://aihubmix.com/?aff=4bfH) | LLM Services (API Gateway, supports all models) |
| [CompShare](https://www.compshare.cn/?ytag=GPU_YY-gh_astrbot&referral_code=FV7DcGowN4hB5UuXKgpE74) | LLM Services |
| [302.AI](https://share.302.ai/rr1M3l) | LLM Services |
| [TokenPony](https://www.tokenpony.cn/3YPyf) | LLM Services |
| [SiliconFlow](https://docs.siliconflow.cn/cn/usercases/use-siliconcloud-in-astrbot) | LLM Services |
| [PPIO Cloud](https://ppio.com/user/register?invited_by=AIOONE) | LLM Services |
| ModelScope | LLM Services |
| OneAPI | LLM Services |
| Dify | LLMOps Platforms |
| Alibaba Cloud Bailian Applications | LLMOps Platforms |
| Coze | LLMOps Platforms |
| OpenAI Whisper | Speech-to-Text Services |
| SenseVoice | Speech-to-Text Services |
| Xiaomi MiMo Omni | Speech-to-Text Services |
| [DeepSeek STT](https://api-docs.deepseek.com/zh-cn/guides/asr/) | Speech-to-Text Services |
| OpenAI TTS | Text-to-Speech Services |
| [DeepSeek TTS](https://api-docs.deepseek.com/zh-cn/guides/tts/) | Text-to-Speech Services |
| Gemini TTS | Text-to-Speech Services |
| GPT-Sovits-Inference | Text-to-Speech Services |
| GPT-Sovits | Text-to-Speech Services |
| FishAudio | Text-to-Speech Services |
| Edge TTS | Text-to-Speech Services |
| Alibaba Cloud Bailian TTS | Text-to-Speech Services |
| Azure TTS | Text-to-Speech Services |
| Minimax TTS | Text-to-Speech Services |
| Xiaomi MiMo TTS | Text-to-Speech Services |
| Volcano Engine TTS | Text-to-Speech Services |

## ❤️ Contributing

Issues and Pull Requests are always welcome! Feel free to submit your changes to this project :)

### How to Contribute

You can contribute by reviewing issues or helping with pull request reviews. Any issues or PRs are welcome to encourage community participation. Of course, these are just suggestions—you can contribute in any way you like. For adding new features, please discuss through an Issue first.

### Development Environment

AstrBot uses `uv` for dependency management and `ruff` for code formatting and linting.

```bash
git clone https://github.com/AstrBotDevs/AstrBot
cd AstrBot
uv sync --group dev
pip install pre-commit
pre-commit install
uv run ruff format .
uv run ruff check .
```


## 🌍 Community

### QQ Groups

We have 18+ chat groups, please see: [Community](https://docs.astrbot.app/community.html) for details.

### Discord Server

<a href="https://discord.gg/hAVk6tgV36"><img alt="Discord_community" src="https://img.shields.io/badge/Discord-AstrBot-purple?style=for-the-badge&color=76bad9"></a>

## ❤️ Special Thanks

Special thanks to all Contributors and plugin developers for their contributions to AstrBot ❤️

<a href="https://github.com/AstrBotDevs/AstrBot/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=AstrBotDevs/AstrBot&max=500&columns=17" />
</a>

Open Source Friends ❤️

- [NapNeko/NapCatQQ](https://github.com/NapNeko/NapCatQQ) - The amazing cat framework
- [Mai-with-u/MaiBot](https://github.com/Mai-with-u/MaiBot) - The powerful "digital life" in your QQ! 

## ⭐ Star History

> [!TIP]
> If this project has helped you in your life or work, or if you're interested in its future development, please give the project a Star. It's the driving force behind maintaining this open-source project <3

<div align="center">

[![Star History Chart](https://api.star-history.com/svg?repos=astrbotdevs/astrbot&type=Date)](https://star-history.com/#astrbotdevs/astrbot&Date)

</div>

<div align="center">

_Companionship and capability should never be at odds. What we aim to create is a robot that can understand emotions, provide genuine companionship, and reliably accomplish tasks._

_私は、高性能ですから!_

<img src="https://files.astrbot.app/watashiwa-koseino-desukara.gif" width="100"/>
</div>
